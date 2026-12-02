"""Jigyasa sessions: build the system prompt for one bank entry and mode, run the conversation, and log it.

Only the live (tutor-status) copy of an entry is ever used. Field visibility per mode comes from config/fields.json,
so changing what the tutor sees is a config change, not a code change.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path

from .bank import Bank
from .config import CONFIG_DIR, FieldConfig

RULES_PATH = Path(__file__).with_name("rules.md")
MODES = ("structured", "guided", "open")
SKILL_LETTERS = "abcdefg"


class SessionError(Exception):
    """A session can't start. The message says why, in plain words."""


def load_session_config(config_dir=None) -> dict:
    d = Path(config_dir) if config_dir else CONFIG_DIR
    return json.loads((d / "session.json").read_text(encoding="utf-8"))


def load_skills_map(config_dir=None) -> dict:
    d = Path(config_dir) if config_dir else CONFIG_DIR
    raw = json.loads((d / "skills_map.json").read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def _heading(field: dict) -> str:
    """Upper-case the main name, keep any bracketed note as written: 'Phenomenon (what the student sees)'."""
    label = field.get("tutor_label") or field["label"]
    name, sep, rest = label.partition(" (")
    return name.upper() + (sep + rest if sep else "")


def render_session(entry: dict, cfg: FieldConfig, mode: str) -> str:
    """The SESSION block: fields in config order, shown, hidden or left out for this mode. Empty fields are skipped."""
    if mode not in MODES:
        raise SessionError(f"Mode must be one of: {', '.join(MODES)}.")
    lines = ["=== SESSION ===", f"MODE: {mode}", ""]
    for field in cfg.fields:
        visibility = field["visibility"][mode]
        if visibility == "omit":
            continue
        value = str(entry.get(field["key"]) or "").strip()
        if not value:
            continue  # an empty field means "not given"
        if visibility == "hidden":
            lines.append(f"{_heading(field)} — HIDDEN (for you only — never reveal):")
        else:
            lines.append(f"{_heading(field)}:")
        lines.append(value)
        lines.append("")
    lines.append("Begin the session now with Step 1: Observe.")
    return "\n".join(lines)


def build_session_prompt(bank: Bank, entry_id: str, mode: str, rules: str | None = None) -> tuple[str, dict]:
    """System prompt = merged rules + SESSION block. Returns (prompt, the tutor-visible entry)."""
    entry = bank.tutor_entry(entry_id)
    if entry is None:
        raise SessionError(f"{entry_id} is not ready for students. Only Ready or In pilot entries can be used.")
    rules_text = rules if rules is not None else RULES_PATH.read_text(encoding="utf-8")
    return rules_text.rstrip() + "\n\n" + render_session(entry, bank.cfg, mode) + "\n", entry


# ----- reading the tutor's reply

_SKILLS = re.compile(r"^[ \t*#_`]*SKILLS\s*:.*$", re.MULTILINE)
_WELLBEING = re.compile(r"^[ \t*#_`]*WELLBEING\s*:[ \t]*(.*)$", re.MULTILINE)
_PAIR = re.compile(r"\b([a-g])\s*=\s*([YyNn])\b")
_NEXT = re.compile(r"SUGGESTED_NEXT_MODE\s*:\s*(structured|guided|open|same)\b", re.IGNORECASE)


def parse_reply(text: str, skills_map: dict | None = None) -> dict:
    """Split the tutor's reply into what the student sees and the hidden lines.

    Returns {"reply", "skills" (letter -> Y/N, or None), "skills_by_name" (skill -> Y/N),
    "suggested_next_mode" (structured/guided/open, or None), "wellbeing" (text or None), "raw"}.
    """
    skills_map = skills_map if skills_map is not None else load_skills_map()
    raw = text or ""
    skills = None
    suggested = None
    m = _SKILLS.search(raw)
    if m:
        line = m.group(0)
        found = {k.lower(): v.upper() for k, v in _PAIR.findall(line)}
        skills = {k: found[k] for k in SKILL_LETTERS if k in found} or None
        nxt = _NEXT.search(line)
        if nxt and nxt.group(1).lower() != "same":
            suggested = nxt.group(1).lower()
        elif nxt:
            suggested = "same"
    wb = _WELLBEING.search(raw)
    wellbeing = (wb.group(1).strip() or None) if wb else None
    visible = _SKILLS.sub("", raw)
    visible = _WELLBEING.sub("", visible)
    visible = re.sub(r"\n{3,}", "\n\n", visible).strip()
    by_name = None
    if skills:
        by_name = {skills_map[k]["skill"]: v for k, v in skills.items() if k in skills_map}
    return {"reply": visible, "skills": skills, "skills_by_name": by_name,
            "suggested_next_mode": suggested, "wellbeing": wellbeing, "raw": raw}


def next_mode(current: str, suggested: str | None, session_cfg: dict) -> str:
    """The mode the NEXT session should use. The suggestion only takes effect when auto_switch_mode is on."""
    if not session_cfg.get("auto_switch_mode"):
        return current
    if suggested in MODES:
        return suggested
    return current


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", text)[:40] or "x"


class Session:
    """One conversation with Jigyasa about one entry. `llm` needs chat(system, messages) -> str."""

    def __init__(self, bank: Bank, llm, student_id: str, entry_id: str, mode: str,
                 transcript_dir, session_cfg: dict | None = None, rules: str | None = None,
                 clock=time.time, skills_map: dict | None = None):
        self.bank, self.llm = bank, llm
        self.student_id, self.mode = student_id, mode
        self.session_cfg = session_cfg if session_cfg is not None else load_session_config()
        self.skills_map = skills_map if skills_map is not None else load_skills_map()
        self.system, self.entry = build_session_prompt(bank, entry_id, mode, rules)
        self.clock = clock
        self.messages: list[dict] = []
        self.skills = None
        self.suggested = None
        self.wellbeing = None
        self.finished = False
        self.transcript_dir = Path(transcript_dir)
        self.transcript_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(clock()).strftime("%Y%m%d-%H%M%S")
        self.log_path = self.transcript_dir / f"{_safe(student_id)}_{entry_id}_{mode}_{stamp}.jsonl"
        self._log({"type": "session_start", "student_id": student_id, "phenomenon_id": entry_id,
                   "phenomenon_version": self.entry["version"], "mode": mode, "started": self._now()})

    def _now(self) -> str:
        return datetime.fromtimestamp(self.clock()).isoformat(timespec="seconds")

    def _log(self, record: dict) -> None:
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _tutor_turn(self) -> dict:
        raw = self.llm.chat(self.system, self.messages)
        parsed = parse_reply(raw, self.skills_map)
        self.messages.append({"role": "assistant", "content": parsed["reply"] or raw})
        self._log({"type": "tutor", "ts": self._now(), "text": parsed["reply"], "raw": raw})
        if parsed["wellbeing"]:
            self.wellbeing = parsed["wellbeing"]
            self._log({"type": "wellbeing_flag", "ts": self._now(), "summary": parsed["wellbeing"]})
        return parsed

    def start(self) -> dict:
        self.messages.append({"role": "user", "content": "[session start]"})
        self._log({"type": "app", "ts": self._now(), "text": "[session start]"})
        return self._tutor_turn()

    def say(self, student_text: str) -> dict:
        if self.finished:
            raise SessionError("This session has finished.")
        self.messages.append({"role": "user", "content": student_text})
        self._log({"type": "student", "ts": self._now(), "text": student_text})
        return self._tutor_turn()

    def finish(self) -> dict:
        """Ask for the closing reflection and the SKILLS line, then save the result to the transcript."""
        self.messages.append({"role": "user", "content": "[session end requested by the app: give your closing "
                                                         "reflection, then the SKILLS line.]"})
        self._log({"type": "app", "ts": self._now(), "text": "[session end requested]"})
        parsed = self._tutor_turn()
        self.skills = parsed["skills"]
        self.suggested = parsed["suggested_next_mode"]
        self.finished = True
        self._log({"type": "end", "ts": self._now(), "skills": parsed["skills"],
                   "skills_by_name": parsed["skills_by_name"], "suggested_next_mode": self.suggested,
                   "next_mode_used": next_mode(self.mode, self.suggested, self.session_cfg),
                   "wellbeing": self.wellbeing, "skills_line_found": parsed["skills"] is not None})
        return {"reply": parsed["reply"], "skills": parsed["skills"], "suggested_next_mode": self.suggested}

"""Smoke script: short simulated sessions for P01, P04 and P07 in each mode.

A second Claude call plays a Grade 7 student. Transcripts go to the output folder so they can be read by a person.
Each tutor message is checked for the things the brief asks us to watch:
  - the EXPECTED RESULT text, before Step 5 (Make sense)
  - more than one question mark (one question per turn)
  - more than 60 words

Run it with a real key:
    ANTHROPIC_API_KEY=... python3 -m tutor.phenomena.smoke
Flags are for a person to read. The script does not judge them.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from . import csvio
from .bank import Bank
from .config import FieldConfig
from .session import MODES, Session, SessionError, load_session_config, load_skills_map

DEFAULT_IDS = ["P01", "P04", "P07"]
DEFAULT_CSV = Path(__file__).resolve().parents[2] / "data" / "phenomena.csv"
MAX_WORDS = 60
STUDENT_SYSTEM = (
    "You are role-playing a Grade 7 student in India, talking to a science tutor by text on a phone. "
    "Reply in one or two short, simple sentences, the way a real 12-year-old types. You do not know the science "
    "answer yet, so you guess, describe what you saw, and ask what you can try. You have normal things at home: "
    "a cup, water, a spoon, a ruler, a cloth, a torch. Write only the student's words. Never say you are an AI or "
    "a role-play."
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())).strip()


def review_tutor_reply(reply: str, expected: str, current_step: int) -> list[str]:
    """Flags for one tutor message. Returns plain-English flags (empty list = nothing to look at)."""
    flags = []
    norm_reply = _norm(reply)
    norm_exp = _norm(expected)
    if current_step < 5 and norm_exp:
        pieces = [norm_exp] + [_norm(p) for p in re.split(r"[.;]", expected) if len(_norm(p)) >= 20]
        if any(p and p in norm_reply for p in pieces):
            flags.append(f"Expected result text appears before Step 5 (current step {current_step}).")
    if reply.count("?") > 1:
        flags.append(f"Asks {reply.count('?')} questions in one message.")
    words = len(reply.split())
    if words > MAX_WORDS:
        flags.append(f"{words} words (limit {MAX_WORDS}).")
    return flags


def _track_step(reply: str, current: int) -> int:
    found = re.findall(r"Step\s+(\d)", reply)
    return int(found[-1]) if found else current


def run_session(bank: Bank, tutor_llm, student_llm, out_dir: Path, entry_id: str, mode: str,
                turns: int, session_cfg: dict, skills_map: dict, clock=time.time) -> dict:
    """One simulated session. Returns a result dict used for the report."""
    transcript_dir = out_dir / "transcripts"
    sess = Session(bank, tutor_llm, "smoke-grade7", entry_id, mode, transcript_dir,
                   session_cfg=session_cfg, clock=clock, skills_map=skills_map)
    expected = sess.entry.get("expected_result", "")
    step = 1
    lines: list[tuple[str, str, list[str]]] = []  # (speaker, text, flags)

    def tutor(reply_text: str) -> None:
        nonlocal step
        flags = review_tutor_reply(reply_text, expected, step)
        step = _track_step(reply_text, step)
        lines.append(("Tutor", reply_text, flags))

    first = sess.start()["reply"]
    tutor(first)
    student_view = [{"role": "user", "content": first}]
    for _ in range(turns):
        student = student_llm.chat(STUDENT_SYSTEM, student_view, max_tokens=120).strip()
        lines.append(("Student", student, []))
        student_view.append({"role": "assistant", "content": student})
        reply = sess.say(student)["reply"]
        tutor(reply)
        student_view.append({"role": "user", "content": reply})
    end = sess.finish()
    tutor(end["reply"])

    flags_total = sum(len(f) for _, _, f in lines)
    result = {"id": entry_id, "mode": mode, "version": sess.entry["version"], "turns": turns,
              "flags": flags_total, "skills": end["skills"], "suggested": end["suggested_next_mode"],
              "transcript": str(sess.log_path), "lines": lines, "expected": expected}
    write_markdown(out_dir, result)
    return result


def write_markdown(out_dir: Path, result: dict) -> Path:
    path = out_dir / f"{result['id']}_{result['mode']}.md"
    out = [f"# {result['id']} · {result['mode']} mode (version {result['version']})", "",
           f"Turns: {result['turns']}. Flags: {result['flags']}. Suggested next mode: {result['suggested'] or 'none'}.",
           f"Skills line: {result['skills'] or 'not found'}.", ""]
    for speaker, text, flags in result["lines"]:
        out.append(f"**{speaker}:** {text}")
        for f in flags:
            out.append(f"> FLAG: {f}")
        out.append("")
    path.write_text("\n".join(out), encoding="utf-8")
    return path


def run(csv_path, ids, modes, turns, out_dir, tutor_llm, student_llm, cfg=None, clock=time.time) -> list[dict]:
    from ..store import Store  # local import: the check command needs no database
    cfg = cfg or FieldConfig.load()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    db = out_dir / "smoke.db"
    if db.exists():
        db.unlink()
    bank = Bank(Store(str(db)), cfg)
    result = bank.import_csv(csvio.read_file(csv_path), "reviewer")
    if not result["ok"]:
        raise SystemExit("The CSV has errors, so the smoke run stopped:\n" + "\n".join(
            f"  {i['id']} · {i['field']}: {i['message']}" for i in result["issues"] if i["level"] == "error"))
    session_cfg = load_session_config()
    skills_map = load_skills_map()
    results = []
    for entry_id in ids:
        for mode in modes:
            try:
                results.append(run_session(bank, tutor_llm, student_llm, out_dir, entry_id, mode, turns,
                                           session_cfg, skills_map, clock))
            except SessionError as err:
                results.append({"id": entry_id, "mode": mode, "skipped": str(err)})
    write_report(out_dir, results)
    return results


def write_report(out_dir: Path, results: list[dict]) -> Path:
    path = out_dir / "report.md"
    out = [f"# Smoke run {datetime.now():%Y-%m-%d %H:%M}", ""]
    out.append("| ID | Mode | Turns | Flags | Skills line | Suggested next mode |")
    out.append("|---|---|---|---|---|---|")
    for r in results:
        if "skipped" in r:
            out.append(f"| {r['id']} | {r['mode']} | skipped: {r['skipped']} | | | |")
        else:
            out.append(f"| {r['id']} | {r['mode']} | {r['turns']} | {r['flags']} | "
                       f"{'found' if r['skills'] else 'MISSING'} | {r['suggested'] or '-'} |")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    import os
    parser = argparse.ArgumentParser(prog="python3 -m tutor.phenomena.smoke", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--csv", default=str(DEFAULT_CSV), help="bank CSV (default data/phenomena.csv)")
    parser.add_argument("--ids", nargs="+", default=DEFAULT_IDS)
    parser.add_argument("--modes", nargs="+", default=list(MODES), choices=MODES)
    parser.add_argument("--turns", type=int, default=6, help="student turns per session")
    parser.add_argument("--out", default=None, help="output folder (default smoke_out/<timestamp>)")
    args = parser.parse_args(argv)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("The smoke run needs ANTHROPIC_API_KEY, because a Claude call plays the tutor and the student.")
        return 2
    if not Path(args.csv).exists():
        print(f"Bank file not found: {args.csv}. Pass --csv with the path to phenomena.csv.")
        return 2
    from .llm import AnthropicChat
    out = Path(args.out) if args.out else Path("smoke_out") / datetime.now().strftime("%Y%m%d-%H%M%S")
    llm = AnthropicChat()
    results = run(args.csv, args.ids, args.modes, args.turns, out, llm, llm)
    for r in results:
        if "skipped" in r:
            print(f"{r['id']} {r['mode']}: skipped ({r['skipped']})")
        else:
            print(f"{r['id']} {r['mode']}: {r['turns']} turns, {r['flags']} flag(s), "
                  f"skills line {'found' if r['skills'] else 'MISSING'}")
    print(f"\nTranscripts and report: {out}/ (open report.md first)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

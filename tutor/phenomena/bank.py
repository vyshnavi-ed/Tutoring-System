"""Phenomena bank storage: entries, versions, the status workflow and CSV import/export.

Each entry keeps two copies:
- latest: the newest saved version. Teachers edit this.
- live: the version the tutor reads. It changes only when a version is set to Ready or In pilot.
So editing a Ready entry creates a new version marked Needs review, and the tutor keeps the old Ready version until a
reviewer approves the change. Draft and Needs review entries never reach the tutor.
"""
from __future__ import annotations

import json
import re
import time

from . import checks, csvio
from .config import FieldConfig

ROLES = ("teacher", "reviewer")
REVIEWER_ONLY = ("Ready", "In pilot", "Retired")
NEEDS_CHECKS = ("Ready", "In pilot", "Needs review")
ID_RE = re.compile(r"P(\d+)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS phenomena (
    id TEXT PRIMARY KEY, grade TEXT, subject TEXT, status TEXT NOT NULL,
    latest_version INTEGER NOT NULL, latest_json TEXT NOT NULL,
    live_version INTEGER, live_status TEXT, live_json TEXT,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS phenomena_versions (
    id TEXT NOT NULL, version INTEGER NOT NULL, status TEXT NOT NULL, data_json TEXT NOT NULL,
    role TEXT, note TEXT, ts REAL NOT NULL,
    PRIMARY KEY (id, version)
);
"""


class BankError(Exception):
    """A change the bank refuses. The message is written for the teacher."""


class Bank:
    def __init__(self, store, cfg: FieldConfig | None = None):
        self.store = store
        self.cfg = cfg or FieldConfig.load()
        with store.lock:
            store.conn.executescript(SCHEMA)

    # ----- helpers
    def _clean(self, data: dict) -> dict:
        """Keep only the teacher-written fields, as stripped strings."""
        return {k: str(data.get(k) or "").strip() for k in self.cfg.data_keys}

    def _entry(self, row: dict) -> dict:
        data = json.loads(row["latest_json"])
        return {**data, "id": row["id"], "status": row["status"],
                "latest_version": row["latest_version"], "live_version": row["live_version"],
                "live_status": row["live_status"]}

    def _write_version(self, entry_id: str, data: dict, status: str, role: str, note: str, now: float) -> int:
        cur = self.store._rows("SELECT latest_version FROM phenomena WHERE id=?", (entry_id,))
        version = (cur[0]["latest_version"] if cur else 0) + 1
        self.store._exec(
            "INSERT INTO phenomena_versions (id, version, status, data_json, role, note, ts) VALUES (?,?,?,?,?,?,?)",
            (entry_id, version, status, json.dumps(data), role, note, now))
        return version

    def _check_role(self, role: str) -> None:
        if role not in ROLES:
            raise BankError(f"Unknown role '{role}'. Use one of: {', '.join(ROLES)}.")

    # ----- reading
    def get(self, entry_id: str) -> dict | None:
        rows = self.store._rows("SELECT * FROM phenomena WHERE id=?", (entry_id,))
        return self._entry(rows[0]) if rows else None

    def entries(self, status: str | None = None) -> list[dict]:
        rows = self.store._rows("SELECT * FROM phenomena ORDER BY id")
        out = [self._entry(r) for r in rows]
        return [e for e in out if status is None or e["status"] == status]

    def tutor_entry(self, entry_id: str) -> dict | None:
        """The live copy of one entry, if it is in a tutor status. None for Draft, Needs review, Retired or missing."""
        rows = self.store._rows("SELECT * FROM phenomena WHERE id=?", (entry_id,))
        if not rows or rows[0]["live_json"] is None or rows[0]["live_status"] not in self.cfg.bank["tutor_statuses"]:
            return None
        r = rows[0]
        return {**json.loads(r["live_json"]), "id": r["id"], "status": r["live_status"], "version": r["live_version"]}

    def entries_with_status(self, statuses: list[str]) -> list[dict]:
        return [e for e in self.entries() if e["status"] in statuses]

    def versions(self, entry_id: str) -> list[dict]:
        return self.store._rows(
            "SELECT version, status, role, note, ts FROM phenomena_versions WHERE id=? ORDER BY version", (entry_id,))

    def tutor_entries(self, grade: str | None = None, subject: str | None = None) -> list[dict]:
        """Only the live copy of entries in a tutor status (Ready or In pilot). This is all the tutor may see."""
        sql = "SELECT * FROM phenomena WHERE live_json IS NOT NULL"
        args: list = []
        if grade:
            sql += " AND grade=?"; args.append(grade)
        if subject:
            sql += " AND subject=?"; args.append(subject)
        out = []
        for r in self.store._rows(sql + " ORDER BY id", tuple(args)):
            if r["live_status"] in self.cfg.bank["tutor_statuses"]:
                out.append({**json.loads(r["live_json"]), "id": r["id"], "status": r["live_status"]})
        return out

    def next_id(self) -> str:
        nums = [int(m.group(1)) for r in self.store._rows("SELECT id FROM phenomena")
                if (m := ID_RE.fullmatch(r["id"]))]
        return f"P{(max(nums) if nums else 0) + 1:02d}"

    # ----- writing
    def create(self, data: dict, role: str, note: str = "") -> dict:
        """Save a new entry as Draft. Drafts may be incomplete; only submit and approve need checks to pass."""
        self._check_role(role)
        clean = self._clean(data)
        entry_id = str(data.get("id") or "").strip() or self.next_id()
        if self.get(entry_id):
            raise BankError(f"{entry_id} already exists. Edit it instead.")
        now = time.time()
        self.store._exec(
            "INSERT INTO phenomena (id, grade, subject, status, latest_version, latest_json, updated)"
            " VALUES (?,?,?,?,?,?,?)",
            (entry_id, clean["grade"], clean["subject"], "Draft", 0, json.dumps(clean), now))
        version = self._write_version(entry_id, clean, "Draft", role, note or "created", now)
        self.store._exec("UPDATE phenomena SET latest_version=? WHERE id=?", (version, entry_id))
        return self.get(entry_id)

    def save_edit(self, entry_id: str, data: dict, role: str, note: str = "") -> dict:
        """Save changed content as a new version. A Ready or In pilot entry drops to Needs review and its live copy
        stays as it was. An unchanged save creates no version."""
        self._check_role(role)
        current = self.get(entry_id)
        if not current:
            raise BankError(f"{entry_id} does not exist.")
        clean = self._clean(data)
        old = self._clean(current)
        if clean == old:
            return current
        status = "Needs review" if current["status"] in ("Ready", "In pilot") else current["status"]
        now = time.time()
        version = self._write_version(entry_id, clean, status, role, note or "edited", now)
        self.store._exec(
            "UPDATE phenomena SET grade=?, subject=?, status=?, latest_version=?, latest_json=?, updated=?"
            " WHERE id=?",
            (clean["grade"], clean["subject"], status, version, json.dumps(clean), now, entry_id))
        return self.get(entry_id)

    def status_problem(self, entry: dict, target: str, role: str) -> str | None:
        """Why a status change is refused, or None if allowed. `entry` is the full entry as it would be saved."""
        bank = self.cfg.bank
        if target not in bank["statuses"]:
            return f"Status must be one of: {', '.join(bank['statuses'])}."
        if target in REVIEWER_ONLY and role != "reviewer":
            return f"Only a reviewer can set {target}. Set it to Needs review instead."
        if target in NEEDS_CHECKS:
            issues = [i for i in checks.check_entry(entry, self.cfg) if i["level"] == "error"]
            if issues:
                return f"Fix these first: {issues[0]['field']}: {issues[0]['message']} ({len(issues)} error(s) in total)."
        return None

    def set_status(self, entry_id: str, target: str, role: str, note: str = "") -> dict:
        self._check_role(role)
        current = self.get(entry_id)
        if not current:
            raise BankError(f"{entry_id} does not exist.")
        if target == current["status"]:
            return current
        problem = self.status_problem({**self._clean(current), "id": entry_id, "status": target}, target, role)
        if problem:
            raise BankError(problem)
        now = time.time()
        data = self._clean(current)
        version = self._write_version(entry_id, data, target, role, note or f"status to {target}", now)
        live_json, live_status, live_version = current.get("live_json"), current["live_status"], current["live_version"]
        if target in self.cfg.bank["tutor_statuses"]:
            live_json = json.dumps(data)
            live_status, live_version = target, version
        elif target == "Retired":
            live_json, live_status, live_version = None, "Retired", version
        self.store._exec(
            "UPDATE phenomena SET status=?, latest_version=?, updated=?, live_json=?, live_status=?, live_version=?"
            " WHERE id=?",
            (target, version, now, live_json, live_status, live_version, entry_id))
        return self.get(entry_id)

    # ----- CSV
    def export_csv(self, statuses: list[str] | None = None) -> str:
        entries = self.entries_with_status(statuses) if statuses else self.entries()
        return csvio.to_csv(entries, self.cfg)

    def import_csv(self, text: str, role: str, note: str = "import") -> dict:
        """All or nothing. Checks every row first; if any error, nothing is written.
        A row whose ID exists updates that entry; a row with a new (or blank) ID creates one.
        A blank Status means Draft for new entries and no change for existing ones.
        Returns created / updated / needs_review ID lists. needs_review = a Ready or In pilot entry whose content changed,
        so it now waits for a reviewer and the tutor keeps the old version."""
        self._check_role(role)
        rows, unknown, missing = csvio.parse(text, self.cfg)
        for row in rows:
            if not row["id"]:
                row["id"] = self.next_id()  # assigned now so the checks can name the row
        existing = {row["id"]: self.get(row["id"]) for row in rows}
        blank_status = set()  # rows that did not name a status: keep whatever status the entry ends up with
        for row in rows:
            prior = existing[row["id"]]
            if not row["status"]:
                blank_status.add(row["id"])
                row["status"] = prior["status"] if prior else "Draft"
        issues = checks.check_entries(rows, self.cfg, unknown, missing)
        if not checks.has_errors(issues):
            for row in rows:
                prior = existing[row["id"]]
                current_status = prior["status"] if prior else "Draft"
                if row["status"] != current_status:
                    entry = {**self._clean(row), "id": row["id"], "status": row["status"]}
                    problem = self.status_problem(entry, row["status"], role)
                    if problem:
                        issues.append(checks._issue(row["id"], "status", "error", problem))
        if checks.has_errors(issues):
            return {"ok": False, "written": 0, "checked": len(rows), "issues": issues,
                    "created": [], "updated": [], "needs_review": []}

        created, updated, needs_review = [], [], []
        for row in rows:
            entry_id = row["id"]
            data = {k: row[k] for k in self.cfg.data_keys}
            prior = existing[entry_id]
            if prior is None:
                self.create({**data, "id": entry_id}, role, note)
                created.append(entry_id)
            else:
                after = self.save_edit(entry_id, data, role, note)
                changed = after["latest_version"] != prior["latest_version"]
                if changed and row["status"] != after["status"] and entry_id not in blank_status:
                    self.set_status(entry_id, row["status"], role, note)
                if changed:
                    final = self.get(entry_id)["status"]
                    if prior["status"] in ("Ready", "In pilot") and final == "Needs review":
                        needs_review.append(entry_id)
                    else:
                        updated.append(entry_id)
                continue
            if entry_id not in blank_status and row["status"] != self.get(entry_id)["status"]:
                self.set_status(entry_id, row["status"], role, note)
        return {"ok": True, "written": len(rows), "checked": len(rows), "issues": issues,
                "created": created, "updated": updated, "needs_review": needs_review}

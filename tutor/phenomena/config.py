"""Loads the phenomena bank's config files (config/fields.json, chapters.json, bank.json).

To add a field, add one entry to config/fields.json. Nothing else in the code needs to change."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"
VISIBILITY = ("show", "hidden", "omit")
REQUIRED = ("yes", "no", "hands-on")
MODES = ("structured", "guided", "open")


class FieldConfig:
    def __init__(self, fields: list[dict], chapters: dict, bank: dict):
        self.fields = fields
        self.by_key = {f["key"]: f for f in fields}
        self.by_header = {f["header"]: f for f in fields}
        self.chapters = chapters
        self.bank = bank
        self.validate()

    @classmethod
    def load(cls, config_dir: str | Path | None = None) -> "FieldConfig":
        d = Path(config_dir) if config_dir else CONFIG_DIR
        fields = json.loads((d / "fields.json").read_text(encoding="utf-8"))["fields"]
        chapters = json.loads((d / "chapters.json").read_text(encoding="utf-8"))["chapters"]
        bank = json.loads((d / "bank.json").read_text(encoding="utf-8"))
        return cls(fields, chapters, bank)

    def validate(self) -> None:
        keys = [f["key"] for f in self.fields]
        headers = [f["header"] for f in self.fields]
        if len(set(keys)) != len(keys):
            raise ValueError("config/fields.json: two fields have the same key")
        if len(set(headers)) != len(headers):
            raise ValueError("config/fields.json: two fields have the same CSV header")
        for f in self.fields:
            if f.get("required") not in REQUIRED:
                raise ValueError(f"config/fields.json: {f['key']} has an unknown 'required' value")
            vis = f.get("visibility", {})
            for mode in MODES:
                if vis.get(mode) not in VISIBILITY:
                    raise ValueError(f"config/fields.json: {f['key']} needs a visibility for {mode}")

    def headers(self) -> list[str]:
        return [f["header"] for f in self.fields]

    @property
    def data_keys(self) -> list[str]:
        """Field keys that hold teacher-written content (not the ID or Status, which the app sets)."""
        return [f["key"] for f in self.fields if f["key"] not in ("id", "status")]

    def grades(self) -> list[str]:
        return list(self.bank["grades"])


def match_chapter(value: str, grade: str, chapters: dict) -> str | None:
    """Return the canonical chapter string if `value` names a chapter for this grade, else None.
    Accepts "5 Measurement of Length and Motion" or just "Measurement of Length and Motion"."""
    value = (value or "").strip()
    if not value:
        return None
    for chapter in chapters.get(str(grade), []):
        title = chapter.split(" ", 1)[1]
        if value == chapter or value == title:
            return chapter
    return None

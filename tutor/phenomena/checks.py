"""Bank checks. One set of rules, used on teacher submit, on CSV import, and by `python3 -m tutor.phenomena check`.

Each issue names the ID and the field. Errors block submit and import; warnings are shown and allowed."""
from __future__ import annotations

import re

from .config import FieldConfig, match_chapter

ID_PATTERN = re.compile(r"P\d+")


def _issue(entry_id: str, field: str, level: str, message: str) -> dict:
    return {"id": entry_id, "field": field, "level": level, "message": message}


def is_none(value: str) -> bool:
    return (value or "").strip().lower() == "none"


def check_entry(entry: dict, cfg: FieldConfig, id_counts: dict[str, int] | None = None) -> list[dict]:
    """Check one entry (a dict keyed by field key). `id_counts` maps ID -> how many entries use it."""
    entry_id = (entry.get("id") or "").strip()
    label_id = entry_id or "(no ID)"
    issues: list[dict] = []
    bank = cfg.bank

    # ID
    if not entry_id:
        issues.append(_issue(label_id, "id", "error", "The ID is missing."))
    elif not ID_PATTERN.fullmatch(entry_id):
        issues.append(_issue(entry_id, "id", "error", "The ID must be a P and a number, like P01."))
    elif id_counts and id_counts.get(entry_id, 0) > 1:
        issues.append(_issue(entry_id, "id", "error", "This ID is used by more than one row."))

    # Allowed values
    grade = (entry.get("grade") or "").strip()
    if grade and grade not in bank["grades"]:
        issues.append(_issue(label_id, "grade", "error", "Grade must be 6, 7 or 8."))
    subject = (entry.get("subject") or "").strip()
    if subject and subject not in bank["subjects"]:
        issues.append(_issue(label_id, "subject", "error", f"Subject must be one of: {', '.join(bank['subjects'])}."))
    status = (entry.get("status") or "").strip()
    if status and status not in bank["statuses"]:
        issues.append(_issue(label_id, "status", "error", f"Status must be one of: {', '.join(bank['statuses'])}."))
    chapter = (entry.get("chapter") or "").strip()
    if chapter and grade in bank["grades"] and match_chapter(chapter, grade, cfg.chapters) is None:
        issues.append(_issue(label_id, "chapter", "error",
                             f"The chapter is not in the Grade {grade} chapter list."))

    # Required fields
    hands_on = entry.get("hands_on", "")
    no_hands_on = is_none(hands_on)
    for f in cfg.fields:
        key, req = f["key"], f["required"]
        value = (entry.get(key) or "").strip()
        if req == "yes" and not value:
            issues.append(_issue(label_id, key, "error", f"{f['label']} is required."))
        elif req == "hands-on" and not no_hands_on and hands_on.strip() and not value:
            issues.append(_issue(label_id, key, "error",
                                 f"{f['label']} is required when the phenomenon is investigated hands-on."))
        elif req == "hands-on" and no_hands_on and value:
            issues.append(_issue(label_id, key, "warning",
                                 f"{f['label']} is filled in, but Investigated hands-on is None. Leave it blank."))

    # Safety: liquids or food need an explicit "Don't taste"
    safety = (entry.get("safety") or "").lower()
    if safety and "taste" not in safety:
        words = [w for w in bank["safety_words_needing_taste_warning"]
                 if re.search(rf"\b{re.escape(w)}\b", safety)]
        if words:
            issues.append(_issue(label_id, "safety", "warning",
                                 f"Safety mentions {', '.join(words)} but not \"Don't taste\"."))
    return issues


def check_entries(entries: list[dict], cfg: FieldConfig, unknown_columns=(), missing_columns=()) -> list[dict]:
    """Check a list of entries, including duplicate IDs across the list and the CSV's column headers."""
    issues = [_issue("(file)", column, "warning",
                     f'The CSV column "{column}" is not in the field config, so it is skipped.')
              for column in unknown_columns]
    issues += [_issue("(file)", column, "warning",
                      f'The CSV has no "{column}" column, so those values are blank.')
               for column in missing_columns]
    counts: dict[str, int] = {}
    for entry in entries:
        eid = (entry.get("id") or "").strip()
        if eid:
            counts[eid] = counts.get(eid, 0) + 1
    for entry in entries:
        issues.extend(check_entry(entry, cfg, counts))
    return issues


def has_errors(issues: list[dict]) -> bool:
    return any(i["level"] == "error" for i in issues)


def summarise(issues: list[dict], entry_count: int) -> str:
    """A short, plain-English report a teacher can follow."""
    errors = [i for i in issues if i["level"] == "error"]
    warnings = [i for i in issues if i["level"] == "warning"]
    lines = [f"Checked {entry_count} entries: {len(errors)} error(s), {len(warnings)} warning(s)."]
    if not issues:
        lines.append("All checks passed.")
    for i in errors:
        lines.append(f"  ERROR    {i['id']} · {i['field']}: {i['message']}")
    for i in warnings:
        lines.append(f"  warning  {i['id']} · {i['field']}: {i['message']}")
    return "\n".join(lines)

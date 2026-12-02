"""Phenomena bank, phase 1: config, CSV round trip, checks, status workflow and import."""
import pytest

from tutor.phenomena import checks, csvio
from tutor.phenomena.bank import Bank, BankError
from tutor.phenomena.config import FieldConfig
from tutor.store import Store


@pytest.fixture
def cfg():
    return FieldConfig.load()


@pytest.fixture
def bank(tmp_path, cfg):
    return Bank(Store(str(tmp_path / "bank.db")), cfg)


def good(**over):
    """A complete, valid entry (no ID or status; the bank sets those)."""
    data = {
        "grade": "7", "subject": "Physics", "chapter": "3 Electricity: Circuits and their Components",
        "phenomenon": "A bulb lights only when the wire touches both ends of the battery.",
        "driving_question": "What does a closed path need for current to flow?",
        "must_be_told": "Current flows only in a closed loop (told after the first test).",
        "observation_discussion": "Students see that breaking the loop switches the bulb off.",
        "hands_on": "Yes", "evidence_provided": "Meter readings with the switch open and closed.",
        "what_to_change": "Gap in the wire", "what_to_measure": "Bulb on or off",
        "keep_same": "Battery and bulb", "model_procedure": "Build the loop, then open the gap.",
        "observation_prompts": "Where does the light go out?", "open_sparks": "What if we add a second bulb?",
        "expected_result": "The bulb is off when the loop is open.", "science_idea": "A closed circuit is needed.",
        "misconceptions": "Current is used up by the first bulb.", "materials": "Battery, wires, bulb, holder",
        "safety": "Keep wires away from the mouth. Don't taste battery terminals.", "time_needed": "30 minutes",
    }
    data.update(over)
    return data


def with_id(data, entry_id="P01", status="Draft"):
    return {**data, "id": entry_id, "status": status}


# ----- config

def test_config_loads_and_validates(cfg):
    assert len(cfg.fields) == 23
    assert cfg.by_header["ID"]["key"] == "id"
    assert "7" in cfg.chapters and len(cfg.chapters["7"]) == 12


def test_config_rejects_duplicate_headers(tmp_path):
    (tmp_path / "fields.json").write_text(
        '{"fields": [{"key": "a", "header": "X", "required": "no", "visibility": '
        '{"structured": "show", "guided": "show", "open": "show"}},'
        ' {"key": "b", "header": "X", "required": "no", "visibility": '
        '{"structured": "show", "guided": "show", "open": "show"}}]}', encoding="utf-8")
    (tmp_path / "chapters.json").write_text('{"chapters": {}}', encoding="utf-8")
    (tmp_path / "bank.json").write_text('{"grades": [], "subjects": [], "statuses": [], "tutor_statuses": [],'
                                        ' "safety_words_needing_taste_warning": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="same CSV header"):
        FieldConfig.load(tmp_path)


# ----- CSV

def test_csv_round_trip_keeps_commas_quotes_and_line_breaks(cfg):
    tricky = good(phenomenon='Line one, with a comma.\nLine two with "quotes".')
    text = csvio.to_csv([with_id(tricky)], cfg)
    rows, unknown, missing = csvio.parse(text, cfg)
    assert unknown == [] and missing == []
    assert rows[0]["phenomenon"] == tricky["phenomenon"]
    assert rows[0]["id"] == "P01"


def test_reordered_and_unknown_columns_still_map_by_header(cfg):
    import csv
    import io
    text = csvio.to_csv([with_id(good())], cfg)
    table = list(csv.reader(io.StringIO(text)))
    # Put the columns in reverse order and add an unknown column.
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Spare notes"] + table[0][::-1])
    w.writerow(["hi"] + table[1][::-1])
    rows, unknown, missing = csvio.parse(out.getvalue(), cfg)
    assert unknown == ["Spare notes"]
    assert rows[0]["id"] == "P01"
    assert rows[0]["grade"] == "7"
    assert missing == []


def test_missing_column_is_reported_as_warning(cfg):
    text = csvio.to_csv([with_id(good())], cfg).replace("Time needed", "Other", 1)
    rows, unknown, missing = csvio.parse(text, cfg)
    assert "Time needed" in missing
    issues = checks.check_entries(rows, cfg, unknown, missing)
    assert any(i["level"] == "warning" and "Time needed" in i["message"] for i in issues)


# ----- checks

def test_complete_entry_passes_checks(cfg):
    assert checks.check_entry(with_id(good()), cfg) == []


def test_missing_required_field_is_an_error(cfg):
    issues = checks.check_entry(with_id(good(misconceptions="")), cfg)
    assert any(i["level"] == "error" and i["field"] == "misconceptions" for i in issues)


def test_bad_id_grade_and_subject(cfg):
    issues = checks.check_entry(with_id(good(grade="9", subject="Maths"), "X1"), cfg)
    fields = {(i["field"], i["level"]) for i in issues}
    assert ("id", "error") in fields
    assert ("grade", "error") in fields
    assert ("subject", "error") in fields


def test_chapter_must_be_in_the_grade_list(cfg):
    issues = checks.check_entry(with_id(good(chapter="3 Made up")), cfg)
    assert any(i["field"] == "chapter" and i["level"] == "error" for i in issues)


def test_chapter_accepts_title_without_number(cfg):
    assert checks.check_entry(with_id(good(chapter="Electricity: Circuits and their Components")), cfg) == []


def test_duplicate_ids_are_errors(cfg):
    issues = checks.check_entries([with_id(good()), with_id(good())], cfg)
    assert sum(1 for i in issues if i["field"] == "id" and i["level"] == "error") == 2


def test_hands_on_none_with_hands_on_fields_is_a_warning(cfg):
    issues = checks.check_entry(with_id(good(hands_on="None", what_to_change="Gap")), cfg)
    assert any(i["level"] == "warning" and i["field"] == "what_to_change" for i in issues)
    assert not any(i["level"] == "error" for i in issues)


def test_hands_on_yes_needs_hands_on_fields(cfg):
    issues = checks.check_entry(with_id(good(what_to_change="")), cfg)
    assert any(i["level"] == "error" and i["field"] == "what_to_change" for i in issues)


def test_liquid_safety_without_dont_taste_warns(cfg):
    issues = checks.check_entry(with_id(good(safety="Use a cup of water carefully.")), cfg)
    assert any(i["level"] == "warning" and i["field"] == "safety" for i in issues)


# ----- bank workflow

def test_draft_never_reaches_the_tutor(bank):
    bank.create(good(), "teacher")
    assert bank.tutor_entries() == []


def test_needs_review_never_reaches_the_tutor(bank):
    bank.create(good(), "teacher")
    bank.set_status("P01", "Needs review", "teacher")
    assert bank.tutor_entries() == []


def test_teacher_cannot_approve(bank):
    bank.create(good(), "teacher")
    bank.set_status("P01", "Needs review", "teacher")
    with pytest.raises(BankError, match="Only a reviewer"):
        bank.set_status("P01", "Ready", "teacher")


def test_submit_blocked_while_checks_fail(bank):
    bank.create(good(misconceptions=""), "teacher")
    with pytest.raises(BankError, match="Fix these first"):
        bank.set_status("P01", "Needs review", "teacher")


def test_reviewer_approval_puts_entry_live(bank):
    bank.create(good(), "teacher")
    bank.set_status("P01", "Needs review", "teacher")
    bank.set_status("P01", "Ready", "reviewer")
    live = bank.tutor_entries(grade="7", subject="Physics")
    assert [e["id"] for e in live] == ["P01"]
    assert live[0]["status"] == "Ready"


def test_editing_a_ready_entry_keeps_the_old_version_live(bank):
    bank.create(good(), "teacher")
    bank.set_status("P01", "Needs review", "teacher")
    bank.set_status("P01", "Ready", "reviewer")
    edited = good(phenomenon="A new wording of the bulb test.")
    after = bank.save_edit("P01", edited, "teacher")
    assert after["status"] == "Needs review"
    live = bank.tutor_entries()
    assert live[0]["phenomenon"] == "A bulb lights only when the wire touches both ends of the battery."
    bank.set_status("P01", "Ready", "reviewer")
    assert bank.tutor_entries()[0]["phenomenon"] == "A new wording of the bulb test."


def test_retired_leaves_the_tutor(bank):
    bank.create(good(), "teacher")
    bank.set_status("P01", "Needs review", "teacher")
    bank.set_status("P01", "Ready", "reviewer")
    bank.set_status("P01", "Retired", "reviewer")
    assert bank.tutor_entries() == []


def test_versions_are_recorded(bank):
    bank.create(good(), "teacher")
    bank.save_edit("P01", good(phenomenon="Changed."), "teacher")
    bank.save_edit("P01", good(phenomenon="Changed."), "teacher")  # no change: no new version
    versions = bank.versions("P01")
    assert [v["version"] for v in versions] == [1, 2]
    assert bank.get("P01")["latest_version"] == 2


def test_next_id_follows_existing_ids(bank):
    bank.create(good(), "teacher")
    bank.create(good(), "teacher")
    assert bank.get("P02") is not None
    assert bank.next_id() == "P03"


# ----- import and export

def test_import_is_all_or_nothing(bank, cfg):
    ok = csvio.to_csv([with_id(good(), "P01")], cfg)
    bad_row = with_id(good(misconceptions=""), "P02")
    text = csvio.to_csv([with_id(good(), "P01"), bad_row], cfg)
    result = bank.import_csv(text, "teacher")
    assert result["ok"] is False
    assert bank.entries() == []
    result = bank.import_csv(ok, "teacher")
    assert result["ok"] is True and result["created"] == ["P01"]


def test_teacher_import_cannot_set_ready(bank, cfg):
    text = csvio.to_csv([with_id(good(), "P01", status="Ready")], cfg)
    result = bank.import_csv(text, "teacher")
    assert result["ok"] is False
    assert any(i["field"] == "status" for i in result["issues"])


def test_import_reports_entries_sent_back_to_review(bank, cfg):
    bank.create(good(), "teacher")
    bank.set_status("P01", "Needs review", "teacher")
    bank.set_status("P01", "Ready", "reviewer")
    changed = csvio.to_csv([with_id(good(phenomenon="Changed by import."), "P01", status="Ready")], cfg)
    result = bank.import_csv(changed, "reviewer")
    assert result["ok"] is True
    assert result["needs_review"] == []  # the reviewer's import says Ready, so it goes live straight away
    assert bank.get("P01")["status"] == "Ready"
    assert bank.tutor_entries()[0]["phenomenon"] == "Changed by import."


def test_import_sends_changed_ready_entry_to_review_when_status_is_left_alone(bank, cfg):
    bank.create(good(), "teacher")
    bank.set_status("P01", "Needs review", "teacher")
    bank.set_status("P01", "Ready", "reviewer")
    changed = csvio.to_csv([with_id(good(phenomenon="Edited in a spreadsheet."), "P01", status="")], cfg)
    result = bank.import_csv(changed, "teacher")
    assert result["ok"] is True
    assert result["needs_review"] == ["P01"]
    assert bank.get("P01")["status"] == "Needs review"
    assert bank.tutor_entries()[0]["phenomenon"] == "A bulb lights only when the wire touches both ends of the battery."


def test_export_then_import_into_a_fresh_bank_matches(bank, tmp_path, cfg):
    bank.create(good(), "teacher")
    bank.create(good(grade="8", chapter="5 Exploring Forces"), "teacher")
    text = bank.export_csv()
    other = Bank(Store(str(tmp_path / "other.db")), cfg)
    result = other.import_csv(text, "teacher")
    assert result["ok"] is True
    assert [e["grade"] for e in other.entries()] == ["7", "8"]
    assert other.get("P01")["phenomenon"] == bank.get("P01")["phenomenon"]

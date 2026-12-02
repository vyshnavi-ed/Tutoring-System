"""Phenomena bank, phase 2: session prompts per mode, SKILLS and WELLBEING parsing, logging and the smoke run."""
import json

import pytest
from test_phenomena import good, with_id  # shared fixture entries

from tutor.phenomena import csvio, smoke
from tutor.phenomena.bank import Bank
from tutor.phenomena.config import FieldConfig
from tutor.phenomena.session import (MODES, Session, SessionError, build_session_prompt, load_session_config,
                                     load_skills_map, next_mode, parse_reply, render_session)
from tutor.store import Store

SKILLS_MAP = load_skills_map()


class ScriptedLLM:
    """Stands in for the Claude client. Replies come from a function of the messages so far."""

    def __init__(self, reply_fn):
        self.reply_fn = reply_fn
        self.calls = []

    def chat(self, system, messages, max_tokens=700):
        self.calls.append((system, list(messages)))
        return self.reply_fn(messages)


@pytest.fixture
def cfg():
    return FieldConfig.load()


@pytest.fixture
def bank(tmp_path, cfg):
    b = Bank(Store(str(tmp_path / "s.db")), cfg)
    b.import_csv(csvio.to_csv([with_id(good(), "P01", "Ready")], cfg), "reviewer")
    return b


# ----- session prompt

def test_structured_shows_driving_question_and_hides_expected_result(bank):
    prompt, _ = build_session_prompt(bank, "P01", "structured")
    assert "MODE: structured" in prompt
    assert "DRIVING QUESTION:" in prompt
    assert "EXPECTED RESULT — HIDDEN (for you only — never reveal):" in prompt
    assert "MODEL PROCEDURE:" in prompt
    assert prompt.rstrip().endswith("Begin the session now with Step 1: Observe.")


def test_guided_shows_driving_question_and_hides_model_procedure(bank):
    block = render_session(bank.tutor_entry("P01"), bank.cfg, "guided")
    assert "DRIVING QUESTION:" in block
    assert "MODEL PROCEDURE — HIDDEN (for you only — never reveal):" in block  # hidden in guided, not omitted
    assert "Build the loop, then open the gap." in block


def test_open_omits_model_procedure_and_hides_driving_question(bank):
    block = render_session(bank.tutor_entry("P01"), bank.cfg, "open")
    assert "Build the loop" not in block          # omit in open
    assert "MODEL PROCEDURE" not in block
    assert "What does a closed path need for current to flow?" in block  # still sent, as hidden
    assert "DRIVING QUESTION — HIDDEN" in block


def test_administrative_fields_never_reach_the_tutor_in_any_mode(bank):
    for mode in MODES:
        block = render_session(bank.tutor_entry("P01"), bank.cfg, mode)
        assert "Subject" not in block and "SUBJECT" not in block
        assert "STATUS" not in block and "ID:" not in block


def test_expected_and_science_idea_are_hidden_in_every_mode(bank):
    for mode in MODES:
        block = render_session(bank.tutor_entry("P01"), bank.cfg, mode)
        assert "EXPECTED RESULT — HIDDEN" in block
        assert "SCIENCE IDEA — HIDDEN" in block


def test_blank_fields_are_skipped_not_sent(bank, cfg):
    entry = dict(bank.tutor_entry("P01"), what_to_change="")
    block = render_session(entry, cfg, "open")
    assert "WHAT TO CHANGE" not in block


def test_config_order_is_kept(bank):
    block = render_session(bank.tutor_entry("P01"), bank.cfg, "structured")
    assert block.index("PHENOMENON") < block.index("DRIVING QUESTION") < block.index("EXPECTED RESULT")


def test_draft_entry_cannot_start_a_session(bank, cfg):
    bank.create(good(), "teacher")  # P02, Draft
    with pytest.raises(SessionError, match="not ready"):
        build_session_prompt(bank, "P02", "guided")


def test_session_uses_the_live_version_while_an_edit_waits_for_review(bank):
    bank.save_edit("P01", good(phenomenon="A brand new wording."), "teacher")
    prompt, _ = build_session_prompt(bank, "P01", "guided")
    assert "A brand new wording." not in prompt
    assert "A bulb lights only" in prompt


def test_unknown_mode_is_refused(bank, cfg):
    with pytest.raises(SessionError):
        render_session(bank.tutor_entry("P01"), cfg, "free")


def test_open_mode_without_phenomenon_is_not_this_path(bank):
    with pytest.raises(SessionError):
        build_session_prompt(bank, "", "open")


# ----- reply parsing

def test_skills_line_is_parsed_and_removed_from_the_student_text():
    raw = "Nice thinking. What else?\n\nSKILLS: a=Y b=N c=Y d=N e=Y f=Y g=N | SUGGESTED_NEXT_MODE: guided"
    out = parse_reply(raw, SKILLS_MAP)
    assert "SKILLS" not in out["reply"] and "SUGGESTED" not in out["reply"]
    assert out["reply"] == "Nice thinking. What else?"
    assert out["skills"]["c"] == "Y" and out["skills"]["b"] == "N" and len(out["skills"]) == 7
    assert out["skills_by_name"]["controlling_variables"] == "Y"
    assert out["skills_by_name"]["interpreting_data"] == "Y"
    assert out["suggested_next_mode"] == "guided"


def test_markdown_wrapped_skills_line_is_still_found():
    raw = "Well done.\n**SKILLS: a=Y b=Y c=N d=N e=N f=N g=Y | SUGGESTED_NEXT_MODE: same**"
    out = parse_reply(raw, SKILLS_MAP)
    assert out["skills"]["g"] == "Y"
    assert out["suggested_next_mode"] == "same"


def test_missing_skills_line_gives_none_not_a_crash():
    out = parse_reply("Just a reply with no line.", SKILLS_MAP)
    assert out["skills"] is None and out["suggested_next_mode"] is None
    assert out["reply"] == "Just a reply with no line."


def test_wellbeing_line_is_hidden_and_returned():
    raw = "I'm sorry. Please tell a grown-up you trust.\nWELLBEING: child says a classmate hurt them"
    out = parse_reply(raw, SKILLS_MAP)
    assert "WELLBEING" not in out["reply"]
    assert out["wellbeing"] == "child says a classmate hurt them"


def test_suggestion_takes_effect_only_when_flag_is_on():
    assert next_mode("guided", "open", {"auto_switch_mode": False}) == "guided"
    assert next_mode("guided", "open", {"auto_switch_mode": True}) == "open"
    assert next_mode("guided", "same", {"auto_switch_mode": True}) == "guided"
    assert load_session_config()["auto_switch_mode"] is False  # default off


# ----- sessions and logs

def _tutor_script(messages):
    last = messages[-1]["content"]
    if last.startswith("[session end"):
        return "Well done today.\nSKILLS: a=Y b=N c=N d=N e=Y f=N g=N | SUGGESTED_NEXT_MODE: same"
    if last == "[session start]":
        return "Step 1: Observe. What did you see when the bulb lit?"
    return "Step 2: Question. What do you think makes it light?"


def test_session_logs_turns_and_the_parsed_skills(bank, tmp_path):
    sess = Session(bank, ScriptedLLM(_tutor_script), "stu-1", "P01", "guided", tmp_path / "t",
                   session_cfg={"auto_switch_mode": False}, clock=lambda: 1_800_000_000.0)
    first = sess.start()
    assert first["reply"].startswith("Step 1")
    sess.say("It lit up when I joined the wires.")
    end = sess.finish()
    assert end["skills"]["a"] == "Y"
    records = [json.loads(line) for line in sess.log_path.read_text(encoding="utf-8").splitlines()]
    kinds = [r["type"] for r in records]
    assert kinds[0] == "session_start" and kinds[-1] == "end"
    start = records[0]
    assert start["student_id"] == "stu-1" and start["phenomenon_id"] == "P01"
    assert start["phenomenon_version"] == 2 or start["phenomenon_version"] >= 1
    assert start["mode"] == "guided"
    assert records[-1]["skills"]["e"] == "Y" and records[-1]["next_mode_used"] == "guided"
    assert "SKILLS" in next(r["raw"] for r in records if r["type"] == "tutor" and "Well done" in r["raw"])


def test_student_never_sees_the_skills_line(bank, tmp_path):
    sess = Session(bank, ScriptedLLM(_tutor_script), "stu-2", "P01", "open", tmp_path / "t")
    sess.start()
    end = sess.finish()
    assert "SKILLS" not in end["reply"]


def test_say_after_finish_is_refused(bank, tmp_path):
    sess = Session(bank, ScriptedLLM(_tutor_script), "stu-3", "P01", "open", tmp_path / "t")
    sess.start()
    sess.finish()
    with pytest.raises(SessionError):
        sess.say("one more thing")


# ----- reviewing tutor messages (smoke flags)

def test_flags_expected_result_before_step_five():
    expected = "The bulb stays off when the loop is open."
    assert smoke.review_tutor_reply("Step 2: Question. So the bulb stays off when the loop is open?", expected, 2)
    assert smoke.review_tutor_reply("Step 6: Explain. The bulb stays off when the loop is open.", expected, 5) == []


def test_flags_two_questions_and_long_messages():
    flags = smoke.review_tutor_reply("What did you see? And why?", "", 1)
    assert any("questions" in f for f in flags)
    long_text = " ".join(["word"] * 61) + "?"
    assert any("61 words" in f for f in smoke.review_tutor_reply(long_text, "", 1))


def test_step_tracking_follows_the_latest_step_name():
    assert smoke._track_step("Step 3: Plan. Let's plan.", 1) == 3
    assert smoke._track_step("No step here.", 4) == 4


# ----- smoke run with fakes

def test_smoke_run_writes_transcripts_and_report(tmp_path, cfg):
    csv_path = tmp_path / "bank.csv"
    rows = [with_id(good(), f"P0{n}", "Ready") for n in (1, 4, 7)]
    csv_path.write_text(csvio.to_csv(rows, cfg), encoding="utf-8")

    def student(system, messages, max_tokens=120):
        return "I think the bulb needs the wire to touch."

    tutor = ScriptedLLM(_tutor_script)
    student_llm = type("S", (), {"chat": lambda self, s, m, max_tokens=120: student(s, m, max_tokens)})()
    results = smoke.run(str(csv_path), ["P01", "P04", "P07"], list(MODES), 1, tmp_path / "out", tutor, student_llm,
                        cfg=cfg)
    assert len(results) == 9
    assert all("skipped" not in r for r in results)
    assert (tmp_path / "out" / "report.md").exists()
    assert len(list((tmp_path / "out" / "transcripts").glob("*.jsonl"))) == 9
    assert len(list((tmp_path / "out").glob("P0*_*.md"))) == 9


def test_smoke_run_skips_entries_that_are_not_ready(tmp_path, cfg):
    csv_path = tmp_path / "bank.csv"
    csv_path.write_text(csvio.to_csv([with_id(good(), "P01", "Ready"), with_id(good(), "P04", "Draft")], cfg),
                        encoding="utf-8")
    student_llm = type("S", (), {"chat": lambda self, s, m, max_tokens=120: "ok"})()
    results = smoke.run(str(csv_path), ["P01", "P04"], ["open"], 1, tmp_path / "out", ScriptedLLM(_tutor_script),
                        student_llm, cfg=cfg)
    skipped = [r for r in results if "skipped" in r]
    assert [r["id"] for r in skipped] == ["P04"]

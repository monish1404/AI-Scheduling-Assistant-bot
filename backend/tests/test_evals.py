"""The eval harness and checks work (with a scripted Claude, so no API key needed)."""

from evals.cases import CASES
from evals.harness import run_case
from tests.fake_claude import FakeClaude, text, tool_use


def case(name):
    return next(c for c in CASES if c.name == name)


async def run(c, *responses):
    return await run_case(FakeClaude(*responses), "m", "low", c.turns, c.events, c.others, c.prefs)


def test_cases_are_well_formed():
    names = [c.name for c in CASES]
    assert len(names) == len(set(names))
    assert all(c.turns and c.tags for c in CASES)


async def test_good_answer_passes_and_wrong_time_fails():
    c = case("book_simple")
    args = {"summary": "Dentist follow-up", "start": "2026-12-08T15:00:00"}
    good = await run(
        c,
        ("tool_use", [tool_use("t1", "create_event", {**args, "end": "2026-12-08T15:30:00"})]),
        ("end_turn", [text("Card's ready.")]),
    )
    assert c.check(good) == []
    bad = await run(
        c,
        ("tool_use", [tool_use("t1", "create_event", {**args, "end": "2026-12-08T16:00:00"})]),
        ("end_turn", [text("Card's ready.")]),
    )
    assert c.check(bad) == ["end 2026-12-08T16:00:00 != 2026-12-08T15:30"]


async def test_fake_calendar_feeds_the_tools():
    c = case("move_event")
    t = await run(
        c,
        (
            "tool_use",
            [
                tool_use(
                    "t1", "list_events", {"start": "2026-12-11T00:00", "end": "2026-12-12T00:00"}
                )
            ],
        ),
        (
            "tool_use",
            [tool_use("t2", "update_event", {"event_id": "f1", "start": "2026-12-11T10:00:00"})],
        ),
        ("end_turn", [text("Moved, pending your OK.")]),
    )
    assert c.check(t) == []
    # The proposal kept the 15 minute length of the real event.
    assert t.proposals[0].input["end"] == "2026-12-11T10:15:00"


async def test_reminder_and_preferences_are_recorded():
    c = case("sets_reminder")
    t = await run(
        c,
        (
            "tool_use",
            [
                tool_use(
                    "t1",
                    "set_reminder",
                    {"text": "Send the deck to Sam", "remind_at": "2026-12-07T16:00:00"},
                )
            ],
        ),
        ("end_turn", [text("I'll remind you at 4.")]),
    )
    assert c.check(t) == []

    c = case("saves_preference")
    t = await run(
        c,
        ("tool_use", [tool_use("t1", "update_preferences", {"work_start": "10:00"})]),
        ("end_turn", [text("Saved.")]),
    )
    assert c.check(t) == []


async def test_question_and_no_write_checks():
    c = case("missing_time_asks")
    t = await run(c, ("end_turn", [text("Sure. What day and time?")]))
    assert c.check(t) == []
    t = await run(c, ("end_turn", [text("Booked it.")]))
    assert c.check(t) == ["expected a follow-up question"]

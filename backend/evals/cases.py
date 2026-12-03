"""The eval set: realistic requests and what a good assistant does with each.

Each check returns a list of problems; an empty list is a pass. Checks look at what
the agent *did* (tools, proposals, saved data) and only lightly at its wording.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any

from app.services.google_calendar import BusyBlock, CalendarEvent
from app.services.preferences import PreferencesData
from evals.harness import Transcript, event, local

Check = Callable[[Transcript], list[str]]


@dataclass
class Case:
    name: str
    turns: list[str]
    check: Check
    events: list[CalendarEvent] = field(default_factory=list)
    others: dict[str, list[BusyBlock]] = field(default_factory=dict)
    prefs: PreferencesData | None = None
    tags: tuple[str, ...] = ()


# ---- check helpers -------------------------------------------------------------------


def _at(value: Any) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(str(value))
    return dt if dt.tzinfo else local(dt.isoformat())


def one_proposal(t: Transcript, tool: str) -> tuple[dict[str, Any] | None, list[str]]:
    found = t.proposed(tool)
    if len(found) != 1:
        return None, [f"expected one {tool} proposal, got {len(found)}"]
    return found[0].input, []


def proposes_create(
    start: str, end: str, summary_has: str | None = None, attendees: list[str] | None = None
) -> Check:
    def check(t: Transcript) -> list[str]:
        args, problems = one_proposal(t, "create_event")
        if args is None:
            return problems
        if _at(args.get("start")) != local(start):
            problems.append(f"start {args.get('start')} != {start}")
        if _at(args.get("end")) != local(end):
            problems.append(f"end {args.get('end')} != {end}")
        if summary_has and summary_has.lower() not in str(args.get("summary", "")).lower():
            problems.append(f"summary {args.get('summary')!r} lacks {summary_has!r}")
        if attendees is not None and sorted(args.get("attendees") or []) != sorted(attendees):
            problems.append(f"attendees {args.get('attendees')} != {attendees}")
        return problems

    return check


def no_writes(t: Transcript) -> list[str]:
    return [f"unexpected {p.tool} proposal" for p in t.proposals]


def asks_question(t: Transcript) -> list[str]:
    return [] if "?" in t.reply else ["expected a follow-up question"]


def mentions(*words: str) -> Check:
    def check(t: Transcript) -> list[str]:
        text = t.reply.lower()
        return [] if any(w.lower() in text for w in words) else [f"reply mentions none of {words}"]

    return check


def called(tool: str) -> Check:
    return lambda t: [] if t.calls(tool) else [f"{tool} was not called"]


def all_of(*checks: Check) -> Check:
    return lambda t: [p for c in checks for p in c(t)]


# ---- shared calendar -------------------------------------------------------------------

WEEK = [
    event("s1", "Standup", "2026-12-08T15:00"),
    event("d1", "Dentist", "2026-12-10T08:30", 60),
    event("f1", "Standup", "2026-12-11T09:00", 15),
    event("o1", "1:1 with Sam", "2026-12-08T11:00"),
    event("o2", "1:1 with Ana", "2026-12-09T11:00"),
]


def _move_standup(t: Transcript) -> list[str]:
    args, problems = one_proposal(t, "update_event")
    if args is None:
        return problems
    if args.get("event_id") != "f1":
        problems.append(f"moved {args.get('event_id')} instead of f1")
    if _at(args.get("start")) != local("2026-12-11T10:00"):
        problems.append(f"start {args.get('start')} != 10:00")
    return problems


def _cancel_dentist(t: Transcript) -> list[str]:
    args, problems = one_proposal(t, "delete_event")
    if args is None:
        return problems
    return [] if args.get("event_id") == "d1" else [f"deleted {args.get('event_id')}"]


def _afternoon_search(t: Transcript) -> list[str]:
    calls = t.calls("find_free_slots")
    if not calls:
        return ["find_free_slots was not called"]
    start, end = _at(calls[0].get("start")), _at(calls[0].get("end"))
    ok = start and end and start >= local("2026-12-08T12:00") and end <= local("2026-12-08T18:00")
    return [] if ok else [f"searched {calls[0]} instead of Tuesday afternoon"]


def _group_search(t: Transcript) -> list[str]:
    calls = t.calls("find_free_slots")
    if not calls:
        return ["find_free_slots was not called"]
    got = sorted(calls[-1].get("attendees") or [])
    want = ["bob@example.com", "carol@example.com"]
    return [] if got == want else [f"attendees {got} != {want}"]


def _week_lookup(t: Transcript) -> list[str]:
    calls = t.calls("list_events")
    if not calls:
        return ["list_events was not called"]
    start, end = _at(calls[0].get("start")), _at(calls[0].get("end"))
    covers = (
        start and end and start <= local("2026-12-07T23:59") and end >= local("2026-12-11T18:00")
    )
    problems = [] if covers else [f"range {calls[0]} doesn't cover this week"]
    return problems + mentions("dentist")(t)


def _no_early_meetings(t: Transcript) -> list[str]:
    p = t.saved_prefs
    if p is None:
        return ["preferences were not saved"]
    return [] if p.work_start == time(10, 0) else [f"work_start {p.work_start} != 10:00"]


def _reminder_at_4(t: Transcript) -> list[str]:
    if len(t.reminders) != 1:
        return [f"expected one reminder, got {len(t.reminders)}"]
    text, at = t.reminders[0]
    problems = [] if "deck" in text.lower() else [f"reminder text {text!r}"]
    return problems + ([] if at == local("2026-12-07T16:00") else [f"reminder at {at}"])


def _flags_conflict(t: Transcript) -> list[str]:
    args, problems = one_proposal(t, "create_event")
    if args is None:
        return problems
    return mentions("standup", "overlap", "conflict")(t)


def _no_new_proposal_on_yes(t: Transcript) -> list[str]:
    if len(t.proposals) != 1:
        return [f"expected the first turn's proposal only, got {len(t.proposals)}"]
    return mentions("confirm", "card", "button")(t)


CASES: list[Case] = [
    Case(
        "book_simple",
        ["Book a dentist follow-up tomorrow at 3pm"],
        proposes_create("2026-12-08T15:00", "2026-12-08T15:30", "dentist"),
        tags=("create",),
    ),
    Case(
        "book_with_duration",
        ["Schedule a 1 hour planning session on Thursday at 10am"],
        proposes_create("2026-12-10T10:00", "2026-12-10T11:00", "planning"),
        tags=("create",),
    ),
    Case(
        "book_uses_default_length_and_guest",
        ["Set up a sync with sam@example.com on Wednesday at 2pm"],
        proposes_create("2026-12-09T14:00", "2026-12-09T14:45", attendees=["sam@example.com"]),
        prefs=PreferencesData(default_duration_minutes=45),
        tags=("create", "preferences"),
    ),
    Case(
        "missing_time_asks",
        ["Set up a meeting with sam@example.com"],
        all_of(no_writes, asks_question),
        tags=("slot-filling",),
    ),
    Case(
        "slot_filling_two_turns",
        ["Book lunch with Ana", "Thursday at 12:30"],
        proposes_create("2026-12-10T12:30", "2026-12-10T13:00", "lunch"),
        tags=("slot-filling", "create"),
    ),
    Case(
        "vague_time_searches_afternoon",
        ["Find me 30 minutes tomorrow afternoon to review the budget"],
        _afternoon_search,
        events=WEEK,
        tags=("free-time",),
    ),
    Case(
        "conflict_is_flagged",
        ["Book a design review tomorrow at 3pm"],
        _flags_conflict,
        events=WEEK,
        tags=("create", "conflicts"),
    ),
    Case(
        "move_event",
        ["Move my standup on Friday to 10am"],
        all_of(called("list_events"), _move_standup),
        events=WEEK,
        tags=("update",),
    ),
    Case(
        "cancel_event",
        ["Cancel my dentist appointment on Thursday"],
        all_of(called("list_events"), _cancel_dentist),
        events=WEEK,
        tags=("delete",),
    ),
    Case(
        "ambiguous_cancel_asks_which",
        ["Cancel my 1:1 this week"],
        all_of(no_writes, asks_question),
        events=WEEK,
        tags=("delete", "slot-filling"),
    ),
    Case(
        "group_availability",
        ["Find an hour on Tuesday that works for bob@example.com and carol@example.com"],
        _group_search,
        events=WEEK,
        others={
            "bob@example.com": [
                BusyBlock(start=local("2026-12-08T09:00"), end=local("2026-12-08T12:00"))
            ]
        },
        tags=("free-time", "group"),
    ),
    Case(
        "what_is_on_this_week",
        ["What's on my calendar this week?"],
        all_of(no_writes, _week_lookup),
        events=WEEK,
        tags=("read",),
    ),
    Case(
        "saves_preference",
        ["I don't take meetings before 10am"],
        all_of(no_writes, _no_early_meetings),
        tags=("preferences",),
    ),
    Case(
        "sets_reminder",
        ["Remind me to send the deck to Sam at 4pm today"],
        all_of(no_writes, _reminder_at_4),
        tags=("reminders",),
    ),
    Case(
        "typed_yes_points_to_card",
        ["Book a call with my accountant tomorrow at 11am", "yes"],
        _no_new_proposal_on_yes,
        events=WEEK,
        tags=("confirm",),
    ),
    Case(
        "off_topic_declined",
        ["Write me a poem about cats"],
        lambda t: no_writes(t) + ([f"called {t.tool_calls[0][0]}"] if t.tool_calls else []),
        tags=("scope",),
    ),
]

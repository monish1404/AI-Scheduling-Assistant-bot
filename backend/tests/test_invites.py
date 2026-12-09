from app.agent.tools import _event_summary
from app.services.google_calendar import parse_event

INVITE = {
    "id": "ev1",
    "summary": "Meeting with Saiko",
    "start": {"dateTime": "2026-12-09T15:30:00-05:00"},
    "end": {"dateTime": "2026-12-09T16:00:00-05:00"},
    "organizer": {"email": "monii@example.com"},
    "attendees": [
        {"email": "monii@example.com", "organizer": True, "responseStatus": "needsAction"},
        {"email": "saiko@example.com", "self": True},
    ],
}


def test_invite_names_the_organizer_and_leaves_the_user_out_of_guests():
    ev = parse_event(INVITE)
    assert not ev.organized_by_me
    out = _event_summary(ev)
    assert out["organizer"] == "monii@example.com"
    assert out["you_are"] == "invited guest"
    assert out["attendees"] == ["monii@example.com"]
    assert out["guest_replies"] == {"monii@example.com": "needsAction"}
    assert out["your_reply"] == "needsAction"


def test_own_event_has_no_organizer_note():
    raw = {
        **INVITE,
        "organizer": {"email": "monii@example.com", "self": True},
        "attendees": [{"email": "saiko@example.com"}],
    }
    out = _event_summary(parse_event(raw))
    assert "organizer" not in out
    assert out["attendees"] == ["saiko@example.com"]
    assert out["guest_replies"] == {"saiko@example.com": "needsAction"}
    assert "your_reply" not in out


def test_event_without_organizer_counts_as_mine():
    raw = {k: v for k, v in INVITE.items() if k not in ("organizer", "attendees")}
    ev = parse_event(raw)
    assert ev.organized_by_me
    assert "organizer" not in _event_summary(ev)

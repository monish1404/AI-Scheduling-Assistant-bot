import respx

from app.deps import get_anthropic
from app.main import app
from tests.fake_claude import FakeClaude, text
from tests.google_fakes import mock_google, sign_in


def use_fake(fake):
    app.dependency_overrides[get_anthropic] = lambda: fake


async def test_chat_requires_sign_in(client):
    assert (await client.post("/api/chat", json={"message": "hi"})).status_code == 401


@respx.mock
async def test_conversation_is_persisted_and_continued(client):
    mock_google(respx.mock)
    await sign_in(client)
    fake = FakeClaude(("end_turn", [text("Who is it with?")]), ("end_turn", [text("Got it.")]))
    use_fake(fake)
    try:
        r1 = (await client.post("/api/chat", json={"message": "Book a meeting tomorrow"})).json()
        assert r1["reply"] == "Who is it with?" and r1["calendar_changed"] is False
        cid = r1["conversation_id"]

        r2 = await client.post("/api/chat", json={"message": "Priya", "conversation_id": cid})
        assert r2.json()["reply"] == "Got it."
        # The second request replayed the first exchange before the new message.
        sent = fake.calls[1]["messages"]
        assert [m["role"] for m in sent] == ["user", "assistant", "user"]
        assert sent[1]["content"] == [text("Who is it with?")]

        convs = (await client.get("/api/conversations")).json()
        assert convs[0]["id"] == cid and convs[0]["title"] == "Book a meeting tomorrow"
        msgs = (await client.get(f"/api/conversations/{cid}/messages")).json()
        assert msgs == [
            {"role": "user", "text": "Book a meeting tomorrow"},
            {"role": "assistant", "text": "Who is it with?"},
            {"role": "user", "text": "Priya"},
            {"role": "assistant", "text": "Got it."},
        ]
    finally:
        app.dependency_overrides.pop(get_anthropic, None)


@respx.mock
async def test_cannot_read_someone_elses_conversation(client):
    mock_google(respx.mock)
    await sign_in(client)
    resp = await client.get("/api/conversations/999/messages")
    assert resp.status_code == 404


CREATE = {
    "summary": "Sync with Priya",
    "start": "2026-12-08T15:00:00",
    "end": "2026-12-08T15:30:00",
}


def proposing_fake():
    from tests.fake_claude import tool_use

    return FakeClaude(
        ("tool_use", [tool_use("t1", "create_event", CREATE)]),
        ("end_turn", [text("Confirm on the card to book it.")]),
    )


async def _propose(client, fake):
    import httpx

    from app.services.google_calendar import API

    respx.get(f"{API}/calendars/primary/events").mock(
        return_value=httpx.Response(200, json={"items": []})
    )
    use_fake(fake)
    return (await client.post("/api/chat", json={"message": "book sync tomorrow 3pm"})).json()


@respx.mock
async def test_confirm_flow_books_event_and_notes_it(client):
    import httpx

    from app.services.google_calendar import API

    mock_google(respx.mock)
    await sign_in(client)
    try:
        out = await _propose(client, proposing_fake())
        assert out["calendar_changed"] is False
        [action] = out["actions"]
        assert action["status"] == "pending" and action["preview"]["summary"] == "Sync with Priya"

        created = respx.post(f"{API}/calendars/primary/events").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "e9",
                    "summary": "Sync with Priya",
                    "start": {"dateTime": "2026-12-08T15:00:00-05:00"},
                    "end": {"dateTime": "2026-12-08T15:30:00-05:00"},
                },
            )
        )
        res = (await client.post(f"/api/actions/{action['id']}/confirm")).json()
        assert res["action"]["status"] == "confirmed" and res["calendar_changed"] is True
        assert created.called

        again = await client.post(f"/api/actions/{action['id']}/confirm")
        assert again.status_code == 409

        items = (await client.get(f"/api/conversations/{out['conversation_id']}/messages")).json()
        assert [i["role"] for i in items] == ["user", "action", "assistant"]
        assert items[1]["action"]["status"] == "confirmed"

        # Claude sees the outcome on the next turn, appended after its last reply.
        fake = FakeClaude(("end_turn", [text("Anything else?")]))
        use_fake(fake)
        await client.post(
            "/api/chat", json={"message": "thanks", "conversation_id": out["conversation_id"]}
        )
        note = fake.calls[0]["messages"][-2]["content"][0]["text"]
        assert note.startswith(f"[Action {action['id']} confirmed by the user")
    finally:
        app.dependency_overrides.pop(get_anthropic, None)


@respx.mock
async def test_cancel_changes_nothing(client):
    from app.services.google_calendar import API

    mock_google(respx.mock)
    await sign_in(client)
    try:
        out = await _propose(client, proposing_fake())
        create = respx.post(f"{API}/calendars/primary/events")
        res = (await client.post(f"/api/actions/{out['actions'][0]['id']}/cancel")).json()
        assert res["action"]["status"] == "cancelled" and res["calendar_changed"] is False
        assert not create.called
    finally:
        app.dependency_overrides.pop(get_anthropic, None)


@respx.mock
async def test_new_proposal_supersedes_unanswered_one(client):
    from tests.fake_claude import tool_use

    mock_google(respx.mock)
    await sign_in(client)
    try:
        first = await _propose(client, proposing_fake())
        cid, old_id = first["conversation_id"], first["actions"][0]["id"]
        use_fake(
            FakeClaude(
                (
                    "tool_use",
                    [
                        tool_use(
                            "t2",
                            "create_event",
                            {
                                **CREATE,
                                "start": "2026-12-08T16:00:00",
                                "end": "2026-12-08T16:30:00",
                            },
                        )
                    ],
                ),
                ("end_turn", [text("Updated the draft to 4 PM.")]),
            )
        )
        await client.post("/api/chat", json={"message": "make it 4pm", "conversation_id": cid})
        assert (await client.post(f"/api/actions/{old_id}/confirm")).status_code == 409
    finally:
        app.dependency_overrides.pop(get_anthropic, None)


@respx.mock
async def test_cannot_confirm_someone_elses_action(client):
    mock_google(respx.mock)
    await sign_in(client)
    assert (await client.post("/api/actions/12345/confirm")).status_code == 404

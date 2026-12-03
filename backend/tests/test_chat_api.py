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

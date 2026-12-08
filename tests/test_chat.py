import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage

from app.main import app
from app.schemas.chat import ChatMessage
from app.services import ai_chat_service as chat
import app.api.endpoints.chat as chat_endpoint


@pytest.mark.parametrize("content,expected", [
    ("plain", "plain"),
    ([{"type": "text", "text": "Hi ", "extras": {"signature": "abc"}}, {"type": "text", "text": "there"}], "Hi there"),
    ([{"type": "thinking", "thinking": "hidden"}, {"type": "text", "text": "shown"}], "shown"),
    ({"type": "text", "text": "dict"}, "dict"),
    (["a", "b"], "ab"),
    (None, ""),
    ([], ""),
])
def test_extract_text(content, expected):
    assert chat._extract_text(content) == expected


def test_history_drops_leading_ai_messages_and_is_capped():
    history = [ChatMessage(sender="ai", text="greeting")]
    history += [ChatMessage(sender="user" if i % 2 == 0 else "ai", text=f"m{i}") for i in range(30)]
    messages = chat._history_to_messages(history)
    assert len(messages) <= chat.MAX_HISTORY_MESSAGES
    assert isinstance(messages[0], HumanMessage)
    assert all(isinstance(m, (HumanMessage, AIMessage)) for m in messages)


@pytest.fixture
def client(monkeypatch):
    captured = {}

    async def fake_handle(message, session_id, history=None):
        captured.update(message=message, session_id=session_id, history=history)
        return "reply"

    monkeypatch.setattr(chat_endpoint, "handle_chat_message", fake_handle)
    return TestClient(app), captured


def test_send_message_with_json_body(client):
    c, captured = client
    body = {"user_message": "hi", "session_id": "s1", "history": [{"sender": "user", "text": "a"}]}
    response = c.post("/chat/send_message", json=body)
    assert response.json() == {"response": "reply"}
    assert captured["session_id"] == "s1" and len(captured["history"]) == 1


def test_send_message_query_params_still_work(client):
    c, captured = client
    assert c.post("/chat/send_message", params={"user_message": "old"}).status_code == 200
    assert captured["message"] == "old" and captured["session_id"] == "default_session"


@pytest.mark.parametrize("body", [
    None,
    {"user_message": ""},
    {"user_message": "hi", "history": [{"sender": "bot", "text": "x"}]},
    {"user_message": "x" * 4001},
])
def test_send_message_validation(client, body):
    c, _ = client
    response = c.post("/chat/send_message", json=body) if body is not None else c.post("/chat/send_message")
    assert response.status_code == 422

from types import SimpleNamespace

import pytest
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from backend.app.services.chat_titles import DEFAULT_CHAT_TITLE, MAX_TITLE_LENGTH, name_chat_from_first_question, summarize_question


@pytest.mark.parametrize(("question", "title"), [
    ("Hello! Could you explain the end-to-end process of SAP BRIM?", "SAP BRIM Process Overview"),
    ("What's the difference between SAP CI and FI-CA?", "SAP CI vs FI-CA"),
    ("How do I configure recurring billing?", "Configure recurring billing"),
    ("Hi!\nHow does SAP Convergent Invoicing work?", "SAP Convergent Invoicing Overview"),
    ("How does Convergent Invoicing post to FI-CA?", "How does Convergent Invoicing post to..."),
    ("Please explain how does SAP CI post to FI-CA?", "How does SAP CI post to..."),
    ("What is SAP Convergent Charging?", "SAP Convergent Charging"),
    ("Create an RFP for subscription billing", "RFP Draft for subscription billing"),
    ("What’s FI-CA?", "FI-CA"),
    ("SAP BRIMの概要を教えてください", "SAP BRIM Question"),
    ("Hi", "Greeting"),
    ("hello there!", "Greeting"),
    ("Good morning.", "Greeting"),
    ("diff btw sap ci and fi-ca", "SAP CI vs FI-CA"),
    ("what is u r name", "Assistant Introduction"),
    ("i want a rfp", "RFP Draft"),
    ("list me all tcodes", "SAP Transaction Codes"),
    ("In SAP BRIM, how do I configure recurring billing?", "Configure recurring billing"),
    ("Is tomorrow going to be a good day?", "General Question"),
])
def test_summarizes_question(question, title):
    assert summarize_question(question) == title


def test_long_titles_and_attachment_placeholders():
    title = summarize_question("Please explain " + "recurring subscription billing " * 8)
    assert len(title) <= MAX_TITLE_LENGTH
    assert title.endswith("…")
    assert summarize_question("[Attached: account-details.pdf]", has_attachments=True) == "Document Discussion"


def test_title_write_checks_current_database_title_and_prior_messages():
    engine = create_engine("sqlite://")
    with Session(engine) as db:
        db.execute(text("CREATE TABLE chats (id VARCHAR PRIMARY KEY, title VARCHAR, updated_at DATETIME)"))
        db.execute(text("CREATE TABLE messages (id VARCHAR PRIMARY KEY, chat_id VARCHAR, role VARCHAR)"))
        db.execute(text("INSERT INTO chats (id, title) VALUES ('new', :title), ('used', :title), ('renamed', 'Manual title')"),
                   {"title": DEFAULT_CHAT_TITLE})
        db.execute(text("INSERT INTO messages VALUES ('first', 'used', 'user')"))
        for chat_id in ["new", "used", "renamed"]:
            stale_chat = SimpleNamespace(id=chat_id, title=DEFAULT_CHAT_TITLE)
            name_chat_from_first_question(db, stale_chat, "What is SAP BRIM?")
        assert dict(db.execute(text("SELECT id, title FROM chats")).all()) == {
            "new": "SAP BRIM", "used": DEFAULT_CHAT_TITLE, "renamed": "Manual title",
        }


def test_greeting_title_is_persisted_and_returned_in_chat_list(fx, monkeypatch):
    from backend.app.api import messages
    from backend.app.main import app
    from backend.tests.org_helpers import headers_for

    user = fx.user()
    headers = headers_for(user.id)

    def stream(*args, **kwargs):
        return StreamingResponse(iter(['data: {"type":"done"}\n\n']), media_type="text/event-stream")

    monkeypatch.setattr(messages, "handle_sprint_streaming_response", stream)
    with TestClient(app, raise_server_exceptions=True) as client:
        created = client.post("/api/chats", json={}, headers=headers)
        assert created.status_code == 201
        chat_id = created.json()["id"]
        saved = client.post(
            f"/api/chats/{chat_id}/messages/stream",
            json={"content": "Hi", "mode": "sprint"},
            headers=headers,
        )
        assert saved.status_code == 200
        listed = client.get("/api/chats", headers=headers)
        assert listed.status_code == 200
        assert [(chat["id"], chat["title"]) for chat in listed.json()] == [(chat_id, "Greeting")]

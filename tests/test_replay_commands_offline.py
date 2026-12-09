import asyncio
import json
from types import SimpleNamespace

import pytest

from bot import replay_cmd
from bot.services import access_control


class FakeMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append((text, kwargs))


_UNSET = object()


class FakeStore:
    def __init__(self, setup=_UNSET, events=None):
        self.setup = {
            "setup_id": "setup-1",
            "symbol": "EURUSD",
            "direction": "BULLISH",
            "state": "M15_CISD",
        } if setup is _UNSET else setup

        self.events = events if events is not None else [{
            "event_type": "OB_MITIGATED",
            "event_time": "2026-01-01T10:00:00",
            "payload": json.dumps({"price": 1.105}),
        }]

        self.get_calls = []
        self.event_calls = []

    def get(self, setup_id):
        self.get_calls.append(setup_id)
        return self.setup

    def replay_events(self, setup_id):
        self.event_calls.append(setup_id)
        return self.events


def make_update(user_id=123, chat_id=123, chat_type="private"):
    message = FakeMessage()

    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(
            id=chat_id,
            type=chat_type,
        ),
        effective_message=message,
        callback_query=None,
    )

    return update, message


def make_context(args=None):
    return SimpleNamespace(args=args or [])


@pytest.fixture
def subscriber_access(monkeypatch):
    monkeypatch.setattr(
        access_control,
        "role_for_user",
        lambda user_id: "subscriber" if user_id == 123 else "none",
    )


def test_replay_shows_recorded_events_in_chronological_order(
    monkeypatch,
    subscriber_access,
):
    store = FakeStore(events=[
        {
            "event_type": "M15_CISD",
            "event_time": "2026-01-01T12:00:00",
            "payload": None,
        },
        {
            "event_type": "OB_MITIGATED",
            "event_time": "2026-01-01T10:00:00",
            "payload": json.dumps({"price": 1.105}),
        },
    ])

    monkeypatch.setattr(replay_cmd, "get_store", lambda: store)

    update, message = make_update()

    asyncio.run(
        replay_cmd.replay_cmd(
            update,
            make_context(["setup-1"]),
        )
    )

    assert store.get_calls == ["setup-1"]
    assert store.event_calls == ["setup-1"]

    text = message.replies[0][0]

    assert text.index("<b>1. OB_MITIGATED</b>") < text.index("<b>2. M15_CISD</b>")
    assert "Chronological database events only" in text
    assert "1.105" in text
    assert message.replies[0][1]["parse_mode"] == "HTML"


def test_replay_requires_setup_id(monkeypatch, subscriber_access):
    def forbidden_store():
        raise AssertionError("Storage must not be accessed")

    monkeypatch.setattr(replay_cmd, "get_store", forbidden_store)

    update, message = make_update()

    asyncio.run(
        replay_cmd.replay_cmd(update, make_context())
    )

    assert "Usage:" in message.replies[0][0]


def test_replay_handles_unavailable_storage(monkeypatch, subscriber_access):
    monkeypatch.setattr(replay_cmd, "get_store", lambda: None)

    update, message = make_update()

    asyncio.run(
        replay_cmd.replay_cmd(
            update,
            make_context(["setup-1"]),
        )
    )

    assert "storage is unavailable" in message.replies[0][0].lower()


def test_replay_handles_unknown_setup(monkeypatch, subscriber_access):
    store = FakeStore(setup=None)

    monkeypatch.setattr(replay_cmd, "get_store", lambda: store)

    update, message = make_update()

    asyncio.run(
        replay_cmd.replay_cmd(
            update,
            make_context(["missing"]),
        )
    )

    assert "no recorded setup" in message.replies[0][0].lower()
    assert store.event_calls == []


def test_replay_handles_setup_without_events(monkeypatch, subscriber_access):
    store = FakeStore(events=[])

    monkeypatch.setattr(replay_cmd, "get_store", lambda: store)

    update, message = make_update()

    asyncio.run(
        replay_cmd.replay_cmd(
            update,
            make_context(["setup-1"]),
        )
    )

    assert "no recorded lifecycle events" in message.replies[0][0].lower()


def test_replay_escapes_untrusted_html(monkeypatch, subscriber_access):
    store = FakeStore(
        setup={
            "symbol": "<script>",
            "direction": "BULLISH",
            "state": "OPEN",
        },
        events=[{
            "event_type": "<img>",
            "event_time": "2026-01-01",
            "payload": '{"note":"<script>"}',
        }],
    )

    monkeypatch.setattr(replay_cmd, "get_store", lambda: store)

    update, message = make_update()

    asyncio.run(
        replay_cmd.replay_cmd(
            update,
            make_context(["<unsafe>"]),
        )
    )

    text = message.replies[0][0]

    assert "<script>" not in text
    assert "&lt;script&gt;" in text
    assert "&lt;img&gt;" in text


def test_replay_rejects_unauthorised_user(monkeypatch):
    monkeypatch.setattr(
        access_control,
        "role_for_user",
        lambda user_id: "none",
    )

    def forbidden_store():
        raise AssertionError("Storage accessed without authorisation")

    monkeypatch.setattr(replay_cmd, "get_store", forbidden_store)

    update, message = make_update(user_id=999)

    asyncio.run(
        replay_cmd.replay_cmd(
            update,
            make_context(["setup-1"]),
        )
    )

    assert "access is not active" in message.replies[0][0].lower()


def test_replay_rejects_group_chats(monkeypatch, subscriber_access):
    def forbidden_store():
        raise AssertionError("Storage accessed in group chat")

    monkeypatch.setattr(replay_cmd, "get_store", forbidden_store)

    update, message = make_update(chat_type="group")

    asyncio.run(
        replay_cmd.replay_cmd(
            update,
            make_context(["setup-1"]),
        )
    )

    assert "private chat" in message.replies[0][0].lower()
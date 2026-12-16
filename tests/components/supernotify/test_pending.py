"""The pending notification lifecycle through the actual Home Assistant actions."""

import asyncio
import datetime as dt
from contextvars import ContextVar
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import Context, Event, HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError

from custom_components.supernotify.sentences import async_respond

from .test_live import _later
from .test_sentences import JEY_USER_ID, _setup


async def call(hass: HomeAssistant, action: str, **data: Any) -> dict[str, Any]:
    result = await hass.services.async_call("supernotify", action, data, blocking=True, return_response=True)
    assert result is not None
    return dict(result)


async def test_pending_lifecycle(hass: HomeAssistant) -> None:
    engine, _ = await _setup(hass)
    events = []

    @callback
    def record(event: Event) -> None:
        events.append(event)

    for name in ("created", "updated", "read", "acknowledged", "dismissed", "expired"):
        hass.bus.async_listen(f"supernotify_notification_{name}", record)
    await call(hass, "notify", message="Ordinary")
    data = {"notification_id": "laundry", "persistent": True, "title": "Laundry"}
    await call(hass, "notify", message="Preview", dry_run="simulate", **data)
    assert (await call(hass, "get_pending_notifications"))["notifications"] == []
    await call(hass, "notify", message="Done", **data)
    await call(hass, "notify", message="Still waiting", **data)
    result = await call(hass, "get_pending_notifications")
    assert result["count"] == 1
    assert result["notifications"][0]["message"] == "Still waiting"
    assert "Still waiting" in await async_respond(engine, "pending_read", {}, Context())
    assert (await call(hass, "get_pending_notifications"))["notifications"][0]["read"]
    await async_respond(engine, "pending_clear_one", {"name": "laundry"}, Context())
    assert (await call(hass, "get_pending_notifications"))["count"] == 0
    await hass.async_block_till_done()
    assert [e.event_type.split("_")[-1] for e in events] == ["created", "updated", "read", "dismissed"]


async def test_private_and_clear_on_read(hass: HomeAssistant) -> None:
    engine, _ = await _setup(hass)
    await call(
        hass,
        "notify",
        message="Private",
        notification_id="mail",
        persistent=True,
        pending_for="person.jey_burrows",
        clear_on_read=True,
    )
    assert "Private" not in await async_respond(engine, "pending_read", {}, Context())
    await async_respond(engine, "pending_clear_all", {}, Context())
    user = Context(user_id=JEY_USER_ID)
    assert "Private" in await async_respond(engine, "pending_read", {}, user)
    assert "Private" not in await async_respond(engine, "pending_read", {}, user)


async def test_reload_and_expiry(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await _setup(hass)
    await call(hass, "notify", persistent=True, notification_id="wash", message="Dry", expires_in="00:02:00")
    await call(hass, "mark_notification_read", notification_id="wash")
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries("supernotify")[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    events = []
    hass.bus.async_listen("supernotify_notification_expired", events.append)
    assert (await call(hass, "get_pending_notifications"))["notifications"][0]["read"]
    await _later(hass, freezer, dt.timedelta(minutes=3))
    assert (await call(hass, "get_pending_notifications"))["count"] == 0
    assert [e.data["notification_id"] for e in events] == ["wash"]


async def test_voice_priority_and_ambiguity(hass: HomeAssistant) -> None:
    engine, _ = await _setup(hass)
    for key, priority in (("washer", "medium"), ("leak", "critical")):
        await call(
            hass, "notify", persistent=True, notification_id=key, title="Laundry", message=key, priority=priority
        )
    assert "2" in await async_respond(engine, "pending_count", {}, Context())
    assert "2" in await async_respond(engine, "pending_count", {}, Context(), "it")
    assert "Nothing" in await async_respond(engine, "pending_clear_one", {"name": "Laundry"}, Context())
    assert await async_respond(engine, "pending_critical", {}, Context()) == "leak"
    assert (await call(hass, "dismiss_all_notifications"))["count"] == 1
    assert (await call(hass, "get_pending_notifications", priority="critical"))["count"] == 1
    await async_respond(engine, "pending_ack", {"name": "leak"}, Context())
    assert (await call(hass, "get_pending_notifications"))["count"] == 0


@pytest.mark.parametrize("operation", ["acknowledged", "dismissed"])
async def test_mobile_revision(hass: HomeAssistant, operation: str) -> None:
    await _setup(hass)

    def press(revision: str) -> None:
        hass.bus.async_fire("mobile_app_notification_action", {"action": f"SUPERNOTIFY_PENDING_{operation}_{revision}"})

    data = {"persistent": True, "mobile_ack": True, "notification_id": "wash"}
    first = await call(hass, "notify", message="Done", **data)
    second = await call(hass, "notify", message="Still waiting", **data)
    press(first["id"])
    await hass.async_block_till_done()
    assert (await call(hass, "get_pending_notifications"))["count"] == 1
    press(second["id"])
    await hass.async_block_till_done()
    assert (await call(hass, "get_pending_notifications"))["count"] == 0


async def test_personal_visibility(hass: HomeAssistant) -> None:
    engine, _ = await _setup(hass)
    for opts in (
        {},
        {"notification_id": "test", "pending_for": "person.unknown"},
        {"notification_id": "test", "target": "person.bob"},
        {"notification_id": "test", "expires_in": "00:00:00"},
    ):
        with pytest.raises(ServiceValidationError):
            await call(hass, "notify", persistent=True, message="test", **opts)
    events = []
    hass.bus.async_listen("supernotify_notification_created", events.append)
    await call(
        hass,
        "notify",
        persistent=True,
        notification_id="test",
        pending_for="person.jey_burrows",
        message="Secret",
        title="Secret",
    )
    await hass.async_block_till_done()
    assert "Secret" not in str(events[0].data)
    with pytest.raises(ServiceValidationError):
        await call(hass, "notify", persistent=True, notification_id="test", message="Public")
    for command in ("last", "pending_read", "pending_clear_all"):
        assert "Secret" not in await async_respond(engine, command, {}, Context(user_id=JEY_USER_ID), shared=True)
    assert (await call(hass, "dismiss_notification", notification_id="test"))["count"] == 0
    assert "Secret" in await async_respond(engine, "pending_read", {}, Context(user_id=JEY_USER_ID))


async def test_acknowledge_and_dismiss(hass: HomeAssistant) -> None:
    await _setup(hass)
    for op in ("acknowledge_notification", "dismiss_notification"):
        await call(
            hass, "notify", message="Your mail arrived", force_resend=True, persistent=True, notification_id="mail"
        )
        assert (await call(hass, op, notification_id="mail"))["count"] == 1
        assert (await call(hass, op, notification_id="mail"))["count"] == 0


def test_sentence_matches() -> None:
    from custom_components.supernotify.sentences import SENTENCES

    hassil = pytest.importorskip("hassil")
    for language, phrases in {
        "en": {
            "clear the laundry notification": "pending_clear_one",
            "read my notifications": "pending_read",
            "read my critical notifications": "pending_critical",
            "clear my notifications": "pending_clear_all",
            "do I have any notifications": "pending_count",
            "repeat the last notification": "last",
        },
        "it": {"leggi le mie notifiche": "pending_read", "cancella la notifica bucato": "pending_clear_one"},
    }.items():
        intents = hassil.Intents.from_dict({
            "language": language,
            "intents": {
                k: {"data": [{"sentences": v}]}
                for k, v in SENTENCES[language].items()
                if k.startswith("pending") or k == "last"
            },
            "lists": {"name": {"wildcard": True}},
        })
        for phrase, command in phrases.items():
            result = hassil.recognize(phrase, intents)
            assert result and result.intent.name == command
            if command == "pending_clear_one":
                assert result.entities["name"].value in ("laundry", "bucato")


async def test_shared_voice_requests(hass: HomeAssistant) -> None:
    initialize = AsyncMock(return_value=lambda: None)
    with (
        patch("custom_components.supernotify.sentences.async_validate_trigger_config", AsyncMock()),
        patch("custom_components.supernotify.sentences.async_initialize_triggers", initialize),
    ):
        engine, _ = await _setup(hass, sentence_commands=True)
    action = initialize.call_args.args[2]
    inbox = engine.inbox
    jey = inbox.people.people["person.jey_burrows"]
    bob = inbox.people.people["person.bob"]
    jey.voice_match_speaker = "office"
    bob.voice_match_speaker = "studio"
    for key, person in [("laundry", "household"), ("post", jey.entity_id), ("parcel", bob.entity_id)]:
        await call(hass, "notify", message=key, notification_id=key, persistent=True, pending_for=person)

    current: ContextVar[str | None] = ContextVar("test_speaker")
    sentences: list[str] = []

    async def lookup(call: ServiceCall) -> dict[str, str | None]:
        sentences.append(call.data["sentence"])
        await asyncio.sleep(0)
        if current.get() == "failure":
            raise ServiceValidationError("unavailable")
        return {"speaker": current.get()}

    async def ask(profile: str | None, command: str = "pending_read", name: str = "") -> str:
        current.set(profile)
        result = await action({
            "trigger": {
                "id": f"en.{command}",
                "sentence": "Read my notifications!",
                "slots": {"name": name},
                "satellite_id": "assist_satellite.kitchen",
                "user_input": {"context": {"user_id": JEY_USER_ID}},
            }
        })
        return str(result.conversation_response)

    assert await ask("office") == "laundry"
    hass.services.async_register("voice_match_speaker", "lookup", lookup, supports_response=SupportsResponse.ONLY)
    first, second = await asyncio.gather(ask("office"), ask("studio"))
    assert sentences == ["Read my notifications!"] * 2
    assert "post" in first and "laundry" in first and "parcel" not in first
    assert "parcel" in second and "laundry" in second and "post" not in second
    assert "2" in await ask("studio", "pending_count")
    assert "parcel" in await ask("studio", "last")
    assert "parcel" not in await ask("office", "last")
    for profile in (None, "failure", "Bob", "STUDIO"):
        assert await ask(profile) == "laundry"
    jey.voice_match_speaker = "studio"
    assert await ask("studio") == "laundry"
    jey.voice_match_speaker = "office"
    bob.enabled = False
    assert await ask("studio") == "laundry"
    bob.enabled = True
    await ask("office", "pending_ack", "parcel")
    await ask("office", "pending_clear_all")
    assert set(inbox.items) == {"parcel"}
    await ask("studio", "pending_clear_one", "parcel")
    assert not inbox.items

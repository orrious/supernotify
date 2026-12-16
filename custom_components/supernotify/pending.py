"""Pending messages are independent of delivery history and mobile receipt tracking."""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from .common import spoken_name
from .const import PRIORITY_CRITICAL, PRIORITY_VALUES

if TYPE_CHECKING:
    from homeassistant.core import CALLBACK_TYPE, Context

    from .hass_api import HomeAssistantAPI
    from .people import PeopleRegistry

_LOGGER = logging.getLogger(__name__)
STORAGE_KEY = "supernotify.pending"
MOBILE_PREFIX = "SUPERNOTIFY_PENDING_"


@dataclass
class Pending:
    notification_id: str
    revision: str
    message: str
    title: str
    priority: str
    person: str | None
    created: str
    expires: str | None
    clear_on_read: bool
    mobile_ack: bool = False
    read: bool = False

    def matches(self, name: str) -> bool:
        wanted = spoken_name(name)
        return bool(wanted) and wanted in (spoken_name(self.title), spoken_name(self.notification_id))


class Inbox:
    """One current revision per stable id. All mutations run on the HA event loop."""

    def __init__(self, api: HomeAssistantAPI, people: PeopleRegistry) -> None:
        self.api = api
        self.people = people
        self.items: dict[str, Pending] = {}
        self.cancel: CALLBACK_TYPE | None = None

    async def initialize(self) -> None:
        for row in await self.api.load_storage(STORAGE_KEY) or []:
            try:
                item = Pending(**row)
                if item.expires and dt.datetime.fromisoformat(item.expires).tzinfo is None:
                    raise ValueError("Missing expiry timezone")
                if not isinstance(item.notification_id, str) or not isinstance(item.message, str):
                    raise TypeError("Missing notification id or text")
            except TypeError, ValueError:
                _LOGGER.warning("SUPERNOTIFY Skipping an invalid pending notification")
                continue
            self.items[item.notification_id] = item
        self._schedule()

    def shutdown(self) -> None:
        if self.cancel:
            self.cancel()
            self.cancel = None

    def _schedule(self) -> None:
        self.shutdown()
        now = dt_util.utcnow()
        deadlines = []
        expired = []
        for item in self.items.values():
            if item.expires:
                deadline = dt.datetime.fromisoformat(item.expires)
                if deadline <= now:
                    expired.append(item)
                else:
                    deadlines.append(deadline)
        if expired:
            self._change(expired, "expired")
        if deadlines:
            self.cancel = self.api.call_later((min(deadlines) - now).total_seconds(), self._expire)

    async def _expire(self, _now: dt.datetime) -> None:
        self._schedule()

    def _change(self, items: list[Pending], action: str) -> None:
        for item in items:
            if action == "read":
                item.read = True
            elif action in ("dismissed", "acknowledged", "expired"):
                del self.items[item.notification_id]
            # Private text belongs only in a scoped query, never on the shared lifecycle bus.
            payload = asdict(item)
            if item.person:
                for key in ("message", "title"):
                    del payload[key]
            self.api.fire_event(f"supernotify_notification_{action}", payload)
        if items:
            self.api.save_storage(STORAGE_KEY, [asdict(item) for item in self.items.values()])

    def put(self, item: Pending) -> None:
        previous = self.items.get(item.notification_id)
        if previous:
            if previous.person != item.person:
                raise ServiceValidationError("A pending notification cannot change audience")
            if previous.revision > item.revision:
                return  # an earlier delivery just completed out of order
        self.items[item.notification_id] = item
        self._change([item], "updated" if previous else "created")
        self._schedule()

    def can_access(self, person: str | None, context: Context | None) -> bool:
        return person is None or (context is not None and person == self.people.person_id_for_user_id(context.user_id))

    def visible(self, context: Context | None, priority: str | None = None) -> list[Pending]:
        person = self.people.person_id_for_user_id(context.user_id) if context else None
        return self.visible_for(person, priority)

    def visible_for(self, person: str | None, priority: str | None = None) -> list[Pending]:
        """Household reminders plus those addressed to the resolved recipient."""
        items = [
            item
            for item in self.items.values()
            if (item.person is None or item.person == person) and (not priority or item.priority == priority)
        ]
        return sorted(items, key=lambda item: (-PRIORITY_VALUES.get(item.priority, 0), item.created))

    def change(self, items: list[Pending], action: str) -> None:
        if action == "read":
            self._change([item for item in items if not item.read], "read")
            self._change([item for item in items if item.clear_on_read], "acknowledged")
        else:
            self._change(items, action)
        self._schedule()

    def clearable(self, context: Context | None) -> list[Pending]:
        """Require a specific request to clear a critical notification."""
        return [item for item in self.visible(context) if item.priority != PRIORITY_CRITICAL]

    def mobile_action(self, button: str, context: Context) -> None:
        # A button in an old push must never acknowledge a newer message under the same id.
        action, _, revision = button.partition("_")
        if action in ("acknowledged", "dismissed"):
            self.change(
                [item for item in self.visible(context) if item.revision == revision and item.mobile_ack], action
            )


PENDING_ACTIONS = {
    "get_pending_notifications": "list",
    "mark_notification_read": "read",
    "acknowledge_notification": "acknowledged",
    "dismiss_notification": "dismissed",
    "dismiss_all_notifications": "clear",
}


def pending_options(data: dict[str, Any], message: str, target: object, inbox: Inbox) -> dict[str, Any] | None:
    """Only the typed supernotify.notify action opts in. Leave transport-specific nested data alone."""
    if not data.pop("persistent", False):
        return None
    key = data.pop("notification_id", "").strip()
    if not key or not message.strip():
        raise ServiceValidationError("Persistent messages need a notification_id and message")
    audience = data.pop("pending_for", None)
    if not audience and (target or data.get("recipients")):
        raise ServiceValidationError("For targeted messages set pending_for to household or a person entity")
    person = None if audience == "household" else audience
    if person is not None and person not in inbox.people.people:
        raise ServiceValidationError("Unknown pending notification recipient")
    if key in inbox.items and inbox.items[key].person != person:
        raise ServiceValidationError("A pending notification cannot change audience")
    expiry = data.pop("expires_in", None)
    if expiry is not None and expiry.total_seconds() <= 0:
        raise ServiceValidationError("expires_in must be positive")
    return {
        "notification_id": key,
        "person": person,
        "expires_in": expiry,
        "mobile_ack": data.pop("mobile_ack", False),
        "clear_on_read": data.pop("clear_on_read", False),
    }

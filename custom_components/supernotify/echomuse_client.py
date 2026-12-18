"""Standalone client for Home Assistant integrations using EchoMuse managed indicators."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import hmac
import json
import re
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


class EchoMuseClient:
    """Use one instance per paired owner/controller. All IDs are local to that owner."""

    def __init__(self, hass: HomeAssistant, mac: str, owner: str, secret: bytes) -> None:
        self.hass = hass
        self.mac = mac.replace(":", "").lower()
        if not re.fullmatch("[0-9a-f]{12}", self.mac) or not re.fullmatch("[a-z][a-z0-9_-]{0,47}", owner):
            raise ValueError("Invalid controller MAC or integration ID")
        if len(secret.strip()) < 32:
            raise ValueError("Invalid pairing key")
        self.owner = owner
        self._secret = secret.strip()
        self._lock = asyncio.Lock()
        self._profiles: dict[str, Any] = {}
        self._active: dict[str, str] = {}
        self._registered = 0.0

    async def _send(self, action: str, rows: dict[str, Any]) -> None:
        body = json.dumps(
            dict(version=1, owner=self.owner, mac=self.mac, action=action, stamp=time.time_ns(), rows=rows),
            separators=(",", ":"),
        )
        packet = hmac.new(self._secret, body.encode(), hashlib.sha256).hexdigest() + "." + body
        if len(packet) > 65536 or len(rows) > 512:
            raise ValueError("EchoMuse update exceeds the controller limit")
        await self.hass.services.async_call(
            "esphome", f"echomuse_controller_managed_{action}_{self.mac}", {"packet": packet}, blocking=True
        )

    async def _sync(self, profiles: dict[str, Any], active: dict[str, str], force: bool = False) -> None:
        for ref in active.values():
            group, level = ref.split("/")
            if group not in profiles or level not in ("critical", "high", "medium", "low", "minimum"):
                raise ValueError("Unknown profile or priority")
        if force or profiles != self._profiles or not self._registered or time.monotonic() - self._registered > 300:
            await self._send("profiles", profiles)
            self._profiles = deepcopy(profiles)
            self._registered = time.monotonic()
        await self._send("active", active)
        self._active = active.copy()

    async def sync(self, profiles: dict[str, Any], active: dict[str, str], *, force: bool = False) -> None:
        """Replace only this integration's complete desired state."""
        async with self._lock:
            await self._sync(deepcopy(profiles), active.copy(), force)

    async def register(self, key: str, profile: dict[str, Any]) -> None:
        """Create or replace a profile without changing its identity."""
        async with self._lock:
            await self._sync({**self._profiles, key: deepcopy(profile)}, self._active)

    async def delete(self, key: str) -> None:
        async with self._lock:
            profiles = self._profiles.copy()
            profiles.pop(key, None)
            await self._sync(profiles, {k: v for k, v in self._active.items() if not v.startswith(key + "/")})

    async def activate(self, key: str, profile: str, priority: str) -> None:
        async with self._lock:
            await self._sync(self._profiles, {**self._active, key: profile + "/" + priority})

    async def clear(self, key: str) -> None:
        async with self._lock:
            await self._sync(self._profiles, {k: v for k, v in self._active.items() if k != key})

    async def renew(self) -> None:
        """Call every 40 seconds while the source is healthy."""
        async with self._lock:
            await self._sync(self._profiles, self._active)

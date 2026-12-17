"""Optional private inbox lights via the EchoMuse controller's ESPHome action."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import logging
import re
from typing import TYPE_CHECKING, Any

from homeassistant.const import EVENT_SERVICE_REGISTERED
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.selector import ColorRGBSelector, SelectSelector, SelectSelectorConfig
import voluptuous as vol

from .const import PRIORITY_VALUES

if TYPE_CHECKING:
    from homeassistant.core import Event, HomeAssistant
    from . import SupernotifyConfigEntry

_LOGGER = logging.getLogger(__name__)
CONF_ECHOMUSE = "echomuse"
ALL = "*"
OFF = "off"
MAC = vol.Match(r"^[0-9a-f]{12}$")
ROUTE = vol.Schema({
    vol.Required("controller"): MAC,
    vol.Required("dots"): vol.All([vol.Any(ALL, MAC)], vol.Length(min=1)),
    vol.Required("color"): ColorRGBSelector(),
})


def discover(hass: HomeAssistant) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """Match EchoMuse voice endpoints to the controller on the same host."""
    registry = dr.async_get(hass)
    controllers = {}
    dots = {}
    hosts = {}
    candidates = []
    for entry in hass.config_entries.async_entries("esphome"):
        mac = (entry.unique_id or "").replace(":", "").lower()
        host = entry.data.get("host")
        if entry.disabled_by or not host or not re.fullmatch("[0-9a-f]{12}", mac):
            continue
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
            if device.manufacturer != "EchoMuse" or device.disabled_by:
                continue
            name = device.name_by_user or device.name or entry.title
            if device.model == "Controller":
                controllers[mac] = f"{name} ({host})"
                hosts[host] = mac
            elif (device.model or "").startswith("Echo Dot") and (device.name or "").endswith(" Voice Assistant"):
                candidates.append((mac, name.removesuffix(" Voice Assistant"), host))
    for mac, name, host in candidates:
        if host in hosts:
            dots[mac] = (name, hosts[host])
    return controllers, dots


def recipient_fields(hass: HomeAssistant, saved: dict[str, Any]) -> dict[Any, Any]:
    controllers, dots = discover(hass)
    if not controllers and not saved:
        return {}
    if saved:
        controllers.setdefault(saved["controller"], "Unavailable controller")
        for mac in saved["dots"]:
            if mac != ALL:
                dots.setdefault(mac, ("Unavailable Dot", saved["controller"]))
    options = [{"value": OFF, "label": "Disabled"}]
    options.extend({"value": mac, "label": name} for mac, name in controllers.items())
    targets = [{"value": ALL, "label": "All Dots"}]
    for mac, (name, owner) in sorted(dots.items(), key=lambda item: item[1][0]):
        label = name if len(controllers) == 1 else f"{name} — {controllers[owner]}"
        targets.append({"value": mac, "label": label})
    return {
        vol.Optional(CONF_ECHOMUSE): section(
            vol.Schema({
                vol.Optional("controller", default=saved.get("controller", OFF)): SelectSelector(
                    SelectSelectorConfig(options=options, mode="dropdown")
                ),
                vol.Optional("dots", default=saved.get("dots", [])): SelectSelector(
                    SelectSelectorConfig(options=targets, multiple=True, mode="dropdown")
                ),
                vol.Optional("color", default=saved.get("color", vol.UNDEFINED)): ColorRGBSelector(),
            }),
            {"collapsed": not saved},
        )
    }


def validate_route(hass: HomeAssistant, route: dict[str, Any], saved: dict[str, Any]) -> bool:
    if route.get("controller", OFF) == OFF or route == saved:
        return True
    controllers, dots = discover(hass)
    selected = route.get("dots", [])
    owner = route["controller"]
    return bool(
        owner in controllers
        and any(route.get("color", []))
        and selected
        and (selected == [ALL] or all(mac in dots and dots[mac][1] == owner for mac in selected))
    )


def snapshots(entry: SupernotifyConfigEntry, *, priorities: bool = True) -> dict[str, dict[str, list[Any]]]:
    """Send one indicator per pending priority and color, without message or person data."""
    inbox = entry.runtime_data.inbox
    pending: dict[str, set[str]] = {}
    for item in inbox.items.values():
        if item.person and item.status == "pending":
            pending.setdefault(item.person, set()).add(item.priority)
    result: dict[str, dict[str, list[Any]]] = {}
    for sub in entry.subentries.values():
        if sub.subentry_type != "recipient" or not (route := sub.data.get(CONF_ECHOMUSE)):
            continue
        person = sub.data.get("person")
        recipient = inbox.people.people.get(person)
        if person not in pending or not recipient or not recipient.enabled:
            continue
        targets = result.setdefault(route["controller"], {})
        for dot in route["dots"]:
            indicators = targets.setdefault(dot, [])
            for level in reversed(PRIORITY_VALUES):
                if level not in pending[person]:
                    continue
                indicator = {"priority": level, "color": route["color"]} if priorities else route["color"]
                if indicator not in indicators:
                    indicators.append(indicator)
    return result


@callback
def attach(hass: HomeAssistant, entry: SupernotifyConfigEntry) -> None:
    """Renew short-lived snapshots and clear the last color on inbox changes."""
    lock = asyncio.Lock()
    stopped = False

    async def sync(_event: object = None) -> None:
        async with lock:
            if stopped:
                return
            services = hass.services.async_services().get("esphome", {})
            for name in list(services):
                match = re.fullmatch(r"echomuse_controller_private_(rings|priorities)_([a-f0-9]{12})", name)
                if not match:
                    continue
                kind, controller = match.groups()
                if kind == "rings" and f"echomuse_controller_private_priorities_{controller}" in services:
                    continue
                by_controller = snapshots(entry, priorities=kind == "priorities")
                payload = json.dumps(by_controller.get(controller, {}), separators=(",", ":"))
                try:
                    await hass.services.async_call("esphome", name, {"indicators": payload}, blocking=True)
                except Exception:
                    _LOGGER.debug("EchoMuse offline, retrying private lights on refresh", exc_info=True)

    @callback
    def registered(event: Event) -> None:
        if event.data.get("domain") == "esphome" and event.data.get("service", "").startswith(
            "echomuse_controller_private_"
        ):
            hass.async_create_task(sync())

    @callback
    def stop() -> None:
        nonlocal stopped
        stopped = True

    entry.async_on_unload(stop)
    entry.async_on_unload(hass.bus.async_listen("supernotify_inbox_changed", sync))
    entry.async_on_unload(hass.bus.async_listen(EVENT_SERVICE_REGISTERED, registered))
    entry.async_on_unload(async_track_time_interval(hass, sync, timedelta(seconds=40)))
    hass.async_create_task(sync())

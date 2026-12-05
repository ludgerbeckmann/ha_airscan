"""AirScan (eSCL) scanner integration with Paperless-ngx upload."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
import logging
import time
from pathlib import Path

import voluptuous as vol

from homeassistant.components import webhook
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.loader import async_get_integration

from .const import (
    COLOR_MODES,
    CONF_CHORD_WINDOW,
    LEGACY_CHORD_WINDOW,
    CONF_PAPERLESS_TOKEN,
    CONF_PAPERLESS_URL,
    CONF_PAPERLESS_VERIFY_SSL,
    CONF_ROOT,
    CONF_TLS,
    DEFAULT_ROOT,
    CONF_PAPERLESS_WEBHOOK,
    CONF_PAPERLESS_WEBHOOK_ID,
    DESTINATIONS,
    EVENT_PRINTER_OFFLINE,
    PAGE_SIZE_OPTIONS,
    DOMAIN,
    SERVICE_BATCH_ADD,
    SERVICE_BATCH_DISCARD,
    SERVICE_BATCH_SEND,
    SERVICE_RETRY_QUEUE,
    SERVICE_SCAN,
    SERVICE_CANCEL_SCAN,
    SERVICE_SEND_TEST,
    SOURCES,
)
from .escl import STATE_UNREACHABLE, Capabilities, EsclClient, EsclError, Status
from .delivery import STARTUP_DELAY, Outbox, async_retry_queue
from .notifications import Notifier, async_send_test_to_entry
from .paperless import PaperlessClient
from .scan import async_cancel_scan, async_batch_add, async_batch_discard, async_batch_send, async_scan
from .state import ScanTracker
from .duplex_reset import DuplexReset
from .triggers import ButtonTriggers

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.BUTTON, Platform.SENSOR, Platform.SWITCH]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

CARD_URL = f"/{DOMAIN}/ha-airscan-card.js"


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Serve the dashboard card and load it in the frontend."""
    integration = await async_get_integration(hass, DOMAIN)
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(Path(__file__).parent / "frontend" / "ha-airscan-card.js"), False)]
    )
    add_extra_js_url(hass, f"{CARD_URL}?v={integration.version}")
    return True


@dataclass
class AirscanData:
    """Runtime data of one config entry."""

    client: EsclClient
    capabilities: Capabilities
    paperless: PaperlessClient | None
    coordinator: DataUpdateCoordinator[Status]
    lock: asyncio.Lock
    tracker: ScanTracker
    outbox: Outbox
    scan_seq: int = 0   # counts scans, see scan._begin
    scan_task: asyncio.Future | None = None   # the scanner part of the running scan, so it can be cancelled
    cancel_requested: bool = False


type AirscanConfigEntry = ConfigEntry[AirscanData]

_ENTRY = {vol.Optional("config_entry"): cv.string}
_QUALITY = {
    vol.Optional("page_size"): vol.In(PAGE_SIZE_OPTIONS),
    vol.Optional("resolution"): vol.Coerce(int),
    vol.Optional("color_mode"): vol.In(COLOR_MODES),
}
_DELIVERY = {
    vol.Optional("destination", default="paperless"): vol.In(DESTINATIONS),
    vol.Optional("title"): cv.string,
    vol.Optional("tags"): vol.Any(cv.string, [cv.string]),
    vol.Optional("correspondent"): cv.string,
    vol.Optional("document_type"): cv.string,
    vol.Optional("directory"): cv.string,
}
SCAN_SCHEMA = vol.Schema(
    {
        **_ENTRY,
        vol.Optional("source", default="platen"): vol.In(SOURCES),
        vol.Optional("duplex", default=False): cv.boolean,
        vol.Optional("skip_blank"): cv.boolean,
        **_QUALITY,
        **_DELIVERY,
    }
)
BATCH_ADD_SCHEMA = vol.Schema({**_ENTRY, **_QUALITY, vol.Optional("skip_blank"): cv.boolean})
BATCH_SEND_SCHEMA = vol.Schema({**_ENTRY, **_DELIVERY})
BATCH_DISCARD_SCHEMA = vol.Schema(_ENTRY)


async def async_setup_entry(hass: HomeAssistant, entry: AirscanConfigEntry) -> bool:
    """Set up a scanner."""
    if entry.options.get(CONF_CHORD_WINDOW) == LEGACY_CHORD_WINDOW:
        # The options dialog stored the old default (1.0 s) as if it were a choice: drop it so the new default applies.
        # (Before the update listener is registered, so this does not reload the entry.)
        hass.config_entries.async_update_entry(
            entry, options={k: v for k, v in entry.options.items() if k != CONF_CHORD_WINDOW}
        )
    session = async_get_clientsession(hass, verify_ssl=False)  # printers use self-signed certs
    client = EsclClient(
        session,
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_TLS],
        entry.data.get(CONF_ROOT, DEFAULT_ROOT),
    )
    try:
        capabilities = await client.capabilities()
    except EsclError as err:
        raise ConfigEntryNotReady(str(err)) from err

    tracker = ScanTracker(hass, entry.entry_id)

    async def _update() -> Status:
        was_online, was_state = tracker.printer_online, tracker.printer_state
        started = time.monotonic()
        try:
            status = await client.status()
        except EsclError as err:
            # A printer in standby does not answer: that is normal, not an error. So no UpdateFailed
            # (Home Assistant would log an ERROR line each time); the sensor goes unavailable itself.
            tracker.printer_failures += 1
            _LOGGER.debug("Scanner status request failed: %s", err)
            if tracker.printer_online != was_online:
                _LOGGER.info("Scanner not reachable (switched off or in standby?): %s", err)
                tracker.update()            # the card shows "printer offline"
                hass.bus.async_fire(EVENT_PRINTER_OFFLINE, {"entry_id": entry.entry_id, "detail": ""})
            return Status(state=STATE_UNREACHABLE)
        tracker.status_latency = round(time.monotonic() - started, 2)
        if tracker.status_latency > 3:   # a printer that wakes up answers late
            _LOGGER.info("Scanner status answered after %.1f s (the printer was probably in standby)", tracker.status_latency)
        else:
            _LOGGER.debug("Scanner status answered after %.2f s", tracker.status_latency)
        if not was_online:
            _LOGGER.info("Scanner reachable again")
        tracker.printer_failures = 0
        tracker.printer_state = status.state
        if not was_online or status.state != was_state:
            tracker.update()
        return status

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        config_entry=entry,
        name=DOMAIN,
        update_method=_update,
        update_interval=timedelta(seconds=30),
    )
    await coordinator.async_config_entry_first_refresh()

    paperless = None
    if entry.options.get(CONF_PAPERLESS_URL) and entry.options.get(CONF_PAPERLESS_TOKEN):
        paperless = PaperlessClient(
            async_get_clientsession(
                hass, verify_ssl=entry.options.get(CONF_PAPERLESS_VERIFY_SSL, True)
            ),
            entry.options[CONF_PAPERLESS_URL],
            entry.options[CONF_PAPERLESS_TOKEN],
        )

    outbox = Outbox(hass, Path(hass.config.path("ha_airscan_outbox", entry.entry_id)), tracker.update, entry.entry_id)
    await outbox.async_load()
    data = AirscanData(client, capabilities, paperless, coordinator, asyncio.Lock(), tracker, outbox)
    outbox.data = data
    entry.runtime_data = data
    if outbox.pending:   # scans from before the restart are still waiting
        tracker.update("queued", f"{len(outbox.pending)} Scan(s) warten auf Paperless")
        outbox.async_schedule(STARTUP_DELAY)
    notifier = Notifier(hass, entry)
    notifier.async_start()
    ButtonTriggers(hass, entry).async_start()
    DuplexReset(hass, entry).async_start()
    if entry.options.get(CONF_PAPERLESS_WEBHOOK) and (webhook_id := entry.options.get(CONF_PAPERLESS_WEBHOOK_ID)):
        try:
            webhook.async_register(
                hass, DOMAIN, f"{entry.title} – Paperless", webhook_id,
                notifier.async_handle_webhook, local_only=True, allowed_methods=["POST"],
            )
            entry.async_on_unload(lambda: webhook.async_unregister(hass, webhook_id))
        except ValueError as err:   # id already used, e.g. by an automation that was not switched off yet
            _LOGGER.error("Cannot register the Paperless webhook '%s': %s", webhook_id, err)
    entry.async_on_unload(entry.add_update_listener(_reload))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if not hass.services.has_service(DOMAIN, SERVICE_SCAN):

        def _register(name, func, schema, response=False):
            async def _handler(call: ServiceCall):
                params = dict(call.data)
                entries = [
                    e
                    for e in hass.config_entries.async_entries(DOMAIN)
                    if hasattr(e, "runtime_data")
                    and params.get("config_entry") in (None, e.entry_id)
                ]
                params.pop("config_entry", None)
                if len(entries) != 1:
                    raise ServiceValidationError(
                        "Scanner nicht eindeutig – bitte 'config_entry' angeben"
                    )
                return await func(hass, entries[0], **params)

            hass.services.async_register(
                DOMAIN,
                name,
                _handler,
                schema=schema,
                supports_response=SupportsResponse.OPTIONAL if response else SupportsResponse.NONE,
            )

        _register(SERVICE_SCAN, async_scan, SCAN_SCHEMA, True)
        _register(SERVICE_BATCH_ADD, async_batch_add, BATCH_ADD_SCHEMA, True)
        _register(SERVICE_BATCH_SEND, async_batch_send, BATCH_SEND_SCHEMA, True)
        _register(SERVICE_BATCH_DISCARD, async_batch_discard, BATCH_DISCARD_SCHEMA)
        _register(SERVICE_RETRY_QUEUE, async_retry_queue, BATCH_DISCARD_SCHEMA, True)
        _register(SERVICE_SEND_TEST, async_send_test_to_entry, BATCH_DISCARD_SCHEMA)
        _register(SERVICE_CANCEL_SCAN, async_cancel_scan, BATCH_DISCARD_SCHEMA)
    return True


async def _reload(hass: HomeAssistant, entry: AirscanConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: AirscanConfigEntry) -> bool:
    """Unload a scanner."""
    entry.runtime_data.tracker.cancel_timer()
    entry.runtime_data.outbox.async_cancel()
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and not any(
        e.entry_id != entry.entry_id and e.state.value == "loaded"
        for e in hass.config_entries.async_entries(DOMAIN)
    ):
        for service in (SERVICE_SCAN, SERVICE_BATCH_ADD, SERVICE_BATCH_SEND, SERVICE_BATCH_DISCARD, SERVICE_RETRY_QUEUE, SERVICE_SEND_TEST, SERVICE_CANCEL_SCAN):
            hass.services.async_remove(DOMAIN, service)
    return unloaded

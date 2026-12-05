"""Status, page counter and feeder sensors."""

from __future__ import annotations

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import AirscanConfigEntry
from .const import (
    CONF_ADF_ALIGN,
    CONF_BATCH_AUTO_SEND,
    CONF_BLANK_DETECTION,
    CONF_COLOR_MODE,
    CONF_PAGE_SIZE,
    CONF_PAPERLESS_URL,
    CONF_RESOLUTION,
    DEFAULT_ADF_ALIGN,
    DEFAULT_COLOR_MODE,
    DEFAULT_PAGE_SIZE,
    DEFAULT_RESOLUTION,
    DOMAIN,
)
from .escl import ADF_STATE_OPTIONS, STATE_UNREACHABLE, adf_state_key
from .state import STATUSES


def _device(entry: AirscanConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.unique_id)},
        name=entry.title,
        model=entry.runtime_data.capabilities.model,
    )


async def async_setup_entry(
    hass: HomeAssistant, entry: AirscanConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add sensors."""
    entities: list[SensorEntity] = [JobStatusSensor(entry), PagesSensor(entry), LastScanSensor(entry), QueueSensor(entry)]
    caps = entry.runtime_data.capabilities
    if caps.adf_simplex or caps.adf_duplex:
        entities.append(FeederSensor(entry))
    async_add_entities(entities)


class _TrackerSensor(SensorEntity):
    """Sensor pushed by the ScanTracker."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: AirscanConfigEntry, key: str) -> None:
        self._tracker = entry.runtime_data.tracker
        self._attr_unique_id = f"{entry.unique_id}_{key}"
        self._attr_device_info = _device(entry)

    async def async_added_to_hass(self) -> None:
        """Subscribe to tracker updates."""
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self._tracker.signal, self.async_write_ha_state)
        )


class JobStatusSensor(_TrackerSensor):
    """idle / batch / running / done / error with a detail text."""

    _attr_translation_key = "status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATUSES

    def __init__(self, entry: AirscanConfigEntry) -> None:
        super().__init__(entry, "status")
        self._entry = entry

    @property
    def native_value(self) -> str:
        """Current job status."""
        return self._tracker.status

    @property
    def extra_state_attributes(self) -> dict[str, str | int | None]:
        """Detail text, page counter and the facts of the last finished scan."""
        opts = self._entry.options
        expires = self._tracker.batch_expires_at
        return {
            "detail": self._tracker.detail,
            "duplex_default": self._tracker.duplex_default,
            "cancellable": self._tracker.cancellable,
            "ingesting": self._tracker.ingesting,
            "status_latency": self._tracker.status_latency,
            "notice": self._tracker.notice,
            "notice_at": self._tracker.notice_at.isoformat() if self._tracker.notice_at else None,
            "printer_online": self._tracker.printer_online,
            "printer_state": self._tracker.printer_state,
            "pages": self._tracker.pages,
            "batch_pages": len(self._tracker.batch),
            "batch_expires_at": expires.isoformat() if expires else None,
            "batch_auto_send": bool(opts.get(CONF_BATCH_AUTO_SEND, False)),
            "paperless_url": opts.get(CONF_PAPERLESS_URL) or None,
            # Defaults of the integration, shown by the dashboard card.
            "settings": {
                "resolution": opts.get(CONF_RESOLUTION, DEFAULT_RESOLUTION),
                "color_mode": opts.get(CONF_COLOR_MODE, DEFAULT_COLOR_MODE),
                "page_size": opts.get(CONF_PAGE_SIZE, DEFAULT_PAGE_SIZE),
                "blank_detection": bool(opts.get(CONF_BLANK_DETECTION, False)),
                "adf_align": opts.get(CONF_ADF_ALIGN, DEFAULT_ADF_ALIGN),
            },
            **self._tracker.last,
        }


class PagesSensor(_TrackerSensor):
    """Pages of the running/last job, or of the open batch."""

    _attr_translation_key = "pages"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, entry: AirscanConfigEntry) -> None:
        super().__init__(entry, "pages")

    @property
    def native_value(self) -> int:
        """Page count."""
        return self._tracker.pages


class QueueSensor(_TrackerSensor):
    """Scans waiting for Paperless (stored on disk, retried automatically)."""

    _attr_translation_key = "queue"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, entry: AirscanConfigEntry) -> None:
        super().__init__(entry, "queue")
        self._outbox = entry.runtime_data.outbox

    @property
    def native_value(self) -> int:
        """Number of scans that will be retried."""
        return len(self._outbox.pending)

    @property
    def extra_state_attributes(self) -> dict:
        """What is waiting and why; refused documents stay on disk."""
        retry = self._outbox.next_retry
        return {
            "next_retry": retry.isoformat() if retry else None,
            "rejected": len(self._outbox.rejected),
            "items": [
                {"title": i.get("title"), "created": i.get("created"), "attempts": i.get("attempts"),
                 "last_error": i.get("last_error"), "rejected": i.get("rejected", False)}
                for i in self._outbox.items
            ],
        }


class LastScanSensor(_TrackerSensor, RestoreSensor):
    """When the last scan finished; survives a Home Assistant restart."""

    _attr_translation_key = "last_scan"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, entry: AirscanConfigEntry) -> None:
        super().__init__(entry, "last_scan")

    async def async_added_to_hass(self) -> None:
        """Restore the last value, then follow the tracker."""
        await super().async_added_to_hass()
        if (
            self._tracker.finished_at is None
            and (last := await self.async_get_last_sensor_data())
            and last.native_value is not None
        ):
            self._tracker.finished_at = last.native_value

    @property
    def native_value(self):
        """Time the last scan finished."""
        return self._tracker.finished_at


class FeederSensor(CoordinatorEntity, SensorEntity):
    """Document feeder: loaded / empty (as reported by the printer)."""

    _attr_has_entity_name = True
    _attr_translation_key = "feeder"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ADF_STATE_OPTIONS

    def __init__(self, entry: AirscanConfigEntry) -> None:
        super().__init__(entry.runtime_data.coordinator)
        self._attr_unique_id = f"{entry.unique_id}_feeder"
        self._attr_device_info = _device(entry)

    @property
    def available(self) -> bool:
        """Not while the printer does not answer (standby, switched off)."""
        return super().available and self.coordinator.data.state != STATE_UNREACHABLE

    @property
    def native_value(self) -> str | None:
        """Feeder state; may be stale after standby (a scan refreshes it)."""
        return adf_state_key(self.coordinator.data.adf_state)

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Raw eSCL states."""
        return {
            "scanner_state": self.coordinator.data.state,
            "adf_state": self.coordinator.data.adf_state,
        }

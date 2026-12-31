"""Report actual publication separately from the requested switch state."""

from typing import ClassVar

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity

from .entity import ServiceEntity, setup_entities


async def async_setup_entry(hass, entry, async_add_entities):
    setup_entities(entry, async_add_entities, "sensor", ServiceStatus)


class ServiceStatus(ServiceEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_translation_key = "status"
    _attr_options: ClassVar[list[str]] = ["published", "disabled", "waiting", "error"]

    @property
    def native_value(self):
        return self.status[0]

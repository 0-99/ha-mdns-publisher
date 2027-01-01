"""Bind each persistent entity pair to the service subentry that owns it."""

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity


class ServiceEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, runtime, key):
        self.runtime = runtime
        self.key = key
        self.record = runtime.publisher.records[key]
        self.status = runtime.publisher.status[key]
        self.txt = runtime.publisher.txt.get(key, {})
        # Temporary services must not leave entity registry rows behind.
        if self.record["persistent"]:
            self._attr_unique_id = f"{runtime.entry.entry_id}_{key}"
        self._attr_translation_placeholders = {"instance": self.record["name"]}

    @property
    def suggested_object_id(self):
        # Keep the existing ID convention independent of the localized role.
        return f"mDNS {self.record['name']}"

    @property
    def extra_state_attributes(self):
        return {
            "service_id": self.key,
            "instance": self.record["name"],
            "error": self.status[1],
            **self.txt,
        }


def setup_entities(entry, add, platform, cls):
    runtime = entry.runtime_data
    entities = {}

    @callback
    def update(key):
        entity = entities.get(key)
        record = runtime.publisher.records.get(key)
        if not record:
            if entity:
                del entities[key]
                # HA removes registry-backed entities with the subentry.
                # Only temporary entities need explicit removal.
                if (
                    not entity.unique_id
                    and entity.hass
                    and entity.entity_id in entity.platform.entities
                ):
                    runtime.hass.async_create_task(entity.async_remove())
            return
        if not entity:
            entities[key] = entity = cls(runtime, key)
            item = runtime.find(key)
            add([entity], config_subentry_id=item.subentry_id if item else None)
            return
        status = runtime.publisher.status[key]
        txt = runtime.publisher.txt.get(key, {})
        if (entity.record, entity.status, entity.txt) != (record, status, txt):
            entity.txt = txt
            entity.record, entity.status = record, status
            entity._attr_translation_placeholders = {"instance": record["name"]}
            # HA caches the translated name across state writes.
            entity.__dict__.pop("name", None)
            if entity.hass:
                entity.async_write_ha_state()

    runtime.platforms[platform] = update
    for key in runtime.publisher.records:
        update(key)

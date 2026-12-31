"""Home Assistant event subscriptions, rendering and persistent subentries."""

import logging
from datetime import UTC, datetime
from types import MappingProxyType

import aiodns
import voluptuous as vol
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import callback
from homeassistant.exceptions import TemplateError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import (
    TrackTemplate,
    async_track_point_in_utc_time,
    async_track_state_change_event,
    async_track_template_result,
)
from homeassistant.helpers.template import Template

from .publisher import Publisher, address_list
from .resolver import DNSCache

_LOG = logging.getLogger(__name__)


def subentry(record):
    return ConfigSubentry(
        subentry_type="service",
        title=record["name"],
        unique_id=record["id"],
        data=MappingProxyType(record.copy()),
    )


def expressions(record):
    if record["condition"] == "template":
        yield record["condition_template"]
    yield from record["templates"].values()


def validate_templates(hass, record):
    for source in expressions(record):
        Template(source, hass).ensure_valid()


class Runtime:
    def __init__(self, hass, entry, zc, addresses):
        self.hass = hass
        self.entry = entry
        self.publisher = Publisher(zc, addresses, self.save, self)
        self.dns = DNSCache(None, self.notify, entry.options)
        self.listeners = {}
        self.pending = set()
        self.platforms = {}
        self.snapshot = self.definitions()
        self.options = dict(entry.options)
        self.stopped = False

    def validate(self, record):
        validate_templates(self.hass, record)

    def definitions(self):
        return {s.unique_id: dict(s.data) for s in self.entry.subentries.values()}

    def find(self, key):
        return next(
            (s for s in self.entry.subentries.values() if s.unique_id == key), None
        )

    def save(self, records):
        # Apply only the delta. A concurrent UI edit can already be visible
        # on the entry while its update listener is waiting for network I/O.
        manager = self.hass.config_entries
        for key in self.snapshot.keys() - records.keys():
            if item := self.find(key):
                manager.async_remove_subentry(self.entry, item.subentry_id)
        for key, record in records.items():
            if record == self.snapshot.get(key):
                continue
            if item := self.find(key):
                if item.data != record:
                    manager.async_update_subentry(
                        self.entry, item, data=record, title=record["name"]
                    )
            else:
                manager.async_add_subentry(self.entry, subentry(record))
        self.snapshot = records.copy()

    async def entry_updated(self, hass, entry):
        if self.stopped:
            return
        if entry.options != self.options:
            self.options = dict(entry.options)
            self.dns.configure(self.options)
        # Re-read each item after awaiting the previous one. Changes made
        # by our own actions have already been applied to the publisher.
        for key in self.snapshot.keys() | self.definitions().keys():
            item = self.find(key)
            current = self.publisher.records.get(key)
            if item and current != item.data:
                await self.publisher.change("sync", dict(item.data))
            elif not item and current and current["persistent"]:
                await self.publisher.change("remove", {"id": key})

    def condition(self, record):
        if record["condition"] == "state":
            return self.hass.states.is_state(
                record["condition_entity"], record["condition_state"]
            )
        if record["condition"] == "template":
            result = Template(record["condition_template"], self.hass).async_render(
                strict=True
            )
            return cv.boolean(result)
        return True

    async def evaluate(self, record, force):
        try:
            if not self.condition(record):
                return None
            props = dict(record["properties"])
            for key, source in record["templates"].items():
                # Keep text such as "001" unchanged when rendering a TXT value.
                props[key] = Template(source, self.hass).async_render(
                    parse_result=False, strict=True
                )
        except (TemplateError, vol.Invalid, TypeError, ValueError) as err:
            raise ValueError("Invalid template result") from err

        target = record["target"]
        if target == "local":
            addresses = self.publisher.addresses
        elif target == "ip":
            addresses = address_list(record["address"])
        elif target == "entity":
            state = self.hass.states.get(record["address_entity"])
            if not state or state.state in ("unknown", "unavailable"):
                raise ValueError("Address entity unavailable")
            attr = record.get("attribute")
            value = state.attributes.get(attr) if attr else state.state
            try:
                addresses = address_list(value)
            except ValueError as err:
                raise ValueError("Invalid entity address") from err
        else:
            # A local-only installation needs no additional DNS channel.
            if self.dns.resolver is None:
                self.dns.resolver = aiodns.DNSResolver()
            ips = await self.dns.resolve(record, force)
            if not ips:
                raise ValueError("DNS resolution failed")
            addresses = address_list(ips)
        return addresses, props

    @callback
    def notify(self, key):
        if self.stopped or key in self.pending:
            return
        self.pending.add(key)
        self.hass.async_create_task(self.refresh(key))

    async def refresh(self, key):
        self.pending.discard(key)
        if self.stopped:
            return
        try:
            await self.publisher.change("evaluate", {"id": key})
        except Exception:  # noqa: BLE001 - isolate failures between services
            if not self.stopped:
                _LOG.exception("Failed to refresh mDNS service %s", key)

    def watch(self, record):
        key = record["id"]
        unsub = self.listeners[key] = []

        @callback
        def changed(*_):
            self.notify(key)

        entities = {
            record[k] for k in ("address_entity", "condition_entity") if k in record
        }
        if entities:
            unsub.append(
                async_track_state_change_event(self.hass, list(entities), changed)
            )
        sources = set(expressions(record))
        if sources:
            tracker = async_track_template_result(
                self.hass,
                [
                    TrackTemplate(Template(source, self.hass), None)
                    for source in sources
                ],
                changed,
                strict=True,
            )
            unsub.append(tracker.async_remove)
            tracker.async_refresh()
        if "expires_at" in record:
            deadline = datetime.fromtimestamp(record["expires_at"], UTC)
            unsub.append(async_track_point_in_utc_time(self.hass, changed, deadline))

    def changed(self, key, old):
        record = self.publisher.records.get(key)
        if record != old or key not in self.listeners:
            for cancel in self.listeners.pop(key, ()):
                cancel()
            if record and record["enabled"]:
                self.watch(record)
        self.dns.reconcile(self.publisher.records, self.publisher.status)
        self.broadcast(key)

    def broadcast(self, key):
        for update in self.platforms.values():
            update(key)

    async def close(self):
        self.stopped = True
        for callbacks in self.listeners.values():
            for cancel in callbacks:
                cancel()
        self.listeners.clear()
        self.pending.clear()
        self.platforms.clear()
        await self.dns.close()

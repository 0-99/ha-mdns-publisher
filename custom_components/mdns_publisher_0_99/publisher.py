"""Publish DNS-SD records owned by this integration only."""

import asyncio
import logging
import re
from uuid import uuid4

from zeroconf.asyncio import AsyncServiceInfo

_LOG = logging.getLogger(__name__)


def validate(record):
    # Use a single unescaped instance label. The DNS limit counts UTF-8
    # bytes, so a valid character count can still exceed the wire limit.
    name = record["name"]
    if not name.strip() or "." in name or len(name.encode()) > 63:
        raise ValueError("Use one nonempty instance label of at most 63 bytes")
    if not re.fullmatch(r"_[a-z0-9-]{1,15}\._(?:tcp|udp)\.local\.", record["type"]):
        raise ValueError("Expected _service._tcp.local. or _service._udp.local.")
    if not 1 <= record["port"] <= 65535:
        raise ValueError("Invalid port")
    size = 0
    keys = set()
    for key, value in record["properties"].items():
        # The two ASCII ranges skip "=" because it separates key and value.
        # DNS-SD compares keys without regard to case (RFC 6763, section 6).
        if not re.fullmatch(r"[!-<>-~]+", key) or key.lower() in keys:
            raise ValueError("Use unique printable ASCII TXT keys without '='")
        keys.add(key.lower())
        # Include the "=" in the payload. Each TXT string has a separate
        # one-byte length prefix, counted only toward the total below.
        length = len(key) + 1 + len(value.encode())
        if length > 255:
            raise ValueError("TXT item exceeds 255 bytes")
        size += length + 1
    # This is our aggregate TXT budget to limit multicast packet size.
    if size > 1200:
        raise ValueError("TXT data exceeds 1200 bytes")


class Publisher:
    def __init__(self, zc, addresses, save):
        self.zc = zc
        self.addresses = addresses
        self.save = save
        # records holds the desired configuration. active contains only the
        # registrations we own and can withdraw from the shared responder.
        self.records = {}
        self.active = {}
        # Network calls yield control. Serialize changes with shutdown so
        # concurrent actions cannot overwrite each other's saved snapshots.
        self.lock = asyncio.Lock()
        self.closed = False

    def info(self, record):
        validate(record)
        return AsyncServiceInfo(
            record["type"],
            name=record["name"] + "." + record["type"],
            port=record["port"],
            properties=record["properties"],
            server=record["host"],
            # Use the addresses selected at setup time. They can change
            # across restarts even though the saved target hostname stays stable.
            parsed_addresses=self.addresses,
        )

    async def restore(self, records):
        self.records = dict(records)
        for key, record in records.items():
            try:
                info = self.info(record)
                # Keep the requested name on the LAN. If it is taken, leave
                # this record inactive and continue restoring the others.
                await self.zc.async_register_service(info, allow_name_change=False)
                self.active[key] = info
            except Exception:
                _LOG.exception("Could not restore mDNS service %s", key)

    async def change(self, action, data):
        async with self.lock:
            if self.closed:
                raise ValueError("Publisher is unloading")
            key = data["id"]
            # Stage changes in a new mapping. Replace nested records rather than
            # mutating them, so a failed network operation leaves saved data intact.
            records = self.records.copy()
            if action == "publish":
                if key in records:
                    raise ValueError("ID already exists")
                # Give each service a stable SRV target independent of its display
                # name. Persist it so a reload does not generate another hostname.
                record = {**data, "host": f"mdns-{uuid4().hex}.local."}
                info = self.info(record)
                # Check saved names too, including services that failed to restore.
                if any(info.name.casefold() == (r["name"] + "." + r["type"]).casefold()
                       for r in records.values()):
                    raise ValueError("Instance name already exists for this type")
                await self.zc.async_register_service(info, allow_name_change=False)
                records[key] = record
                self.active[key] = info
            elif key not in records:
                raise ValueError("Unknown ID")
            elif action == "update":
                old = records[key]
                # Patch only the supplied TXT keys. Validate the merged record
                # because the combined payload may exceed the size budget.
                props = {**old["properties"], **data["properties"]}
                records[key] = {**old, "properties": props}
                info = self.info(records[key])
                if key in self.active:
                    await self.zc.async_update_service(info)
                else:
                    # Retry a saved service whose registration failed at startup.
                    await self.zc.async_register_service(info, allow_name_change=False)
                self.active[key] = info
            elif action == "remove":
                if key in self.active:
                    # Keep the handle until withdrawal succeeds so the caller can retry.
                    await self.zc.async_unregister_service(self.active[key])
                    del self.active[key]
                # An inactive record can still be removed from persistent storage.
                del records[key]
            else:
                raise ValueError("Unknown action")
            self.records = records
            self.save(records)

    async def close(self):
        async with self.lock:
            # Reject queued actions before withdrawing our registrations.
            # Keep saved definitions for the next setup and leave HA's shared
            # Zeroconf instance running for other integrations.
            self.closed = True
            for key, info in list(self.active.items()):
                try:
                    await self.zc.async_unregister_service(info)
                    del self.active[key]
                except Exception:
                    _LOG.exception("Could not unregister %s", key)

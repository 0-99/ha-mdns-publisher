"""Publish DNS-SD records owned by this integration only."""

import asyncio
import logging
import re
from uuid import uuid4

from zeroconf.asyncio import AsyncServiceInfo

_LOG = logging.getLogger(__name__)


def validate(record):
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
        if not re.fullmatch(r"[!-<>-~]+", key) or key.lower() in keys:
            raise ValueError("Use unique printable ASCII TXT keys without '='")
        keys.add(key.lower())
        length = len(key) + 1 + len(value.encode())
        if length > 255:
            raise ValueError("TXT item exceeds 255 bytes")
        size += length + 1
    if size > 1200:
        raise ValueError("TXT data exceeds 1200 bytes")


class Publisher:
    def __init__(self, zc, addresses, save):
        self.zc = zc
        self.addresses = addresses
        self.save = save
        self.records = {}
        self.active = {}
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
            parsed_addresses=self.addresses,
        )

    async def restore(self, records):
        self.records = dict(records)
        for key, record in records.items():
            try:
                info = self.info(record)
                await self.zc.async_register_service(info, allow_name_change=False)
                self.active[key] = info
            except Exception:
                _LOG.exception("Could not restore mDNS service %s", key)

    async def change(self, action, data):
        async with self.lock:
            if self.closed:
                raise ValueError("Publisher is unloading")
            key = data["id"]
            records = self.records.copy()
            if action == "publish":
                if key in records:
                    raise ValueError("ID already exists")
                record = {**data, "host": f"mdns-{uuid4().hex}.local."}
                info = self.info(record)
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
                props = {**old["properties"], **data["properties"]}
                records[key] = {**old, "properties": props}
                info = self.info(records[key])
                if key in self.active:
                    await self.zc.async_update_service(info)
                else:
                    await self.zc.async_register_service(info, allow_name_change=False)
                self.active[key] = info
            elif action == "remove":
                if key in self.active:
                    await self.zc.async_unregister_service(self.active[key])
                    del self.active[key]
                del records[key]
            else:
                raise ValueError("Unknown action")
            self.records = records
            self.save(records)

    async def close(self):
        async with self.lock:
            self.closed = True
            for key, info in list(self.active.items()):
                try:
                    await self.zc.async_unregister_service(info)
                    del self.active[key]
                except Exception:
                    _LOG.exception("Could not unregister %s", key)

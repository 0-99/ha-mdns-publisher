"""Use real DNS-SD records without sending packets on the LAN."""

from pathlib import Path
import asyncio
import sys
import unittest
from unittest.mock import AsyncMock

# Import the publisher in isolation. Importing the integration package
# would also import Home Assistant modules that these unit tests do not need.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components/mdns_publisher_0_99"))
from publisher import Publisher


def record(key):
    return dict(id=key, name="Test " + key, type="_demo._tcp.local.",
                port=18009, properties={"state": "0", "version": "1"})


class TestPublisher(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.zc = AsyncMock()
        # Capture the same snapshots that Home Assistant would persist.
        self.saved = []
        self.pub = Publisher(self.zc, ["192.0.2.1"], self.saved.append)

    async def test_independent_records(self):
        # Both actions share a publisher. Updating one must preserve its
        # untouched TXT fields and the entire second service.
        await asyncio.gather(*(self.pub.change("publish", record(k)) for k in ("a", "b")))
        await self.pub.change("update", {"id": "a", "properties": {"state": "1"}})
        self.assertEqual(self.pub.active["a"].properties, {b"state": b"1", b"version": b"1"})
        self.assertEqual(self.pub.active["b"].properties[b"state"], b"0")
        self.zc.async_update_service.assert_awaited_once()
        await self.pub.change("remove", {"id": "a"})
        self.assertEqual(list(self.saved[-1]), ["b"])
        self.zc.async_unregister_service.assert_awaited_once()

    async def test_restore_and_shutdown(self):
        await self.pub.change("publish", record("office"))
        host = self.pub.active["office"].server
        await self.pub.close()
        self.assertFalse(self.pub.active)
        # Simulate a restart after an address change. The SRV target should
        # survive while its address follows the new network configuration.
        other = Publisher(self.zc, ["192.0.2.2"], self.saved.append)
        await other.restore(self.saved[-1])
        self.assertEqual(other.active["office"].server, host)
        self.assertEqual(other.active["office"].parsed_addresses(), ["192.0.2.2"])

    async def test_conflicts(self):
        await self.pub.change("publish", record("a"))
        # Local ID collisions and case-insensitive DNS name collisions
        # must both be caught before a second registration reaches the LAN.
        for data in (record("a"), dict(record("b"), name="TEST A")):
            with self.assertRaises(ValueError):
                await self.pub.change("publish", data)
        self.zc.async_register_service.assert_awaited_once()

    async def test_invalid(self):
        # 32 two-byte characters exceed a DNS label by one byte.
        # Likewise, "k=" plus 254 bytes exceeds a single TXT string by one.
        for bad in (dict(name="ä"*32), dict(type="demo"), dict(port=0),
                    dict(properties={"k": "x"*254}), dict(properties={"a=b":"x"}),
                    dict(properties={"x":"1","X":"2"})):
            with self.assertRaises(ValueError):
                await self.pub.change("publish", {**record("a"), **bad})
        self.assertFalse(self.saved)

    async def test_failure_does_not_replace_record(self):
        await self.pub.change("publish", record("a"))
        # Fail after validation to check both live and persistent state.
        self.zc.async_update_service.side_effect = OSError
        with self.assertRaises(OSError):
            await self.pub.change("update", {"id": "a", "properties": {"state": "1"}})
        self.assertEqual(self.pub.active["a"].properties[b"state"], b"0")
        self.assertEqual(len(self.saved), 1)

    async def test_remove_unknown(self):
        with self.assertRaises(ValueError):
            await self.pub.change("remove", {"id": "missing"})
        self.zc.async_unregister_service.assert_not_awaited()

    async def test_udp(self):
        await self.pub.change("publish", dict(record("a"), type="_demo._udp.local."))
        self.assertEqual(self.pub.active["a"].name, "Test a._demo._udp.local.")

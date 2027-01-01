"""Exercise deadlines, targets and DNS without contacting any resolver."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "custom_components/mdns_publisher")
)
from publisher import Publisher, definition
from resolver import Answer, DNSCache, lookup

BASE = {"id": "demo", "name": "Demo", "type": "_http._tcp.local.", "port": 8080}


class TestServices(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.saved = []
        self.pub = Publisher(AsyncMock(), ["192.0.2.1"], self.saved.append)

    async def test_equivalent_ipv6_spellings(self):
        canonical = "2001:db8::1"
        variants = {
            "leading zeros": "2001:0db8::1",
            "uppercase": "2001:DB8::1",
            "fully expanded": "2001:0db8:0000:0000:0000:0000:0000:0001",
            "uncompressed": "2001:db8:0:0:0:0:0:1",
            "mixed case": "2001:Db8::1",
            "surrounding whitespace": "  2001:db8::1  ",
        }
        for label, variant in variants.items():
            with self.subTest(spelling=label):
                saved = []
                pub = Publisher(AsyncMock(), [], saved.append)
                # Put the variant first so keeping the first raw string cannot pass.
                await pub.change(
                    "publish",
                    {**BASE, "target": "ip", "address": [variant, canonical]},
                )
                self.assertEqual(saved[-1]["demo"]["address"], canonical)
                self.assertEqual(pub.active["demo"].parsed_addresses(), [canonical])
                # Changing only the spelling must not trigger a network update.
                await pub.change("update", {"id": "demo", "address": variant})
                pub.zc.async_update_service.assert_not_awaited()
                self.assertEqual(len(saved), 1)

    async def test_multiple_addresses(self):
        ips = ["192.0.2.1", "192.0.2.2", *(f"2001:db8::{i}" for i in range(1, 9))]
        await self.pub.change(
            "publish", {**BASE, "target": "ip", "address": [*ips, "2001:0db8::1"]}
        )
        self.assertEqual(self.saved[-1]["demo"]["address"], ips)
        self.assertCountEqual(self.pub.active["demo"].parsed_addresses(), ips)
        await self.pub.change("update", {"id": "demo", "address": ips[::-1]})
        self.pub.zc.async_update_service.assert_not_awaited()
        other = Publisher(AsyncMock(), [], self.saved.append)
        await other.restore(self.saved[-1])
        self.assertCountEqual(other.active["demo"].parsed_addresses(), ips)
        for value in (
            [],
            ["bad", ips[0]],
            [ips[0], None],
            [ips[0], "ff02::1"],
            "192.0.2.1,",
        ):
            with self.assertRaises(ValueError):
                await other.change("update", {"id": "demo", "address": value})
            self.assertCountEqual(other.active["demo"].parsed_addresses(), ips)
        await other.change("update", {"id": "demo", "address": ips[0]})
        self.assertEqual(other.active["demo"].parsed_addresses(), ips[:1])

    async def test_transient(self):
        await self.pub.change("publish", {**BASE, "persistent": False})
        await self.pub.change("disable", {"id": "demo"})
        self.assertFalse(self.saved)
        await self.pub.change("publish", {**BASE, "id": "other", "name": "Other"})
        self.assertEqual(list(self.saved[-1]), ["other"])

    async def test_mixed_expiry_on_restore(self):
        # Expiring the first entry must not erase later, still valid entries.
        records = {}
        for index, mode in enumerate(("disable", "delete", "disable")):
            key = str(index)
            records[key] = definition(
                {**BASE, "id": key, "name": key, "duration": 60, "on_expiry": mode}
            )
            if index < 2:
                records[key]["expires_at"] = 1
        await self.pub.restore(records)
        self.assertEqual(list(self.pub.active), ["2"])
        self.assertEqual(list(self.saved[-1]), ["0", "2"])
        self.assertEqual(self.pub.status["0"][0], "disabled")
        await self.pub.change("enable", {"id": "0"})
        deadline = self.pub.records["0"]["expires_at"]
        self.assertGreater(deadline, 1)
        await self.pub.change("update", {"id": "0", "port": 999})
        self.assertEqual(self.pub.records["0"]["expires_at"], deadline)

    async def test_update_target_and_name(self):
        await self.pub.change("publish", BASE)
        host = self.pub.active["demo"].server
        await self.pub.change(
            "update",
            {
                "id": "demo",
                "target": "ip",
                "address": "2001:db8::1",
                "name": "New",
                "type": "_demo._udp.local.",
                "port": 42,
            },
        )
        info = self.pub.active["demo"]
        self.assertEqual(info.server, host)
        self.assertEqual(info.port, 42)
        self.assertEqual(info.parsed_addresses(), ["2001:db8::1"])
        self.pub.zc.async_unregister_service.assert_awaited_once()

    def test_validate(self):
        for bad in [
            {"target": "ip", "address": v}
            for v in ("0.0.0.0", "ff02::1", "::1", "127.0.0.1", "bad")
        ] + [
            {"target": "dns", "hostname": "foo..test"},
            {"target": "entity"},
            {"condition": "state"},
            {"condition": "template"},
            {"templates": {"key": "x"}, "properties": {"KEY": "y"}},
        ]:
            with self.assertRaises(ValueError):
                definition({**BASE, **bad})


class TestDNS(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.notify = Mock()
        self.cache = DNSCache(Mock(spec=["cancel"]), self.notify, {})
        self.addAsyncCleanup(self.cache.close)

    def test_intervals(self):
        for ttl, expected in [
            (5, 900),
            (0, 900),
            (None, 1800),
            (86400, 86400),
            (172800, 172800),
        ]:
            self.assertEqual(self.cache.delay(Answer(["192.0.2.1"], ttl, 0)), expected)
        self.cache.configure({"minimum": 1, "fallback": 2, "retry": 3})
        self.assertEqual(self.cache.delay(Answer([], None, 0)), 180)
        self.assertEqual(self.cache.delay(Answer(["192.0.2.1"], None, 0)), 120)

    async def test_search_domains(self):
        resolver = AsyncMock()
        resolver.getaddrinfo.return_value = SimpleNamespace(
            nodes=[
                SimpleNamespace(addr=(ip, 0), ttl=86400)
                for ip in (b"192.0.2.1", b"2001:db8::1")
            ],
            cnames=[SimpleNamespace(ttl=7200)],
        )
        self.assertEqual(
            await lookup(resolver, "printer"), (["192.0.2.1", "2001:db8::1"], 7200)
        )
        resolver.getaddrinfo.assert_awaited_once_with("printer")
        resolver.query_dns.assert_not_called()
        for name in ("printer.test", "printer.test."):
            record = definition({**BASE, "target": "dns", "hostname": name.upper()})
            self.assertEqual(record["hostname"], name)

    async def test_families(self):
        resolver = Mock(spec=["query"])
        resolver.query = AsyncMock(
            side_effect=[[SimpleNamespace(host="192.0.2.1", ttl=60)], OSError()]
        )
        self.assertEqual(await lookup(resolver, "nas.test."), (["192.0.2.1"], 60))
        self.assertEqual(
            {call.args[0] for call in resolver.query.await_args_list}, {"nas.test."}
        )
        new = AsyncMock()
        new.query_dns.side_effect = [
            SimpleNamespace(
                answer=[SimpleNamespace(data=SimpleNamespace(addr=ip), ttl=ttl)]
            )
            for ip, ttl in [("192.0.2.2", 3600), ("2001:db8::1", 1800)]
        ]
        self.assertEqual(
            await lookup(new, "nas.test."), (["192.0.2.2", "2001:db8::1"], 1800)
        )

    async def test_sharing_manual_and_cleanup(self):
        records = {
            k: definition(
                {
                    **BASE,
                    "id": k,
                    "target": "dns",
                    "hostname": "NAS.test.",
                    "auto_refresh": k != "m",
                }
            )
            for k in "abm"
        }
        status = dict.fromkeys(records, ("published", None))
        with patch(
            "resolver.lookup", side_effect=[(["192.0.2.1"], 86400), (["192.0.2.2"], 60)]
        ) as query:
            for record in records.values():
                await self.cache.resolve(record, False)
            self.cache.reconcile(records, status)
            query.assert_awaited_once()
            self.assertEqual(list(self.cache.timers), ["nas.test."])
            timer = self.cache.timers["nas.test."]
            await self.cache.resolve(records["a"], True)
            self.notify.assert_called_once_with("b")
            self.assertTrue(timer.cancelled())
            self.assertEqual(
                await self.cache.resolve(records["m"], False), ["192.0.2.1"]
            )
            self.cache.reconcile({}, {})
            self.assertFalse(
                self.cache.timers or self.cache.manual or self.cache.answers
            )


class TestTxt(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.saved = []
        self.pub = Publisher(AsyncMock(), ["192.0.2.1"], self.saved.append)

    async def test_wire_bytes(self):
        props = {
            "ID": "Grüße 😀",
            " ID": "大小写",
            "ID ": "é",
            "I D": "e\u0301",
            " ": "a=b",
            "longer-than-nine": "/Docs/",
        }
        await self.pub.change("publish", {**BASE, "properties": props})
        expected = [f"{k}={v}".encode() for k, v in props.items()]
        self.assertEqual(
            self.pub.active["demo"].text,
            b"".join(bytes([len(item)]) + item for item in expected),
        )
        self.assertEqual(self.saved[0]["demo"]["properties"], props)

    def test_key_rules(self):
        for key in ("", "İ", "ı", "ä", "😀", "bad=key", "\t", "\x1f", "\x7f"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                definition({**BASE, "properties": {key: "ok"}})
        for extra in (
            {"properties": {"ID": "1", "id": "2"}},
            {"templates": {"id": "2"}},
            {"templates": {"ID": "2"}},
        ):
            with self.assertRaises(ValueError):
                definition({**BASE, "properties": {"ID": "1"}, **extra})

    async def test_utf8_boundary_and_failed_update(self):
        # The key and separator consume two bytes, leaving 253 for the value.
        good = "😀" * 63 + "a"
        await self.pub.change("publish", {**BASE, "properties": {"k": good}})
        self.assertEqual(self.pub.active["demo"].text[0], 255)
        with self.assertRaisesRegex(ValueError, "255"):
            await self.pub.change(
                "update", {"id": "demo", "properties": {"k": "😀" * 63 + "ä"}}
            )
        self.assertEqual(self.pub.active["demo"].properties[b"k"], good.encode())
        self.assertEqual(len(self.saved), 1)

    async def test_silent_opt_in(self):
        value = "😀" * 70
        with self.assertNoLogs("publisher"):
            await self.pub.change(
                "publish",
                {
                    **BASE,
                    "properties": {"Title": value, "artist": value},
                    "truncation": {"title": "ellipsis", "ARTIST": "truncate"},
                },
            )
            info = self.pub.active["demo"]
            self.assertEqual(info.properties[b"Title"].decode(), "😀" * 61 + "…")
            self.assertEqual(info.properties[b"artist"].decode(), "😀" * 62)
            self.assertEqual(self.saved[-1]["demo"]["properties"]["Title"], value)
            meta = self.pub.txt["demo"]["truncated_keys"]["Title"]
            self.assertEqual(
                meta,
                {"mode": "ellipsis", "original_bytes": 286, "published_bytes": 253},
            )
            await self.pub.change(
                "update",
                {"id": "demo", "properties": {"Title": "short", "artist": "ok"}},
            )
            self.assertFalse(self.pub.txt["demo"]["truncated_keys"])
        with (
            self.assertLogs("publisher", level="ERROR") as logged,
            self.assertRaises(ValueError),
        ):
            await self.pub.change(
                "update",
                {"id": "demo", "properties": {"Title": value}, "truncation": {}},
            )
        self.assertIn("286 bytes", logged.output[0])
        self.assertNotIn("😀", logged.output[0])
        self.assertEqual(self.pub.active["demo"].properties[b"Title"], b"short")

    async def test_aggregate_threshold(self):
        # Each encoded entry occupies exactly 240 bytes including its length.
        props = {str(i): "x" * 237 for i in range(5)}
        with self.assertNoLogs("publisher"):
            await self.pub.change("publish", {**BASE, "properties": props})
        self.assertEqual(len(self.pub.active["demo"].text), 1200)
        with self.assertLogs("publisher", level="WARNING") as logged:
            for n in (238, 239, 237, 238):
                await self.pub.change(
                    "update", {"id": "demo", "properties": {"0": "x" * n}}
                )
        self.assertEqual(len(logged.output), 2)
        self.assertIn("1201 bytes", logged.output[0])
        self.assertNotIn("xxxx", logged.output[0])
        self.assertEqual(self.pub.status["demo"][0], "published")

    async def test_repeated_dynamic_failure(self):
        await self.pub.change("publish", BASE)
        runtime = self.pub.runtime = Mock()
        runtime.evaluate = AsyncMock(return_value=(["192.0.2.1"], {"k": "secret" * 50}))
        with self.assertLogs("publisher", level="INFO") as logs:
            for _ in range(2):
                await self.pub.change("evaluate", {"id": "demo"})
            runtime.evaluate.return_value = (["192.0.2.1"], {"k": "short"})
            await self.pub.change("evaluate", {"id": "demo"})
        self.assertEqual([r.levelname for r in logs.records], ["ERROR", "INFO"])
        self.assertNotIn("secret", str(logs.output))
        self.assertEqual(self.pub.status["demo"][0], "published")

    def test_bad_rules(self):
        for rules in (
            {"k": "invalid"},
            {"K": "none", "k": "truncate"},
            {"other": "truncate"},
        ):
            with self.assertRaises(ValueError):
                definition({**BASE, "properties": {"k": "v"}, "truncation": rules})

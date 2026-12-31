"""One cache and one deadline per DNS target, independent of mDNS publication."""

import asyncio
import inspect
import time
from dataclasses import dataclass

# UI values are minutes. A valid long DNS TTL is never capped.
DEFAULTS = {"minimum": 15, "fallback": 30, "retry": 15}


async def lookup(resolver, hostname):
    """Support the aiodns 3 and 4 APIs shipped by Home Assistant."""

    async def query(kind):
        if hasattr(resolver, "query_dns"):
            result = await resolver.query_dns(hostname, kind)
            return [
                (getattr(item.data, "addr", None), item.ttl) for item in result.answer
            ]
        result = await resolver.query(hostname, kind)
        return [(item.host, item.ttl) for item in result]

    if not hostname.endswith("."):
        # Resolve both families together so search candidates cannot be
        # combined into a single service from two different hostnames.
        try:
            result = await resolver.getaddrinfo(hostname)
        except Exception as err:
            # aiodns is provided by HA. Keep the network-free unit tests
            # independent of it while propagating unexpected programming errors.
            from aiodns.error import DNSError

            if not isinstance(err, DNSError):
                raise
            return [], None
        ips = {node.addr[0].decode("ascii") for node in result.nodes}
        ttls = [
            item.ttl
            for item in (*result.nodes, *result.cnames)
            if isinstance(item.ttl, int) and item.ttl >= 0
        ]
        return sorted(ips), min(ttls, default=None)

    # Many local hosts have only one family. A missing AAAA must not
    # discard a successful A answer, or vice versa.
    answers = await asyncio.gather(query("A"), query("AAAA"), return_exceptions=True)
    records = [
        pair for answer in answers if isinstance(answer, list) for pair in answer
    ]
    ips = sorted({ip for ip, _ in records if ip})
    ttls = [ttl for _, ttl in records if isinstance(ttl, int) and ttl >= 0]
    return ips, min(ttls, default=None)


@dataclass
class Answer:
    addresses: list
    ttl: int | None
    received: float


class DNSCache:
    def __init__(self, resolver, notify, options):
        self.resolver = resolver
        self.notify = notify
        self.options = {**DEFAULTS, **options}
        self.answers = {}
        self.timers = {}
        self.users = {}
        self.manual = {}

    def delay(self, answer):
        if not answer.addresses:
            return self.options["retry"] * 60
        ttl = answer.ttl if answer.ttl is not None else self.options["fallback"] * 60
        return max(self.options["minimum"] * 60, ttl)

    def schedule(self, name):
        if timer := self.timers.pop(name, None):
            timer.cancel()
        if name in self.users and (answer := self.answers.get(name)):
            remaining = answer.received + self.delay(answer) - time.monotonic()
            self.timers[name] = asyncio.get_running_loop().call_later(
                max(0, remaining), self.expire, name
            )

    def expire(self, name):
        self.timers.pop(name, None)
        self.answers.pop(name, None)
        for key in self.users.get(name, ()):
            self.notify(key)

    async def resolve(self, record, force):
        # Publisher serializes evaluations. The first caller after expiry
        # fills the cache before any other service can initiate a lookup.
        name, key = record["hostname"], record["id"]
        manual = not record["auto_refresh"]
        if manual and not force and key in self.manual and self.manual[key][0] == name:
            return self.manual[key][1]
        answer = self.answers.get(name)
        if force or not answer:
            try:
                async with asyncio.timeout(10):
                    addresses, ttl = await lookup(self.resolver, name)
            except TimeoutError:
                addresses, ttl = [], None
            previous = answer
            answer = self.answers[name] = Answer(addresses, ttl, time.monotonic())
            self.schedule(name)
            if previous and previous.addresses != addresses:
                for other in self.users.get(name, set()) - {key}:
                    self.notify(other)
        if manual:
            # Manual records keep their own last result across other users' refreshes.
            self.manual[key] = (name, answer.addresses)
        return answer.addresses

    def reconcile(self, records, status):
        users = {}
        for key, record in records.items():
            if record["target"] != "dns" or status[key][0] in ("disabled", "waiting"):
                self.manual.pop(key, None)
                continue
            if record["auto_refresh"]:
                self.manual.pop(key, None)
                users.setdefault(record["hostname"], set()).add(key)
        self.users = users
        for key in self.manual.keys() - records.keys():
            del self.manual[key]
        for name in (self.answers.keys() | self.timers.keys()) - users.keys():
            self.answers.pop(name, None)
            self.schedule(name)
        for name in users.keys() - self.timers.keys():
            self.schedule(name)

    def configure(self, options):
        self.options = {**DEFAULTS, **options}
        for name in self.users:
            self.schedule(name)

    async def close(self):
        for timer in self.timers.values():
            timer.cancel()
        self.timers.clear()
        self.answers.clear()
        self.manual.clear()
        self.users.clear()
        if self.resolver is None:
            return
        if hasattr(self.resolver, "close"):
            result = self.resolver.close()
            if inspect.isawaitable(result):
                await result
        else:
            self.resolver.cancel()

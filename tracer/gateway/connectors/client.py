import json
import random
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from tracer.common.timeutil import utcnow
from tracer.common.transport import public_tls
from tracer.gateway.connectors.credentials import Credentials
from tracer.gateway.connectors.faults import (
    BudgetSpent,
    DeadlinePassed,
    Denied,
    LimitReached,
    Malformed,
    NotVisible,
    Offline,
    QuotaReached,
    Refused,
    SourceFault,
)
from tracer.gateway.connectors.registry import Source

READING_POSTS = frozenset({"/v2/entries:list"})
TRANSIENT = frozenset({408, 500, 502, 503, 504})
QUOTA_REASONS = ("ratelimit", "rate limit", "quotaexceeded", "quota exceeded", "resource_exhausted", "abuse")
BACKOFF_S = 0.5
LONGEST_WAIT_S = 20.0


@dataclass(frozen=True)
class Operation:
    name: str
    path: str
    method: str = "GET"
    accept: str = "application/json"

    def __post_init__(self) -> None:
        if self.method != "GET" and (self.method != "POST" or self.path not in READING_POSTS):
            raise ValueError(f"{self.name} is not a read operation")


@dataclass(frozen=True)
class Reply:
    data: Any
    text: str
    headers: httpx.Headers
    observed_at: datetime


class Breaker:
    def __init__(
        self, threshold: int = 3, cool_s: float = 60, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.threshold = threshold
        self.cool_s = cool_s
        self.clock = clock
        self.failures = 0
        self.opened_at: float | None = None
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            if self.opened_at is None:
                return True
            if self.clock() - self.opened_at < self.cool_s:
                return False
            self.opened_at = self.clock()
            return True

    def record(self, answered: bool) -> None:
        with self.lock:
            if answered:
                self.failures, self.opened_at = 0, None
                return
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = self.clock()


@dataclass
class Spent:
    requests: int = 0
    retries: int = 0
    bytes: int = 0


@dataclass
class Session:
    deadline: float
    stop: threading.Event = field(default_factory=threading.Event)
    clock: Callable[[], float] = time.monotonic
    wait: Callable[[float], bool] | None = None
    jitter: Callable[[], float] = random.random

    def left(self) -> float:
        return self.deadline - self.clock()

    def check(self) -> None:
        if self.stop.is_set():
            raise DeadlinePassed("the collection was cancelled")
        if self.left() <= 0:
            raise DeadlinePassed("the time allowed for this source ran out")

    def pause(self, seconds: float) -> None:
        if seconds >= self.left():
            raise DeadlinePassed("the source asked for a wait longer than the time left")
        if (self.wait or self.stop.wait)(seconds):
            raise DeadlinePassed("the collection was cancelled")


def number(value: str | None) -> float | None:
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def asked_wait(headers: httpx.Headers, now: datetime) -> float | None:
    said = headers.get("retry-after")
    if (seconds := number(said)) is not None:
        return max(0.0, seconds)
    if said:
        try:
            when = parsedate_to_datetime(said)
        except ValueError:
            return None
        return max(0.0, ((when if when.tzinfo else when.replace(tzinfo=UTC)) - now).total_seconds())
    if number(headers.get("x-ratelimit-remaining")) == 0:
        reset = number(headers.get("x-ratelimit-reset"))
        if reset is not None:
            return max(0.0, reset - now.timestamp())
    return None


def remaining(headers: httpx.Headers) -> float | None:
    names = ("x-ratelimit-remaining", "ratelimit-remaining")
    return next((found for n in names if (found := number(headers.get(n))) is not None), None)


def over_quota(status: int, headers: httpx.Headers, body: str) -> bool:
    if status == 429:
        return True
    if status != 403:
        return False
    return (
        remaining(headers) == 0
        or "retry-after" in headers
        or any(reason in body[:4000].lower() for reason in QUOTA_REASONS)
    )


class ReadOnlyClient:
    def __init__(
        self,
        source: Source,
        session: Session,
        breaker: Breaker | None = None,
        transport: httpx.BaseTransport | None = None,
        proxy: str = "",
        authority: Path | None = None,
    ) -> None:
        self.source = source
        self.session = session
        self.breaker = breaker or Breaker()
        self.spent = Spent()
        self.quota_low = False
        self.http = httpx.Client(
            transport=transport,
            proxy=(proxy or None) if transport is None else None,
            verify=public_tls(authority),
            trust_env=False,
            follow_redirects=False,
            timeout=source.limits.request_timeout_s,
            headers={"User-Agent": "tracer-gateway"},
        )
        self.credentials = Credentials(source, self.http)

    def close(self) -> None:
        self.http.close()

    def read(
        self,
        operation: Operation,
        place: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Reply:
        segments = {k: quote(str(v), safe="") for k, v in (place or {}).items()}
        if any(v in {"", ".", ".."} for v in segments.values()):
            raise Malformed(f"{operation.name}: a part of its address is empty")
        url = httpx.URL(self.source.base_url + operation.path.format(**segments))
        if url.scheme != "https" or url.netloc.decode() != self.source.host:
            raise Refused(f"{operation.name}: the address left the approved host")
        tries = 0
        while True:
            self.check_budget()
            try:
                reply = self.attempt(operation, url, params, body)
            except SourceFault as fault:
                waits = fault.wait_s or 0.0
                if fault.passing and tries < self.source.limits.retries and waits <= LONGEST_WAIT_S:
                    tries += 1
                    self.spent.retries += 1
                    backoff = min(LONGEST_WAIT_S, BACKOFF_S * 2**tries) * self.session.jitter()
                    self.session.pause(max(waits, backoff))
                    continue
                if fault.passing:
                    self.breaker.record(False)
                raise
            self.breaker.record(True)
            return reply

    def check_budget(self) -> None:
        self.session.check()
        limits = self.source.limits
        if self.quota_low:
            raise QuotaReached(f"fewer than {limits.quota_reserve} requests are left in its quota")
        if self.spent.requests >= limits.requests:
            raise BudgetSpent(f"the limit of {limits.requests} requests was reached")
        if self.spent.bytes >= limits.total_bytes:
            raise BudgetSpent(f"the limit of {limits.total_bytes} bytes was reached")
        if not self.breaker.allow():
            raise Offline("it failed repeatedly, so reads are paused for a short time")

    def attempt(
        self,
        operation: Operation,
        url: httpx.URL,
        params: dict[str, Any] | None,
        body: dict[str, Any] | None,
    ) -> Reply:
        headers = self.credentials.headers()
        self.spent.requests += 1
        timeout = max(0.1, min(self.source.limits.request_timeout_s, self.session.left()))
        try:
            with self.http.stream(
                operation.method,
                url,
                params=params,
                json=body,
                headers={**headers, "Accept": operation.accept},
                timeout=timeout,
            ) as answer:
                return self.judge(operation, answer, self.body(answer, operation))
        except httpx.TimeoutException as error:
            raise Offline(f"{operation.name} did not answer in time", passing=True) from error
        except httpx.HTTPError as error:
            raise Offline(
                f"{operation.name} could not be reached ({type(error).__name__})", passing=True
            ) from error

    def body(self, answer: httpx.Response, operation: Operation) -> bytes:
        found = bytearray()
        for block in answer.iter_bytes():
            found += block
            self.spent.bytes += len(block)
            if len(found) > self.source.limits.response_bytes:
                raise LimitReached(
                    f"{operation.name} answered with more than {self.source.limits.response_bytes} bytes"
                )
            self.session.check()
        return bytes(found)

    def judge(self, operation: Operation, answer: httpx.Response, raw: bytes) -> Reply:
        status, headers, now = answer.status_code, answer.headers, utcnow()
        if answer.is_success:
            left = remaining(headers)
            self.quota_low = left is not None and left < self.source.limits.quota_reserve
            return self.understood(operation, raw, headers, now)
        if over_quota(status, headers, raw.decode("utf-8", "replace")):
            raise QuotaReached(
                f"{operation.name}: the request quota of this source is used up",
                passing=True,
                wait_s=asked_wait(headers, now),
            )
        if status in TRANSIENT:
            raise Offline(
                f"{operation.name} answered {status}", passing=True, wait_s=asked_wait(headers, now)
            )
        if status == 401:
            raise Refused(f"{operation.name}: the credential was refused")
        if status == 403:
            raise Denied(f"{operation.name}: this identity may not read it")
        if status in {404, 410}:
            raise NotVisible(f"{operation.name}: not found, or not visible to this identity")
        if 300 <= status < 400:
            raise Denied(f"{operation.name}: it redirected to another address, which is not followed")
        raise Malformed(f"{operation.name} answered {status}")

    @staticmethod
    def understood(operation: Operation, raw: bytes, headers: httpx.Headers, now: datetime) -> Reply:
        try:
            text = raw.decode("utf-8")
            data = json.loads(text) if operation.accept == "application/json" else None
        except UnicodeDecodeError as error:
            raise Malformed(f"{operation.name} did not answer with text") from error
        except ValueError as error:
            raise Malformed(f"{operation.name} did not answer with JSON") from error
        return Reply(data, text, headers, now)

    def pages(
        self,
        operation: Operation,
        following: Callable[[Reply, dict[str, Any]], dict[str, Any] | None],
        place: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Iterator[Reply]:
        current = dict((body if operation.method == "POST" else params) or {})
        seen: set[str] = set()
        for _ in range(self.source.limits.pages):
            mark = json.dumps(current, sort_keys=True, default=str)
            if mark in seen:
                raise Malformed(f"{operation.name} repeated the same page")
            seen.add(mark)
            sent = {"body": current} if operation.method == "POST" else {"params": current}
            reply = self.read(operation, place, **sent)
            yield reply
            change = following(reply, current)
            if change is None:
                return
            current = {**current, **change}
        raise LimitReached(f"{operation.name}: the limit of {self.source.limits.pages} pages was reached")

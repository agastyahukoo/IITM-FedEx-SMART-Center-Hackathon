"""Which hosts Tracer may reach, as one allowlist an administrator controls.

Everything outside this computer is refused unless it is a built-in connection that is switched on, or a
domain on this list. A domain is an exact host (`gpu.example.com`) or everything below one (`*.example.com`).
"""

import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from sqlalchemy import Engine, text

from tracer.common.settings import Settings

Place = Literal["here", "network", "internet"]
LABEL = re.compile(r"(?!-)[a-z0-9_-]{1,63}(?<!-)")
PRIVATE_ENDINGS = (".local", ".lan", ".internal", ".home.arpa", ".svc", ".cluster.local", ".test")
MOST_DOMAINS = 200


class NotADomain(ValueError):
    """The text is not a host, or it would allow far more than one organisation."""


class HostRefused(Exception):
    """The host is not on the allowlist, or may never be reached."""


def literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


def never(host: str) -> bool:
    """Link-local addresses serve cloud credentials, so no list entry can open them."""
    address = literal(host)
    if address is None:
        return host in {"metadata.google.internal", "metadata"}
    mapped = getattr(address, "ipv4_mapped", None) or address
    if mapped.is_loopback:
        return False
    return bool(mapped.is_link_local or mapped.is_multicast or mapped.is_unspecified or mapped.is_reserved)


def normal_domain(written: str) -> str:
    """Accept what people paste, such as a whole address, and keep only the host."""
    held = written.strip().lower()
    if "://" in held:
        held = urlsplit(held).hostname or ""
    held = held.split("/")[0].rstrip(".")
    wildcard = held.startswith("*.")
    host = held[2:] if wildcard else held
    if address := literal(host):
        if wildcard or never(host):
            raise NotADomain("This address cannot be allowed.")
        return str(address)
    host = re.sub(r":\d{1,5}$", "", host)
    try:
        host = host.encode("idna").decode() if not host.isascii() else host
    except UnicodeError as error:
        raise NotADomain("That does not look like a domain, such as example.com.") from error
    labels = host.split(".")
    if not host or len(host) > 253 or not all(LABEL.fullmatch(label) for label in labels):
        raise NotADomain("That does not look like a domain, such as example.com.")
    if never(host):
        raise NotADomain("This address cannot be allowed.")
    if wildcard and len(labels) < 2:
        raise NotADomain("A wildcard needs a whole domain behind it, such as *.example.com.")
    if labels[-1].isdigit():
        raise NotADomain("That does not look like a domain, such as example.com.")
    return f"*.{host}" if wildcard else host


def matches(host: str, domain: str) -> bool:
    held = host.strip("[]").lower().rstrip(".")
    if domain.startswith("*."):
        return held.endswith(domain[1:]) and held != domain[2:]
    return held == domain


def place_of(host: str) -> Place:
    held = host.strip("[]").lower().rstrip(".")
    address = literal(held)
    if address is not None:
        return "here" if address.is_loopback else "network" if address.is_private else "internet"
    if held == "localhost" or held.endswith(".localhost"):
        return "here"
    return "network" if "." not in held or held.endswith(PRIVATE_ENDINGS) else "internet"


@dataclass(frozen=True)
class Domain:
    domain: str
    note: str
    added_by: str
    added_at: datetime | None
    fixed: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "note": self.note,
            "added_by": self.added_by,
            "added_at": self.added_at.isoformat() if self.added_at else None,
            "fixed": self.fixed,
        }


class DomainStore:
    """The allowlist: entries from the configuration are fixed, the others are added in Settings."""

    def __init__(self, engine: Engine, settings: Settings) -> None:
        self.engine = engine
        self.settings = settings

    def listing(self) -> list[Domain]:
        fixed = [
            Domain(normal_domain(d), "Set in the configuration", "configuration", None, True)
            for d in self.settings.egress.fixed
        ]
        if not self.settings.egress.editable:
            return fixed
        with self.engine.connect() as connection:
            rows = connection.execute(
                text("select domain, note, added_by, added_at from allowed_domains order by domain")
            ).all()
        held = {d.domain for d in fixed}
        return fixed + [Domain(*row) for row in rows if row[0] not in held]

    def allows(self, host: str) -> bool:
        return not never(host) and any(matches(host, d.domain) for d in self.listing())

    def require(self, host: str) -> None:
        """Refuse a host outside this computer that nobody allowed."""
        place = place_of(host)
        if never(host):
            raise HostRefused(f"{host} can never be reached from Tracer.")
        if place == "here":
            return
        if place == "internet" and self.settings.offline:
            raise HostRefused("This system is in offline mode, so every outside connection is off.")
        if not self.allows(host):
            raise HostRefused(f"{host} is not an allowed domain. Add it in Settings under Network access.")

    def add(self, written: str, note: str, user: str) -> str:
        if not self.settings.egress.editable:
            raise HostRefused("The allowed domains are fixed by this system's configuration.")
        domain = normal_domain(written)
        if len(self.listing()) >= MOST_DOMAINS:
            raise NotADomain(f"The list holds at most {MOST_DOMAINS} domains. Use a wildcard instead.")
        with self.engine.begin() as connection:
            added = connection.execute(
                text(
                    "insert into allowed_domains (domain, note, added_by) values (:d, :n, :u)"
                    " on conflict (domain) do nothing"
                ),
                {"d": domain, "n": note.strip()[:200], "u": user},
            ).rowcount
            if added:
                self.record(connection, f"allowed {domain}", user)
        return domain

    def remove(self, domain: str, user: str) -> bool:
        with self.engine.begin() as connection:
            gone = connection.execute(
                text("delete from allowed_domains where domain = :d"), {"d": domain}
            ).rowcount
            if gone:
                self.record(connection, f"stopped allowing {domain}", user)
        return bool(gone)

    @staticmethod
    def record(connection: Any, action: str, user: str) -> None:
        connection.execute(
            text("insert into connection_events (connection_id, action, actor) values ('network', :a, :u)"),
            {"a": action, "u": user},
        )

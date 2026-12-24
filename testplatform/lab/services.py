import csv
import json
import random
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

PAGES = 4
Row = dict[str, Any]


@dataclass
class Behaviour:
    rename: dict[str, str] = field(default_factory=dict)
    as_text: set[str] = field(default_factory=set)
    empty: set[str] = field(default_factory=set)
    fail_first: int = 0
    down: bool = False
    expired_key: str | None = None
    allowed: int | None = None
    pages_served: int = PAGES
    repeat: int = 1


class Service:
    def __init__(self, name: str, feed: str, seed: int) -> None:
        self.name, self.feed, self.seed = name, feed, seed
        self.behaviour = Behaviour()
        self.calls = 0

    def rows(self, batch: str) -> list[Row]:
        rng = random.Random(f"{self.seed}:{self.feed}:{batch}")
        parcels = [f"P{n:05d}" for n in range(400 + rng.randrange(-8, 9))]
        if self.feed == "bookings":
            return [
                {
                    "parcel_id": p,
                    "customer_ref": f"C{rng.randrange(90):03d}",
                    "weight_g": rng.randrange(80, 24000),
                    "service_level": rng.choice(["express", "standard", "economy"]),
                }
                for p in parcels
            ]
        return [
            {
                "scan_id": f"S{n:06d}",
                "parcel_id": parcels[n % len(parcels)],
                "depot": f"D{rng.randrange(12):02d}",
                "route_code": f"R{rng.randrange(24):02d}",
                "scanned_at": f"{batch[:11]}{rng.randrange(24):02d}:{rng.randrange(60):02d}:00Z",
            }
            for n in range(1200 + rng.randrange(-20, 21))
        ]

    def shaped(self, row: Row) -> Row:
        b = self.behaviour
        made = {}
        for name, value in row.items():
            if name in b.as_text:
                value = f"{value / 1000:.2f} kg"
            made[b.rename.get(name, name)] = None if name in b.empty else value
        return made

    def answer(self, batch: str, page: int) -> tuple[int, Any]:
        self.calls += 1
        b = self.behaviour
        if b.expired_key:
            return 401, {"error": f"API key {b.expired_key} has expired"}
        if b.down:
            return 503, {"error": "Service Unavailable"}
        if b.fail_first > 0:
            b.fail_first -= 1
            return 503, {"error": "Service Unavailable"}
        if b.allowed is not None and self.calls > b.allowed:
            return 429, {"error": f"Too Many Requests: limit of {b.allowed} requests for this period reached"}
        rows = self.rows(batch)
        found = [self.shaped(r) for i, r in enumerate(rows) if i % PAGES == page and page < b.pages_served]
        return 200, {"rows": found * b.repeat, "pages": PAGES}


class Host:
    def __init__(self, services: dict[str, Service]) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parts = urlparse(self.path)
                query = parse_qs(parts.query)
                service = services[parts.path.strip("/")]
                status, body = service.answer(query["batch"][0], int(query["page"][0]))
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format: str, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)

    def __enter__(self) -> "Host":
        self.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.server.shutdown()
        self.server.server_close()


def drop_vehicles(folder: Path, batch: str, seed: int) -> Path:
    rng = random.Random(f"{seed}:vehicles:{batch}")
    path = folder / batch.replace(":", "") / "vehicles.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["route_code", "vehicle", "capacity"])
        for n in range(24):
            writer.writerow([f"R{n:02d}", f"V{rng.randrange(400):03d}", rng.randrange(40, 160)])
    return path

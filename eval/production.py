import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

from eval.inprocess import ROOT
from eval.net_probe import expectations
from eval.run_bundle import login
from eval.stack import send, wait_package
from tools.production_init import certificate
from tools.send_alert import headers

COMPOSE_FILE = ROOT / "compose.production.yaml"
SIGN_ON_FILE = ROOT / "compose.production.sso.yaml"
PROJECT, OTHER = "zephyr-prod", "nimbus-prod"
HARDENED = ("postgres", "gateway", "worker", "api", "ingress", "identity-proxy")
RUNNING = (*HARDENED, "identity-provider")
IDENTITY, CLIENT, SUBJECT = "identity.test", "tracer-rehearsal", "person-1"
ISSUER = f"https://{IDENTITY}"
STAND_IN = """
services:
  api:
    environment:
      TRACER_OIDC__AUTHORITY: /run/secrets/authority
  identity-provider:
    image: ${{TRACER_IMAGE}}
    user: "10001:10001"
    group_add: ["${{SECRETS_GID}}"]
    command: ["python", "/stand-in.py", "{issuer}", "{client}", "{subject}", "/keys/identity.crt", "/keys/identity.key"]
    volumes:
      - {script}:/stand-in.py:ro
      - {keys}:/keys:ro
    ports: ["127.0.0.1:{port}:443"]
    networks:
      egress:
        aliases: ["{host}"]
"""
ALERT = json.loads((ROOT / "eval/live_example/alert.json").read_text())
DECISIONS: dict[str, dict[str, str]] = {
    "approve": {},
    "reject": {"reason": "The owner prefers another change."},
    "request_more": {"question": "Did an earlier batch carry the same column?"},
}


class Failed(RuntimeError):
    pass


def expect(condition: object, told: str) -> None:
    if not condition:
        raise Failed(told)


def tree_digest(folder: Path) -> str:
    held = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        held.update(str(path.relative_to(folder)).encode() + path.read_bytes())
    return held.hexdigest()


class Deployment:
    def __init__(self, name: str, root: Path, port: int) -> None:
        self.name, self.root, self.port = name, root, port
        self.address = f"https://localhost:{port}/api/v1"

    def run(self, *arguments: str, feed: str | None = None, check: bool = True) -> str:
        done = subprocess.run(
            ["docker", *arguments], cwd=ROOT, input=feed, capture_output=True, text=True, timeout=600
        )
        if check and done.returncode != 0:
            raise Failed(f"docker {' '.join(arguments[-6:])}: {(done.stderr or done.stdout).strip()[-900:]}")
        return done.stdout if check else done.stdout + done.stderr

    def compose(self, *arguments: str, feed: str | None = None, check: bool = True) -> str:
        return self.run(
            *("compose", "-p", self.name, "--env-file", str(self.root / "production.env")),
            *(
                "-f",
                str(COMPOSE_FILE),
                "-f",
                str(SIGN_ON_FILE),
                "-f",
                str(self.root / "stand-in.yaml"),
                *arguments,
            ),
            feed=feed,
            check=check,
        )

    def operate(self, *arguments: str) -> Any:
        told = self.compose("run", "--rm", "-T", "operations", "python", "-m", *arguments)
        return json.loads(told)

    def client(self) -> httpx.Client:
        trusted = ssl.create_default_context(cafile=str(self.root / "secrets/authority.crt"))
        return httpx.Client(base_url=self.address, verify=trusted, timeout=30, trust_env=False)

    def sign_on(self, client: httpx.Client) -> dict[str, str]:
        sent = client.get("/auth/sso/start")
        expect(sent.status_code in (302, 303, 307), f"single sign-on did not start: {sent.status_code}")
        asked = httpx.URL(sent.headers["location"])
        expect(asked.host == IDENTITY, f"sign-in was sent to {asked.host}")
        answered = client.get(
            asked.copy_with(host="127.0.0.1", port=self.port + 1),
            headers={"Host": IDENTITY},
            extensions={"sni_hostname": IDENTITY},
        )
        client.get(answered.headers["location"])
        session = client.get("/auth/me").raise_for_status().json()
        return {"X-CSRF-Token": session["csrf_token"]}

    def secret(self, name: str) -> str:
        return (self.root / "secrets" / name).read_text().strip()

    def sign_in(self, client: httpx.Client) -> dict[str, str]:
        user, password = self.secret("first_admin").split(":", 1)
        return login(client, user, password)

    def serve(self) -> None:
        self.compose("up", "-d", "--wait", "--wait-timeout", "240", *RUNNING, "--scale", "worker=2")

    def clear_backups(self) -> None:
        clear = "import pathlib, shutil; [shutil.rmtree(p) for p in pathlib.Path('/backups').iterdir()]"
        self.compose("run", "--rm", "-T", "--no-deps", "operations", "python", "-c", clear, check=False)

    def remove(self) -> None:
        self.compose("down", "--volumes", "--remove-orphans", check=False)


def settings_file(root: Path, port: int, release: str) -> None:
    subprocess.run(
        [sys.executable, str(ROOT / "tools/production_init.py"), str(root), "--host", "localhost"]
        + ["--port", str(port), "--release", release],
        check=True,
        capture_output=True,
    )
    path = root / "production.env"
    (root / "secrets/oidc_client_secret").write_text(secrets.token_urlsafe(32))
    (root / "identity.txt").write_text(f"^{re.escape(IDENTITY)}$\n")
    (root / "keys").mkdir()
    shutil.copy(root / "secrets/authority.crt", root / "keys")
    certificate(root / "keys", "identity", [IDENTITY], root / "authority")
    (root / "keys/identity.key").chmod(0o640)
    values = {
        "STORAGE_ENCRYPTION": "managed",
        "MODEL_ENABLED": "false",
        "OIDC_ISSUER": ISSUER,
        "OIDC_CLIENT_ID": CLIENT,
        "IDENTITY_ALLOWLIST": str(root / "identity.txt"),
    }
    (root / "stand-in.yaml").write_text(
        STAND_IN.format(
            issuer=ISSUER,
            client=CLIENT,
            subject=SUBJECT,
            host=IDENTITY,
            port=port + 1,
            script=ROOT / "eval/identity_stand_in.py",
            keys=root / "keys",
        )
    )
    kept = [line for line in path.read_text().splitlines() if line.split("=")[0] not in values]
    kept += [f"{name}={value}" for name, value in values.items()]
    path.write_text("\n".join([*kept, f"ALERT_PROJECT={PROJECT}", "BIND=127.0.0.1"]) + "\n")


def install(at: Deployment) -> dict[str, Any]:
    shutil.copytree(ROOT / "eval/cases/golden_documented", at.root / "sources" / PROJECT)
    (at.root / "sources" / PROJECT / "manifest.json").unlink()
    mapping = {
        "accounts": {
            "rehearsal-reviewer": {"issuer": ISSUER, "subject": SUBJECT},
            "other-owner": {"issuer": ISSUER, "subject": "person-2"},
        },
        "organizations": [
            {
                "key": "rehearsal",
                "name": "Rehearsal",
                "projects": [
                    {
                        "key": PROJECT,
                        "name": PROJECT,
                        "members": {"rehearsal-reviewer": "owner"},
                        "intake_digest": hashlib.sha256(at.secret("webhook_secret").encode()).hexdigest(),
                    },
                    {"key": OTHER, "name": OTHER, "members": {"other-owner": "owner"}},
                ],
            }
        ],
    }
    (at.root / "access/access.json").write_text(json.dumps(mapping))
    at.compose("up", "-d", "--wait", "postgres")
    at.compose("run", "--rm", "-T", "migrate")
    refused = at.compose("run", "--rm", "-T", "--no-deps", "api", check=False)
    expect(
        "project access is not enforced" in refused, f"the API must ask for an access map: {refused[-900:]}"
    )
    applied = at.operate("tracer.db.tenant_access", "/access/access.json", "--apply")
    at.serve()
    return {"access": applied, "refused_without_access_map": True}


def hardened(at: Deployment) -> dict[str, Any]:
    published, users = {}, {}
    for service in HARDENED:
        container = at.compose("ps", "-q", service).split()[0]
        [seen] = json.loads(at.run("inspect", container))
        host = seen["HostConfig"]
        expect(host["ReadonlyRootfs"], f"{service} can write to its image")
        expect(host["CapDrop"] == ["ALL"] and not host["CapAdd"], f"{service} keeps capabilities")
        expect("no-new-privileges:true" in host["SecurityOpt"], f"{service} may gain privileges")
        expect("@sha256:" in seen["Config"]["Image"] or "tracer" in seen["Config"]["Image"], service)
        users[service] = at.run("exec", container, "id", "-u").strip()
        expect(users[service] != "0", f"{service} runs as root")
        if ports := [p for p, bound in seen["NetworkSettings"]["Ports"].items() if bound]:
            published[service] = ports
        exposed = [value for value in seen["Config"]["Env"] if "PASSWORD=" in value or "SECRET=" in value]
        expect(not exposed, f"{service} holds a secret in its environment")
    expect(set(published) == {"ingress"}, f"only the ingress may publish a port: {published}")
    return {"users": users, "published": published}


def isolated(at: Deployment) -> dict[str, Any]:
    plan = expectations(yaml.safe_load(COMPOSE_FILE.read_text()))
    probe = (ROOT / "eval/net_probe.py").read_text()
    told = {}
    for service in ("api", "gateway", "worker"):
        checks = [c for c in plan[service] if c[2] is False or c[0] in RUNNING]
        told[service] = at.compose(
            "exec", "-T", service, "python", "-", service, json.dumps({service: checks}), feed=probe
        ).strip()
        routes = at.compose("exec", "-T", service, "cat", "/proc/net/route").splitlines()[1:]
        expect(not [r for r in routes if r.split()[1] == "00000000"], f"{service} has a route outside")
    plain = "import psycopg, sys; from pathlib import Path; u = Path('/run/secrets/migrator_url').read_text().strip()\n"
    plain += "psycopg.connect(u.replace('+psycopg', '').split('?')[0] + '?sslmode=disable')"
    refused = at.compose("run", "--rm", "-T", "operations", "python", "-c", plain, check=False)
    expect("no pg_hba.conf entry" in refused, "the database must refuse a connection without TLS")
    return told | {"database_without_tls": "refused"}


def investigate(at: Deployment, client: httpx.Client, name: str) -> dict[str, Any]:
    alert = ALERT | {"source_event_id": name}
    return wait_package(client, send(client, at.secret("webhook_secret"), alert), 180)


def drill_down(client: httpx.Client, held: dict[str, Any]) -> dict[str, int]:
    package, incident = held["package"], held["incident"]
    revision, run = package["identity"]["revision"], package["identity"]["run_id"]
    records = package["evidence"]["records"]
    expect(package["diagnosis"]["cause_grade"] == "High" and records, "the diagnosis is not established")
    for record in records:
        opened = client.get(f"/incidents/{incident}/evidence/{record['evidence_id']}").raise_for_status()
        expect(opened.json()["evidence_id"] == record["evidence_id"], "another record was opened")
    page = client.get(f"/incidents/{incident}/packages/{revision}/report.html").raise_for_status().text
    expect(all(f'id="{r["evidence_id"]}"' in page for r in records), "the report omits a record")
    steps = client.get(f"/runs/{run}/trace").raise_for_status().text.splitlines()
    return {"records_opened": len(records), "trace_steps": len(steps)}


def decide(client: httpx.Client, csrf: dict[str, str], held: dict[str, Any], decision: str) -> dict[str, Any]:
    package, incident = held["package"], held["incident"]
    revision = package["identity"]["revision"]
    body = {
        "fingerprint": package["fingerprint"],
        "expected_revision": revision,
        "idempotency_key": f"rehearsal-{decision}-{incident}",
        "decision": decision,
        **DECISIONS[decision],
    }
    url = f"/incidents/{incident}/packages/{revision}/review"
    expect(client.post(url, json=body).status_code == 403, "a decision without the CSRF token was taken")
    answer = client.post(url, json=body, headers=csrf).raise_for_status().json()
    told = {"outcome": answer["outcome"]}
    if decision == "request_more":
        deadline = time.monotonic() + 180
        while client.get(f"/incidents/{incident}").json()["current_revision"] == revision:
            expect(time.monotonic() < deadline, "the follow-up run did not finish")
            time.sleep(1)
        after = client.get(f"/incidents/{incident}/packages/{revision}").json()
        expect(after["fingerprint"] == package["fingerprint"], "the earlier revision changed")
        told["follow_up_revision"] = client.get(f"/incidents/{incident}").json()["current_revision"]
    return told


def work(at: Deployment, keep: dict[str, Any]) -> dict[str, Any]:
    before = tree_digest(at.root / "sources")
    told: dict[str, Any] = {}
    with at.client() as client:
        expect(client.get("/incidents").status_code == 401, "incidents are readable without signing in")
        expect(client.get("/metrics").status_code == 404, "metrics are reachable from outside")
        expect(at.sign_in(client), "the local administrator cannot sign in")
        expect(client.get("/incidents").json() == [], "an administrator sees a project without membership")
        client.cookies.clear()
        csrf = at.sign_on(client)
        for decision in DECISIONS:
            held = investigate(at, client, f"rehearsal-{decision}")
            told[decision] = drill_down(client, held) | decide(client, csrf, held, decision)
            keep[held["incident"]] = held["package"]["fingerprint"]
        other = json.dumps(ALERT | {"project": OTHER, "source_event_id": "other"})
        crossed = client.post(
            "/alerts", content=other, headers=headers(at.secret("webhook_secret"), other.encode())
        )
        expect(crossed.status_code == 404, "an alert for another project was accepted")
    expect(tree_digest(at.root / "sources") == before, "the investigated source changed")
    return told | {"source_unchanged": True, "other_project_refused": True}


def back_up(at: Deployment) -> dict[str, Any]:
    made = at.operate("tools.backup", "create", "/backups", "--release", "rehearsal")
    checked = at.operate("tools.backup", "check", made["backup"])
    return {"backup": made["backup"], "rows": made["rows"], "schema_revision": checked["schema_revision"]}


def bring_back(at: Deployment, backup: str, keep: dict[str, Any]) -> dict[str, Any]:
    at.compose("up", "-d", "--wait", "postgres")
    restored = at.operate("tools.backup", "restore", backup)
    at.compose("run", "--rm", "-T", "migrate")
    applied = at.operate("tracer.ops.retention", "apply", "--actor", "rehearsal")
    at.serve()
    with at.client() as client:
        csrf = at.sign_on(client)
        listed = {row["incident_id"]: row["review_status"] for row in client.get("/incidents").json()}
        expect(set(listed) == set(keep), "the restored incidents differ")
        for incident, fingerprint in keep.items():
            package = client.get(f"/incidents/{incident}/packages/1").raise_for_status().json()
            expect(package["fingerprint"] == fingerprint, f"{incident} changed in the restore")
            cited = package["evidence"]["records"][0]["evidence_id"]
            client.get(f"/incidents/{incident}/evidence/{cited}").raise_for_status()
        held = investigate(at, client, "after-restore")
        told = drill_down(client, held) | decide(client, csrf, held, "approve")
        told |= {"disabled_account": disable(at, client)}
    return {
        "rows": restored["rows"],
        "snapshots": restored["snapshots"],
        "retention": applied,
        "decisions": sorted(listed.values()),
        "new_investigation": told,
    }


def disable(at: Deployment, client: httpx.Client) -> str:
    headers = {"Authorization": f"Bearer {at.secret('scim_token')}", "Content-Type": "application/scim+json"}
    users = f"https://localhost:{at.port}/scim/v2/Users"
    found = client.get(users, params={"filter": f'externalId eq "{SUBJECT}"'}, headers=headers)
    [account] = found.raise_for_status().json()["Resources"]
    change = {
        "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
        "Operations": [{"op": "replace", "path": "active", "value": False}],
    }
    client.patch(f"{users}/{account['id']}", json=change, headers=headers).raise_for_status()
    expect(client.get("/incidents").status_code == 401, "a disabled account kept its session")
    return "session ended"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Install compose.production.yaml with throwaway secrets and volumes, investigate, decide,"
        " back up, restore into an empty deployment and go on. Runs without the AI model."
    )
    parser.add_argument("--release", default="release", help="tag of the images that were built")
    parser.add_argument("--port", type=int, default=8444)
    parser.add_argument("--output", type=Path, help="write the observed steps to this file")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("interrupted"))
    steps: list[dict[str, Any]] = []
    keep: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="tracer-rehearsal-") as folder:
        root = Path(folder) / "deployment"
        settings_file(root, args.port, args.release)
        os.chmod(folder, 0o755)
        for name in (".", "secrets", "sources", "access", "backups", "keys"):
            (root / name).chmod(0o770)
        first, second = (Deployment(f"tracer-rehearsal-{os.getpid()}-{n}", root, args.port) for n in "ab")

        def step(name: str, act: Callable[[], dict[str, Any]]) -> dict[str, Any]:
            began = time.monotonic()
            try:
                told, passed = act(), True
            except (Failed, httpx.HTTPError, TimeoutError, RuntimeError, subprocess.SubprocessError) as error:
                told, passed = {"error": f"{type(error).__name__}: {error}"}, False
            steps.append(
                {"step": name, "passed": passed, "seconds": round(time.monotonic() - began, 1), **told}
            )
            print(f"{'ok  ' if passed else 'FAIL'} {name} ({steps[-1]['seconds']} s)", flush=True)
            if not passed:
                raise SystemExit(json.dumps(steps[-1], indent=2))
            return told

        try:
            step("clean install", lambda: install(first))
            step("container hardening", lambda: hardened(first))
            step("network isolation", lambda: isolated(first))
            step("authenticated investigations and decisions", lambda: work(first, keep))
            made = step("backup", lambda: back_up(first))
            step("removal of the first deployment", lambda: first.remove() or {})
            step("restore into an empty deployment", lambda: bring_back(second, made["backup"], keep))
        finally:
            for at in (first, second):
                if steps and not steps[-1]["passed"]:
                    print(at.compose("logs", "--no-color", "--tail", "15", check=False)[-6000:])
            second.clear_backups()
            for at in (first, second):
                at.remove()
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                seen = {"observed_at": datetime.now(UTC).isoformat(timespec="seconds"), "steps": steps}
                args.output.write_text(json.dumps(seen, indent=2) + "\n")


if __name__ == "__main__":
    main()

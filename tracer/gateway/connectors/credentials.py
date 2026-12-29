import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from joserfc import jwt
from joserfc.jwk import RSAKey

from tracer.gateway.connectors.faults import Malformed, Offline, Refused
from tracer.gateway.connectors.registry import (
    Basic,
    ClientCredentials,
    GitHubApp,
    GoogleServiceAccount,
    Login,
    Source,
    StaticToken,
)

GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_SCOPES = {
    "bigquery": "https://www.googleapis.com/auth/cloud-platform.read-only",
    "cloud_logging": "https://www.googleapis.com/auth/logging.read",
}
CLIENT_TOKEN_PATHS = {"databricks": "/oidc/v1/token", "servicenow": "/oauth_token.do"}
CLIENT_SCOPES = {"databricks": "all-apis"}
LOGIN_PATHS = {"airflow": "/auth/token"}
TOKEN_FORMS: dict[str, tuple[str, str]] = {
    "dbt": ("Authorization", "Token {}"),
    "gitlab": ("PRIVATE-TOKEN", "{}"),
    "pagerduty": ("Authorization", "Token token={}"),
}
ACCEPTED: dict[str, tuple[type[Any], ...]] = {
    "airflow": (StaticToken, Basic, Login),
    "bigquery": (GoogleServiceAccount, StaticToken),
    "cloud_logging": (GoogleServiceAccount, StaticToken),
    "databricks": (ClientCredentials, StaticToken),
    "dbt": (StaticToken,),
    "github": (GitHubApp, StaticToken),
    "gitlab": (StaticToken,),
    "jira": (Basic, StaticToken),
    "pagerduty": (StaticToken,),
    "servicenow": (ClientCredentials, Basic, StaticToken),
    "snowflake": (StaticToken,),
}
GITHUB_READS = {"contents": "read", "deployments": "read", "metadata": "read"}
MAX_TOKEN_REPLY = 65536


def read_secret(path: Path) -> str:
    try:
        found = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as error:
        raise Refused(f"its credential file could not be read ({type(error).__name__})") from error
    if not found:
        raise Refused("its credential file is empty")
    return found


def token_hosts(source: Source) -> set[str]:
    if isinstance(source.credential, GoogleServiceAccount):
        return {"oauth2.googleapis.com"}
    return {source.host}


class Credentials:
    def __init__(self, source: Source, http: httpx.Client, clock: Callable[[], float] = time.time) -> None:
        self.source = source
        self.http = http
        self.clock = clock
        self.held: tuple[httpx.Headers, float] | None = None

    def headers(self) -> httpx.Headers:
        if self.held is None or self.held[1] <= self.clock():
            self.held = self.issue()
        return self.held[0]

    def issue(self) -> tuple[httpx.Headers, float]:
        held, provider = self.source.credential, self.source.provider
        forever = float("inf")
        if isinstance(held, StaticToken):
            name, form = TOKEN_FORMS.get(provider, ("Authorization", "Bearer {}"))
            return self.safe({name: form.format(read_secret(held.file))}), forever
        if isinstance(held, Basic):
            built = httpx.BasicAuth(held.username, read_secret(held.file))
            request = next(built.auth_flow(httpx.Request("GET", self.source.base_url)))
            return httpx.Headers({"Authorization": request.headers["Authorization"]}), forever
        if isinstance(held, Login):
            reply = self.exchange(
                self.source.base_url + LOGIN_PATHS[provider],
                json_body={"username": held.username, "password": read_secret(held.file)},
            )
        elif isinstance(held, ClientCredentials):
            scope = held.scope or CLIENT_SCOPES.get(provider, "")
            reply = self.exchange(
                self.source.base_url + CLIENT_TOKEN_PATHS[provider],
                form={
                    "grant_type": "client_credentials",
                    "client_id": held.client_id,
                    "client_secret": read_secret(held.file),
                    **({"scope": scope} if scope else {}),
                },
            )
        elif isinstance(held, GoogleServiceAccount):
            reply = self.google(held)
        else:
            reply = self.github(held)
        token = reply.get("access_token") or reply.get("token")
        if not isinstance(token, str) or not token:
            raise Malformed("the sign-in reply holds no access token")
        lasting = reply.get("expires_in")
        seconds = float(lasting) if isinstance(lasting, int | float) else 600.0
        return self.safe({"Authorization": f"Bearer {token}"}), self.clock() + max(30.0, seconds - 60)

    @staticmethod
    def safe(values: dict[str, str]) -> httpx.Headers:
        try:
            for value in values.values():
                value.encode("ascii")
                if any(ord(c) < 32 for c in value):
                    raise ValueError
            return httpx.Headers(values)
        except (UnicodeEncodeError, ValueError) as error:
            raise Refused("its credential holds characters that a header cannot carry") from error

    def google(self, held: GoogleServiceAccount) -> dict[str, Any]:
        try:
            key = json.loads(read_secret(held.file))
            account, private = str(key["client_email"]), str(key["private_key"])
            now = int(self.clock())
            claims = {
                "iss": account,
                "scope": GOOGLE_SCOPES[self.source.provider],
                "aud": GOOGLE_TOKEN,
                "iat": now,
                "exp": now + 3600,
            }
            signed = jwt.encode({"alg": "RS256", "typ": "JWT"}, claims, RSAKey.import_key(private))
        except (ValueError, KeyError, TypeError) as error:
            raise Refused("its service account key could not be read") from error
        return self.exchange(
            GOOGLE_TOKEN,
            form={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": signed},
        )

    def github(self, held: GitHubApp) -> dict[str, Any]:
        private = read_secret(held.file)
        try:
            now = int(self.clock())
            claims = {"iss": held.app_id, "iat": now - 60, "exp": now + 540}
            signed = jwt.encode({"alg": "RS256", "typ": "JWT"}, claims, RSAKey.import_key(private))
        except (ValueError, TypeError) as error:
            raise Refused("its app key could not be read") from error
        repositories = [str(name).split("/")[-1] for name in self.source.resources.get("repositories", [])]
        return self.exchange(
            f"{self.source.base_url}/app/installations/{held.installation_id}/access_tokens",
            json_body={"permissions": GITHUB_READS, "repositories": repositories},
            headers={"Authorization": f"Bearer {signed}", "Accept": "application/vnd.github+json"},
        )

    def exchange(
        self,
        url: str,
        form: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        if httpx.URL(url).netloc.decode() not in token_hosts(self.source):
            raise Refused("its sign-in address is not an approved host")
        try:
            reply = self.http.post(url, data=form, json=json_body, headers=headers)
        except httpx.HTTPError as error:
            raise Offline(
                f"its sign-in service did not answer ({type(error).__name__})", passing=True
            ) from error
        if reply.status_code >= 500:
            raise Offline(f"its sign-in service answered {reply.status_code}", passing=True)
        if not reply.is_success:
            raise Refused(f"its credential was refused ({reply.status_code})")
        if len(reply.content) > MAX_TOKEN_REPLY:
            raise Malformed("the sign-in reply is too large")
        try:
            found = reply.json()
        except ValueError as error:
            raise Malformed("the sign-in reply is not JSON") from error
        if not isinstance(found, dict):
            raise Malformed("the sign-in reply is not an object")
        return found

import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx2
from authlib.common.errors import AuthlibBaseError
from authlib.common.security import generate_token
from authlib.integrations.httpx_client import OAuth2Client
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

from tracer.common.settings import OidcConfig
from tracer.common.transport import public_tls

METADATA_S = 3600.0
KEY_REFRESH_S = 60.0
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
ENDPOINTS = ("authorization_endpoint", "token_endpoint", "jwks_uri")


class ProviderUnavailable(Exception):
    pass


class SignInRejected(Exception):
    pass


@dataclass(frozen=True)
class Challenge:
    url: str
    state: str
    nonce: str
    code_verifier: str


def secure_address(url: Any, issuer: str) -> bool:
    if not isinstance(url, str):
        return False
    parts, home = urlsplit(url), urlsplit(issuer)
    if parts.username or parts.password or not parts.hostname:
        return False
    return parts.scheme == "https" or (
        parts.scheme == "http" == home.scheme and parts.hostname in LOOPBACK and home.hostname in LOOPBACK
    )


class OidcClient:
    def __init__(
        self,
        config: OidcConfig,
        redirect_uri: str,
        transport: httpx2.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.redirect_uri = redirect_uri
        self.transport = transport
        self.clock = clock
        self.lock = threading.Lock()
        self.metadata_at = self.keys_at = float("-inf")
        self.known: dict[str, Any] = {}
        self.keys: KeySet | None = None

    def options(self) -> dict[str, Any]:
        return {
            "timeout": self.config.timeout_s,
            "follow_redirects": False,
            "trust_env": False,
            "proxy": self.config.proxy or None,
            "transport": self.transport,
            "verify": public_tls(self.config.authority),
        }

    def fetch(self, url: str) -> dict[str, Any]:
        try:
            with httpx2.Client(**self.options()) as client:
                response = client.get(url, headers={"Accept": "application/json"})
                response.raise_for_status()
                data = response.json()
        except (httpx2.HTTPError, ValueError) as error:
            raise ProviderUnavailable("the identity provider did not answer") from error
        if not isinstance(data, dict):
            raise ProviderUnavailable("the identity provider sent an unreadable answer")
        return data

    def metadata(self) -> dict[str, Any]:
        with self.lock:
            if self.clock() - self.metadata_at < METADATA_S:
                return self.known
            data = self.fetch(f"{self.config.issuer.rstrip('/')}/.well-known/openid-configuration")
            if data.get("issuer") != self.config.issuer:
                raise ProviderUnavailable("the identity provider names a different issuer")
            if not all(secure_address(data.get(name), self.config.issuer) for name in ENDPOINTS):
                raise ProviderUnavailable("the identity provider lists an endpoint without secure transport")
            self.known, self.metadata_at = data, self.clock()
            return data

    def key_set(self, refresh: bool = False) -> KeySet:
        address = self.metadata()["jwks_uri"]
        with self.lock:
            age = self.clock() - self.keys_at
            if self.keys is None or age > METADATA_S or (refresh and age > KEY_REFRESH_S):
                try:
                    self.keys = KeySet.import_key_set(self.fetch(address))  # type: ignore[arg-type]
                except (JoseError, ValueError, KeyError, TypeError) as error:
                    raise ProviderUnavailable("the identity provider keys are unreadable") from error
                self.keys_at = self.clock()
            return self.keys

    def client(self) -> OAuth2Client:
        return OAuth2Client(
            client_id=self.config.client_id,
            client_secret=self.config.client_secret.get_secret_value() or None,
            token_endpoint_auth_method="client_secret_basic"
            if self.config.client_secret.get_secret_value()
            else "none",
            scope=self.config.scopes,
            redirect_uri=self.redirect_uri,
            code_challenge_method="S256",
            **self.options(),
        )

    def begin(self) -> Challenge:
        nonce, verifier = secrets.token_urlsafe(24), generate_token(64)
        address = self.metadata()["authorization_endpoint"]
        with self.client() as client:
            url, state = client.create_authorization_url(
                address, state=secrets.token_urlsafe(24), code_verifier=verifier, nonce=nonce
            )
        return Challenge(url, state, nonce, verifier)

    def complete(
        self, code: str, nonce: str, code_verifier: str, issuer: str | None = None
    ) -> dict[str, Any]:
        metadata = self.metadata()
        if issuer != self.config.issuer and (
            issuer is not None or metadata.get("authorization_response_iss_parameter_supported")
        ):
            raise SignInRejected("the answer came from another issuer")
        try:
            with self.client() as client:
                token = client.fetch_token(metadata["token_endpoint"], code=code, code_verifier=code_verifier)
        except AuthlibBaseError as error:
            raise SignInRejected("the identity provider refused the sign-in code") from error
        except (httpx2.HTTPError, ValueError) as error:
            raise ProviderUnavailable("the identity provider did not answer") from error
        if not isinstance(token.get("id_token"), str):
            raise SignInRejected("the identity provider sent no identity token")
        return self.verified(token["id_token"], nonce)

    def decoded(self, token: str) -> dict[str, Any]:
        for refresh in (False, True):
            try:
                return dict(jwt.decode(token, self.key_set(refresh), self.config.algorithms).claims)
            except (JoseError, ValueError) as error:
                failure = error
        raise SignInRejected("the identity token signature could not be verified") from failure

    def verified(self, token: str, nonce: str) -> dict[str, Any]:
        claims = self.decoded(token)
        rules = jwt.JWTClaimsRegistry(
            now=lambda: int(self.clock()),
            leeway=self.config.leeway_s,
            iss={"essential": True, "value": self.config.issuer},
            aud={"essential": True, "value": self.config.client_id},
            nonce={"essential": True, "value": nonce},
            exp={"essential": True},
            iat={"essential": True},
            sub={"essential": True},
        )
        try:
            rules.validate(claims)
        except JoseError as error:
            raise SignInRejected("the identity token does not belong to this sign-in") from error
        audience = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
        party = claims.get("azp")
        if (len(audience) > 1 and party is None) or party not in (None, self.config.client_id):
            raise SignInRejected("the identity token was issued to another application")
        if not isinstance(claims["sub"], str) or not 0 < len(claims["sub"]) <= 255:
            raise SignInRejected("the identity token names no usable subject")
        return claims

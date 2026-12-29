import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from joserfc import jwt
from joserfc.jwk import RSAKey

ISSUER = "https://login.example.test/tenant"
CLIENT = "tracer-client"


@dataclass
class FakeProvider:
    key: RSAKey = field(default_factory=lambda: RSAKey.generate_key(2048, {"kid": "one", "use": "sig"}))
    claims: dict[str, Any] = field(default_factory=dict)
    codes: dict[str, dict[str, str]] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    published: list[RSAKey] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    down: bool = False
    algorithm: str = "RS256"

    def authorise(self, location: str, code: str = "good-code") -> dict[str, str]:
        asked = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
        assert asked["response_type"] == "code" and asked["code_challenge_method"] == "S256"
        assert asked["client_id"] == CLIENT
        self.codes[code] = asked
        return {"state": asked["state"], "code": code}

    def token(self, nonce: str) -> str:
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": CLIENT,
            "sub": "person-1",
            "nonce": nonce,
            "iat": now,
            "exp": now + 300,
        } | self.claims
        return jwt.encode(
            {"alg": self.algorithm, "kid": self.key.kid},
            {k: v for k, v in claims.items() if v is not None},
            self.key,
            algorithms=[self.algorithm],
        )

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.calls.append(request.url.path)
        if self.down:
            raise httpx2.ConnectError("down", request=request)
        base = {
            "issuer": ISSUER,
            "authorization_endpoint": f"{ISSUER}/authorize",
            "token_endpoint": f"{ISSUER}/token",
            "jwks_uri": f"{ISSUER}/keys",
        }
        if request.url.path.endswith("openid-configuration"):
            return httpx2.Response(200, json=base | self.metadata)
        if request.url.path.endswith("/keys"):
            keys = self.published or [self.key]
            return httpx2.Response(200, json={"keys": [k.as_dict(private=False) for k in keys]})
        sent = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        asked = self.codes.pop(sent.get("code", ""), None)
        if asked is None or create_s256_code_challenge(sent["code_verifier"]) != asked["code_challenge"]:
            return httpx2.Response(400, json={"error": "invalid_grant"})
        return httpx2.Response(
            200, json={"access_token": "a", "token_type": "Bearer", "id_token": self.token(asked["nonce"])}
        )

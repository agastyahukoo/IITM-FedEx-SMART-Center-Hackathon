import json
import ssl
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from authlib.oauth2.rfc7636 import create_s256_code_challenge
from joserfc import jwt
from joserfc.jwk import RSAKey

ISSUER, CLIENT, PERSON = sys.argv[1], sys.argv[2], sys.argv[3]
KEY = RSAKey.generate_key(2048, {"kid": "rehearsal", "use": "sig"})
CODES: dict[str, dict[str, str]] = {}


def fields(query: str) -> dict[str, str]:
    return {name: values[0] for name, values in parse_qs(query).items()}


class Handler(BaseHTTPRequestHandler):
    def reply(self, status: int, body: dict[str, Any] | None = None, location: str = "") -> None:
        data = json.dumps(body or {}).encode()
        self.send_response(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        asked = urlsplit(self.path)
        if asked.path == "/.well-known/openid-configuration":
            names = {"authorization": "authorize", "token": "token"}
            endpoints = {f"{name}_endpoint": f"{ISSUER}/{path}" for name, path in names.items()}
            self.reply(200, {"issuer": ISSUER, "jwks_uri": f"{ISSUER}/keys", **endpoints})
        elif asked.path == "/keys":
            self.reply(200, {"keys": [KEY.as_dict(private=False)]})
        elif asked.path == "/authorize":
            given = fields(asked.query)
            code = f"code-{len(CODES)}"
            CODES[code] = given
            told = urlencode({"code": code, "state": given["state"], "iss": ISSUER})
            self.reply(302, location=f"{given['redirect_uri']}?{told}")
        else:
            self.reply(404)

    def do_POST(self) -> None:
        sent = fields(self.rfile.read(int(self.headers["Content-Length"])).decode())
        given = CODES.pop(sent.get("code", ""), None)
        if given is None or create_s256_code_challenge(sent["code_verifier"]) != given["code_challenge"]:
            self.reply(400, {"error": "invalid_grant"})
            return
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": CLIENT, "sub": PERSON, "nonce": given["nonce"]}
        token = jwt.encode(
            {"alg": "RS256", "kid": KEY.kid},
            claims | {"iat": now, "exp": now + 300},
            KEY,
            algorithms=["RS256"],
        )
        self.reply(200, {"access_token": "unused", "token_type": "Bearer", "id_token": token})


if __name__ == "__main__":
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(sys.argv[4], sys.argv[5])
    server = ThreadingHTTPServer(("0.0.0.0", 443), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()

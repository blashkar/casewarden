"""Agent tokens: 60-second Ed25519 (EdDSA) JWTs naming the user a call acts for (docs/adr/0013-signed-agent-tokens.md).

The web server signs with a private key; the API and the MCP server verify with public keys only, so a service that
verifies cannot mint. Keys are JSON Web Keys (RFC 8037), each with a key id (`kid`, its RFC 7638 thumbprint). A
verifier holds the current public key and, during a rotation, the previous one.

`casewarden-agent-keys` makes a key pair as settings lines; see .env.example for rotation.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

AUDIENCE = "agent"
MAX_TTL = 60
ALGORITHM = "EdDSA"
MAX_VERIFY_KEYS = 2  # the current key and, while a rotation overlaps, the previous one


class TokenError(Exception):
    """A token that is not accepted; `code` is what the caller is told."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def thumbprint(x: str) -> str:
    """The RFC 7638 thumbprint of an Ed25519 public key: its key id."""
    canonical = json.dumps({"crv": "Ed25519", "kty": "OKP", "x": x}, separators=(",", ":"), sort_keys=True)
    return _b64(hashlib.sha256(canonical.encode()).digest())


def _ed25519(jwk: Mapping[str, Any]) -> str:
    """Checks a JWK is an Ed25519 key with a key id; returns its public part `x`."""
    if not isinstance(jwk, Mapping) or jwk.get("kty") != "OKP" or jwk.get("crv") != "Ed25519":
        raise ValueError("each key must be an Ed25519 JWK (kty OKP, crv Ed25519)")
    if not isinstance(jwk.get("x"), str) or len(_unb64(jwk["x"])) != 32:
        raise ValueError("a key has no valid public part (x)")
    if not isinstance(jwk.get("kid"), str) or not jwk["kid"]:
        raise ValueError("each key needs a key id (kid)")
    return str(jwk["x"])


@dataclass(frozen=True)
class SigningKey:
    """The web server's private key. In this service only tests and `casewarden-agent-keys` hold one."""

    kid: str
    private: Ed25519PrivateKey

    @classmethod
    def from_jwk(cls, jwk: Mapping[str, Any]) -> SigningKey:
        x = _ed25519(jwk)
        if not isinstance(jwk.get("d"), str):
            raise ValueError("a signing key needs its private part (d)")
        private = Ed25519PrivateKey.from_private_bytes(_unb64(jwk["d"]))
        if _b64(private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)) != x:
            raise ValueError("the private and public parts of the signing key do not match")
        return cls(str(jwk["kid"]), private)

    @classmethod
    def generate(cls) -> SigningKey:
        private = Ed25519PrivateKey.generate()
        x = _b64(private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
        return cls(thumbprint(x), private)

    def public_jwk(self) -> dict[str, str]:
        x = _b64(self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
        return {"kty": "OKP", "crv": "Ed25519", "x": x, "kid": self.kid, "alg": ALGORITHM, "use": "sig"}

    def jwk(self) -> dict[str, str]:
        d = _b64(self.private.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()))
        return {**self.public_jwk(), "d": d}


@dataclass(frozen=True)
class VerifyKeys:
    """The public keys a verifier accepts, by key id: the current one first, then at most the previous one."""

    keys: Mapping[str, Ed25519PublicKey]

    @classmethod
    def from_jwks(cls, jwks: Mapping[str, Any]) -> VerifyKeys:
        entries = jwks.get("keys") if isinstance(jwks, Mapping) else None
        if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_VERIFY_KEYS:
            raise ValueError(f'expected {{"keys": [...]}} with 1 to {MAX_VERIFY_KEYS} public keys')
        keys: dict[str, Ed25519PublicKey] = {}
        for jwk in entries:
            x = _ed25519(jwk)
            if "d" in jwk:
                raise ValueError("a verifier holds public keys only; remove the private part (d)")
            if jwk["kid"] in keys:
                raise ValueError("key ids must be unique")
            keys[str(jwk["kid"])] = Ed25519PublicKey.from_public_bytes(_unb64(x))
        return cls(keys)

    @classmethod
    def parse(cls, text: str) -> VerifyKeys:
        try:
            return cls.from_jwks(json.loads(text))
        except json.JSONDecodeError as e:
            raise ValueError("not JSON") from e


def sign(user_id: str, key: SigningKey, ttl: int = MAX_TTL, now: float | None = None) -> str:
    """A token for `user_id`, as the web server makes them (apps/web/lib/tokens.ts). For tests and tools."""
    now = time.time() if now is None else now
    claims = {"sub": str(user_id), "aud": AUDIENCE, "iat": int(now), "exp": int(now) + ttl}
    return jwt.encode(claims, key.private, algorithm=ALGORITHM, headers={"kid": key.kid})


def verify(token: str, keys: VerifyKeys) -> str:
    """The user id a token was signed for. EdDSA only, whatever the header claims (so no HS256, no "none"), by a
    key id this verifier holds, for exactly this audience, current, at most 60 seconds long, naming a UUID."""
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as e:
        raise TokenError("invalid_token") from e
    key = keys.keys.get(str(header.get("kid")))
    if header.get("alg") != ALGORITHM or key is None:
        raise TokenError("invalid_token")
    try:
        claims = jwt.decode(
            token, key, algorithms=[ALGORITHM], audience=AUDIENCE, options={"require": ["sub", "exp", "iat", "aud"]}
        )
    except jwt.PyJWTError as e:
        raise TokenError("invalid_token") from e
    if claims["aud"] != AUDIENCE:  # exactly the one audience the web server mints, never a list that includes it
        raise TokenError("invalid_token")
    if claims["exp"] - claims["iat"] > MAX_TTL:
        raise TokenError("token_lifetime_too_long")
    try:
        return str(UUID(claims["sub"]))
    except (ValueError, TypeError) as e:
        raise TokenError("invalid_subject") from e


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description="Make an agent-token key pair, printed as settings: CW_AGENT_SIGNING_KEY for the web server, "
        "CW_AGENT_VERIFY_KEYS for the API and MCP server."
    )
    ap.add_argument(
        "--keep-current",
        action="store_true",
        help="rotation: also accept the current public key (first in $CW_AGENT_VERIFY_KEYS) as the previous one",
    )
    ap.add_argument("--github-env", action="store_true", help="unquoted NAME=value lines, for $GITHUB_ENV")
    args = ap.parse_args(argv)
    key = SigningKey.generate()
    public = [key.public_jwk()]
    if args.keep_current:
        current = json.loads(os.environ["CW_AGENT_VERIFY_KEYS"])["keys"][0]
        VerifyKeys.from_jwks({"keys": [current]})
        public.append(current)
    lines = {
        "CW_AGENT_SIGNING_KEY": json.dumps(key.jwk(), separators=(",", ":")),
        "CW_AGENT_VERIFY_KEYS": json.dumps({"keys": public}, separators=(",", ":")),
    }
    for name, value in lines.items():
        print(f"{name}={value}" if args.github_env else f"{name}='{value}'")


if __name__ == "__main__":
    main()

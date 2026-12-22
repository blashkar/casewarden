"""Agent-token keys (docs/adr/0013): what a verifier may hold, rotation by key id, and the key-making command."""

from __future__ import annotations

import json

import pytest

from casewarden import tokens
from casewarden.config import settings
from casewarden.tokens import SigningKey, TokenError, VerifyKeys, sign, verify

USER = "11111111-2222-3333-4444-555555555555"


def keys(*signing: SigningKey) -> VerifyKeys:
    return VerifyKeys.from_jwks({"keys": [k.public_jwk() for k in signing]})


def test_a_key_id_is_the_public_keys_thumbprint():
    key = SigningKey.generate()
    assert key.kid == tokens.thumbprint(key.public_jwk()["x"]) and len(key.kid) == 43


def test_a_signing_key_round_trips_through_its_jwk_and_checks_its_halves_match():
    key = SigningKey.generate()
    assert SigningKey.from_jwk(key.jwk()).kid == key.kid
    mismatched = key.jwk() | {"x": SigningKey.generate().public_jwk()["x"]}
    with pytest.raises(ValueError, match="do not match"):
        SigningKey.from_jwk(mismatched)


@pytest.mark.parametrize(
    ("jwks", "message"),
    [
        ({"keys": [SigningKey.generate().jwk()]}, "public keys only"),
        ({"keys": []}, "1 to 2"),
        ({"keys": [SigningKey.generate().public_jwk() for _ in range(3)]}, "1 to 2"),
        ({"keys": [{"kty": "RSA", "n": "x", "e": "AQAB", "kid": "r"}]}, "Ed25519"),
        ({"keys": [SigningKey.generate().public_jwk() | {"kid": ""}]}, "key id"),
        ({"keys": [SigningKey.generate().public_jwk() | {"kid": "same"} for _ in range(2)]}, "unique"),
        ({"key": []}, "1 to 2"),
    ],
)
def test_a_verifier_refuses_keys_it_must_not_hold(jwks, message):
    with pytest.raises(ValueError, match=message):
        VerifyKeys.from_jwks(jwks)


def test_rotation_accepts_the_previous_key_only_while_it_is_listed():
    old, new = SigningKey.generate(), SigningKey.generate()
    during = keys(new, old)
    assert verify(sign(USER, old), during) == USER and verify(sign(USER, new), during) == USER
    with pytest.raises(TokenError):
        verify(sign(USER, old), keys(new))


def test_the_key_command_prints_a_pair_that_works_and_rotates(no_key_settings, capsys, monkeypatch):
    tokens.main([])
    first = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    signing = SigningKey.from_jwk(json.loads(first["CW_AGENT_SIGNING_KEY"].strip("'")))
    current = first["CW_AGENT_VERIFY_KEYS"].strip("'")
    assert verify(sign(USER, signing), VerifyKeys.parse(current)) == USER

    monkeypatch.setenv("CW_AGENT_VERIFY_KEYS", current)
    tokens.main(["--keep-current", "--github-env"])
    second = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    rotated = VerifyKeys.parse(second["CW_AGENT_VERIFY_KEYS"])
    assert list(rotated.keys)[1] == signing.kid and verify(sign(USER, signing), rotated) == USER


@pytest.fixture()
def no_key_settings(monkeypatch):
    for name in (
        "CW_AGENT_SIGNING_KEY",
        "CW_AGENT_SIGNING_KEY_FILE",
        "CW_AGENT_VERIFY_KEYS",
        "CW_AGENT_VERIFY_KEYS_FILE",
    ):
        monkeypatch.delenv(name, raising=False)


def test_a_service_that_verifies_refuses_to_start_holding_the_signing_key(no_key_settings, monkeypatch):
    key = SigningKey.generate()
    monkeypatch.setenv("CW_AGENT_VERIFY_KEYS", json.dumps({"keys": [key.public_jwk()]}))
    assert settings().agent_verify_keys.keys.keys() == {key.kid}
    monkeypatch.setenv("CW_AGENT_SIGNING_KEY", json.dumps(key.jwk()))
    with pytest.raises(SystemExit, match="must not hold the signing key"):
        _ = settings().agent_verify_keys


def test_verify_keys_can_come_from_a_mounted_file(no_key_settings, tmp_path, monkeypatch):
    key = SigningKey.generate()
    path = tmp_path / "verify-keys.json"
    path.write_text(json.dumps({"keys": [key.public_jwk()]}))
    monkeypatch.setenv("CW_AGENT_VERIFY_KEYS_FILE", str(path))
    assert settings().agent_verify_keys.keys.keys() == {key.kid}

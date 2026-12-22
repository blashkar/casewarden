"""One agent-token key pair for the tests: the web server's signing key, and the public keys the API and the MCP
server verify with (docs/adr/0013)."""

from casewarden.tokens import SigningKey, VerifyKeys

SIGNING = SigningKey.generate()
VERIFY = VerifyKeys.from_jwks({"keys": [SIGNING.public_jwk()]})

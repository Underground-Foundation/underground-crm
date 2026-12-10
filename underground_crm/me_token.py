"""
/api/me/ answers with a JSON Web Token, so that the React islands can keep the answer in browser
storage and check, each time they read it back, that it was signed by this server. They check it
with the public key, which is the same for every visitor, so it can be written into cached pages.

The token is signed with ES256, because a browser cannot verify a token signed with a shared
secret (such as simplejwt's HS256 tokens) without being given that secret.
"""

from datetime import (
    datetime,
    timedelta,
)
from functools import lru_cache
from typing import Any

import jwt
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from jwt.algorithms import ECAlgorithm

ALGORITHM = "ES256"

# This names the purpose of the key, so that no other use of SECRET_KEY derives the same key.
_DERIVATION_INFO = b"underground_crm.me_token"
_PRIVATE_KEY_LENGTH = 32


@lru_cache
def _derive_private_key(secret_key: str) -> ec.EllipticCurvePrivateKey:
    """
    The key pair is derived from SECRET_KEY, so that every worker process signs with the same key
    without another secret having to be provisioned. Changing SECRET_KEY changes the key pair, as
    it already logs everybody out.

    A P-256 private key is a number below the curve's order, which a random 32-byte number
    exceeds with a probability of about one in four billion. derive_private_key() refuses such a
    number, so a SECRET_KEY that produced one would need to be replaced.
    """
    derived = HKDF(
        algorithm=hashes.SHA256(), length=_PRIVATE_KEY_LENGTH, salt=None, info=_DERIVATION_INFO
    ).derive(secret_key.encode())
    return ec.derive_private_key(int.from_bytes(derived, "big"), ec.SECP256R1())


def get_public_jwk() -> str:
    """Return the public key that verifies these tokens, as a JSON Web Key."""
    return ECAlgorithm.to_jwk(_derive_private_key(settings.SECRET_KEY).public_key())


def make_me_token(claims: dict[str, Any], *, issued_at: datetime) -> str:
    """
    Sign these claims. The token expires when a session begun at the same time would, which is
    how long the islands keep it.
    """
    payload = {
        **claims,
        "iat": issued_at,
        "exp": issued_at + timedelta(seconds=settings.SESSION_COOKIE_AGE),
    }
    return jwt.encode(payload, _derive_private_key(settings.SECRET_KEY), algorithm=ALGORITHM)


def read_me_token(token: str) -> dict[str, Any]:
    """Return the claims of a token from make_me_token(), once its signature and expiry are checked."""
    return jwt.decode(
        token, _derive_private_key(settings.SECRET_KEY).public_key(), algorithms=[ALGORITHM]
    )

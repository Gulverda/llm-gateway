"""Key generation and hashing. Secrets are never stored, only their SHA-256 hash.

SHA-256 (not bcrypt) is fine here: keys are 256-bit random tokens, so there is
nothing to brute-force, and lookups must be fast on every request.
"""

import hashlib
import hmac
import secrets

CLIENT_KEY_PREFIX = "gw-"
ADMIN_TOKEN_PREFIX = "gwadm-"


def generate_secret(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(32)


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def display_prefix(secret: str) -> str:
    """The first characters of a key, safe to show in lists (e.g. "gw-AbC12x")."""
    return secret[:10]


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())

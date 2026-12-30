"""Google Authenticator codes for an enrolled account."""

import re
from base64 import b32decode, b32encode
from binascii import Error

from cryptography.hazmat.primitives.hashes import SHA1
from cryptography.hazmat.primitives.twofactor.totp import TOTP

PERIOD = 30


def normalize_otp_secret(value: str) -> str:
    if not isinstance(value, str) or not value.isascii() or len(value) > 512:
        return ""
    text = "".join(value.split()).upper()
    if not re.fullmatch(r"[A-Z2-7]+={0,6}", text):
        return ""
    secret = text.rstrip("=")
    padded = secret.ljust((len(secret) + 7) // 8 * 8, "=")
    if "=" in text and text != padded:
        return ""
    try:
        key = b32decode(padded)
    except Error:
        return ""
    if len(key) < 10 or b32encode(key) != padded.encode("ascii"):
        return ""
    return secret


def authenticator_code(secret: str, timestamp: float) -> str:
    key = b32decode(secret.ljust((len(secret) + 7) // 8 * 8, "="))
    # Existing Google enrollments can use a 10-byte key.
    totp = TOTP(key, 6, SHA1(), PERIOD, enforce_key_length=False)
    return totp.generate(timestamp).decode("ascii")

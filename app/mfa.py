import base64
import hmac
import secrets
from time import time
from urllib.parse import quote, urlencode

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.account_actions import account_key
from app.models import MfaCredential, User
from app.security import token_hash
from settings import Settings


def enroll(settings: Settings, user: User) -> tuple[bytes, str, str]:
    raw = secrets.token_bytes(20)
    nonce = secrets.token_bytes(12)
    encrypted = AESGCM(account_key(settings, "mfa-aes-gcm-v1")).encrypt(
        nonce, raw, user.account_uuid.bytes
    )
    secret = base64.b32encode(raw).decode()
    params = urlencode({"secret": secret, "issuer": "LifeFlow"})
    return (
        nonce + encrypted,
        secret,
        f"otpauth://totp/LifeFlow:{quote(user.email, safe='')}?{params}",
    )


def totp(secret: bytes, step: int) -> str:
    digest = hmac.digest(secret, step.to_bytes(8, "big"), "sha1")
    start = digest[-1] & 15
    value = int.from_bytes(digest[start : start + 4], "big") & 0x7FFFFFFF
    return f"{value % 1_000_000:06d}"


def accept_code(
    settings: Settings,
    user: User,
    credential: MfaCredential,
    code: str,
    *,
    recovery: bool,
) -> bool:
    if len(code) == 6 and code.isascii() and code.isdecimal():
        nonce, data = credential.secret[:12], credential.secret[12:]
        secret = AESGCM(account_key(settings, "mfa-aes-gcm-v1")).decrypt(
            nonce, data, user.account_uuid.bytes
        )
        step = int(time()) // 30
        for candidate in (step, step - 1, step + 1):
            if (
                credential.last_step is None or candidate > credential.last_step
            ) and hmac.compare_digest(code, totp(secret, candidate)):
                credential.last_step = candidate
                return True
    if recovery and len(code) == 24:
        digest = token_hash(code.casefold())
        remaining = [
            stored
            for stored in credential.recovery_hashes
            if not hmac.compare_digest(stored, digest)
        ]
        if len(remaining) < len(credential.recovery_hashes):
            credential.recovery_hashes = remaining
            return True
    return False


def require_second_factor(
    db: Session, settings: Settings, user: User, code: str
) -> None:
    credential = db.get(MfaCredential, user.id, with_for_update=True)
    if (
        credential is not None
        and credential.active
        and not accept_code(settings, user, credential, code, recovery=True)
    ):
        raise HTTPException(
            status_code=401, detail="Введите действительный код двухфакторной защиты"
        )


def recovery_codes(credential: MfaCredential) -> list[str]:
    codes = [secrets.token_hex(12) for _ in range(8)]
    credential.recovery_hashes = [token_hash(code) for code in codes]
    return codes

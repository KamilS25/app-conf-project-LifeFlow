import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from threading import BoundedSemaphore
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, Response, Security
from fastapi.security import APIKeyCookie
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.database import get_session
from app.models import AuthAttempt, LoginSession, User

SESSION_COOKIE = "lifeflow_session"
SECURE_SESSION_COOKIE = "__Host-lifeflow_session"
SESSION_AGE = timedelta(hours=12)
# Keep password verification memory bounded even under concurrent requests.
password_workers = BoundedSemaphore(4)
session_cookie = APIKeyCookie(name=SESSION_COOKIE, auto_error=False)
DatabaseSession = Annotated[Session, Depends(get_session, scope="function")]


def request_token(
    request: Request, fallback: Annotated[str | None, Security(session_cookie)]
) -> str | None:
    if request.app.state.secure_cookies:
        return request.cookies.get(SECURE_SESSION_COOKIE)
    return fallback


SessionToken = Annotated[str | None, Depends(request_token)]


def limit_auth_attempts(
    request: Request, db: Session, action: str, account: str | None = None
) -> None:
    source = request.client.host if request.client is not None else "unknown"
    now = datetime.now(UTC)
    expires = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    db.execute(delete(AuthAttempt).where(AuthAttempt.expires_at <= now))
    budgets = [(f"ip/{source}", 30 if action == "login" else 10)]
    if account is not None:
        budgets.append((f"account/{account}", 8 if action == "login" else 4))

    allowed = True
    for key, limit in budgets:
        bucket = token_hash(f"{action}/{key}/{expires.isoformat()}")
        result = db.scalar(
            insert(AuthAttempt)
            .values(key=bucket, count=1, expires_at=expires)
            .on_conflict_do_update(
                index_elements=[AuthAttempt.key],
                set_={"count": AuthAttempt.count + 1},
                where=AuthAttempt.count < limit,
            )
            .returning(AuthAttempt.count)
        )
        if result is None:
            allowed = False
            break
    db.commit()
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Слишком много попыток. Повторите через минуту.",
            headers={"Retry-After": str(max(1, int((expires - now).total_seconds())))},
        )


def derive_password(password: str, salt: bytes) -> bytes:
    if not password_workers.acquire(blocking=False):
        raise HTTPException(
            status_code=503,
            detail="Сервис входа занят. Повторите через несколько секунд.",
            headers={"Retry-After": "3"},
        )
    try:
        return hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=2**15,
            r=8,
            p=3,
            maxmem=64 * 1024**2,
            dklen=32,
        )
    finally:
        password_workers.release()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{derive_password(password, salt).hex()}"


def verify_password(password: str, password_hash: str | None) -> bool:
    salt = bytes(16)
    expected = bytes(32)
    if password_hash is not None:
        salt_hex, expected_hex = password_hash.split(":", maxsplit=1)
        salt, expected = bytes.fromhex(salt_hex), bytes.fromhex(expected_hex)

    # Derive a hash for unknown accounts as well, to keep the login flow comparable.
    matches = hmac.compare_digest(derive_password(password, salt), expected)
    return password_hash is not None and matches


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def browser_session_guard(token: str | None) -> str:
    return token_hash(f"browser-session/{token}")


def start_session(
    db: Session,
    user_id: int,
    previous_token: str | None,
    response: Response,
    secure: bool,
) -> None:
    now = datetime.now(UTC)
    db.execute(delete(LoginSession).where(LoginSession.expires_at <= now))
    revoke_session(db, previous_token)
    token = secrets.token_urlsafe(32)
    db.add(
        LoginSession(
            token_hash=token_hash(token), user_id=user_id, expires_at=now + SESSION_AGE
        )
    )
    db.commit()
    response.set_cookie(
        SECURE_SESSION_COOKIE if secure else SESSION_COOKIE,
        token,
        max_age=int(SESSION_AGE.total_seconds()),
        httponly=True,
        secure=secure,
        samesite="lax",
    )


def revoke_session(db: Session, token: str | None) -> None:
    if token:
        db.execute(
            delete(LoginSession).where(LoginSession.token_hash == token_hash(token))
        )


def revoke_all_sessions(db: Session, user_id: int) -> None:
    db.execute(delete(LoginSession).where(LoginSession.user_id == user_id))


def clear_session_cookie(request: Request, response: Response) -> None:
    secure = request.app.state.secure_cookies
    response.delete_cookie(
        SECURE_SESSION_COOKIE if secure else SESSION_COOKIE,
        httponly=True,
        secure=secure,
        samesite="lax",
    )


def require_session_guard(request: Request, token: str | None) -> None:
    guard = request.headers.get("X-LifeFlow-Session")
    if guard is not None and not hmac.compare_digest(
        guard.encode(), browser_session_guard(token).encode()
    ):
        raise HTTPException(status_code=401, detail="Аккаунт в браузере изменился")


def current_user(request: Request, db: DatabaseSession, token: SessionToken) -> User:
    if token:
        require_session_guard(request, token)
        user = db.scalar(
            select(User)
            .join(LoginSession, LoginSession.user_id == User.id)
            .where(
                LoginSession.token_hash == token_hash(token),
                LoginSession.expires_at > datetime.now(UTC),
            )
        )
        if user is not None and (
            not request.app.state.settings.confirm_email
            or user.email_verified_at is not None
            or (
                request.app.state.settings.app_env == "dev"
                and user.email.endswith("@lifeflow.invalid")
            )
        ):
            request.state.user_id = user.id
            return user

    raise HTTPException(status_code=401, detail="Войдите в аккаунт")


CurrentUser = Annotated[User, Depends(current_user)]


def require_request_header(
    request: Request,
    marker: Annotated[
        str | None,
        Header(
            alias="X-LifeFlow-Request",
            description="Для изменяющих запросов передавайте значение 1.",
            examples=["1"],
        ),
    ] = None,
) -> None:
    # Cross-site HTML forms cannot set this header. The app allows no CORS origins.
    if request.method not in {"GET", "HEAD", "OPTIONS"} and marker != "1":
        raise HTTPException(
            status_code=403, detail="Запрос требует заголовок X-LifeFlow-Request"
        )

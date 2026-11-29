import hmac
import logging
import re
import secrets
import smtplib
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from threading import Event, Thread
from time import monotonic
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import AccountAction, User
from settings import Settings

Purpose = Literal["signup", "verify_existing", "reset", "login"]
ACTION_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\.[0-9a-f]{64}")
logger = logging.getLogger(__name__)


def account_key(settings: Settings, purpose: str) -> bytes:
    if settings.account_key is None:
        raise HTTPException(status_code=503, detail="Эта функция временно недоступна")
    return hmac.digest(
        bytes.fromhex(settings.account_key.get_secret_value()),
        purpose.encode(),
        "sha256",
    )


def signed_token(settings: Settings, nonce: str, purpose: str) -> str:
    signature = hmac.digest(
        account_key(settings, "actions-v1"), f"{purpose}/{nonce}".encode(), "sha256"
    )
    return f"{nonce}.{signature.hex()}"


def issue_action(
    db: Session, user_id: int, purpose: Purpose, *, mail: bool
) -> AccountAction:
    now = datetime.now(UTC)
    previous = db.scalar(
        select(AccountAction).where(
            AccountAction.user_id == user_id, AccountAction.purpose == purpose
        )
    )
    # Reuse a link until it expires, and avoid resending it on each request.
    if mail and previous is not None and previous.expires_at > now:
        return previous
    if previous is not None:
        db.delete(previous)
        db.flush()
    lifetime = {"signup": 60, "verify_existing": 60, "reset": 20, "login": 5}
    action = AccountAction(
        nonce=secrets.token_urlsafe(32),
        user_id=user_id,
        purpose=purpose,
        expires_at=now + timedelta(minutes=lifetime[purpose]),
        deliver_at=now if mail else None,
    )
    db.add(action)
    return action


def action_account(
    db: Session, settings: Settings, token: str, purposes: tuple[Purpose, ...]
) -> tuple[User, AccountAction]:
    if ACTION_TOKEN.fullmatch(token):
        nonce = token.split(".", 1)[0]
        for purpose in purposes:
            if not hmac.compare_digest(token, signed_token(settings, nonce, purpose)):
                continue
            # All account mutations lock the user before locking related rows.
            user = db.scalar(
                select(User)
                .where(
                    User.id
                    == select(AccountAction.user_id)
                    .where(AccountAction.nonce == nonce)
                    .scalar_subquery()
                )
                .with_for_update()
            )
            action = db.get(AccountAction, nonce, with_for_update=True)
            if (
                user is not None
                and action is not None
                and (
                    action.user_id == user.id
                    and action.purpose == purpose
                    and action.expires_at > datetime.now(UTC)
                )
            ):
                return user, action
    raise HTTPException(
        status_code=400, detail="Срок действия ссылки истёк или она уже использована"
    )


def action_owner(
    db: Session, settings: Settings, token: str, purpose: Purpose
) -> str | None:
    if ACTION_TOKEN.fullmatch(token):
        nonce = token.split(".", 1)[0]
        if hmac.compare_digest(token, signed_token(settings, nonce, purpose)):
            user_id = db.scalar(
                select(AccountAction.user_id).where(AccountAction.nonce == nonce)
            )
            if user_id is not None:
                return str(user_id)
    return None


def send_message(settings: Settings, recipient: str, purpose: str, token: str) -> None:
    path = (
        "reset"
        if purpose == "reset"
        else "verify-existing"
        if purpose == "verify_existing"
        else "verify"
    )
    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = recipient
    message["Subject"] = "LifeFlow — подтверждение действия"
    message.set_content(
        f"Откройте ссылку, чтобы завершить действие в LifeFlow.\n\n"
        f"{settings.public_origin}/app#{path}/{token}\n\n"
        "Если вы не запрашивали это действие, письмо можно проигнорировать."
    )
    tls = ssl.create_default_context()
    connection = (
        smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=5, context=tls)
        if settings.smtp_port == 465
        else smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=5)
    )
    with connection as smtp:
        if settings.smtp_port != 465:
            smtp.starttls(context=tls)
        if settings.smtp_user and settings.smtp_password is not None:
            smtp.login(settings.smtp_user, settings.smtp_password.get_secret_value())
        smtp.send_message(message)


def deliver_one(engine: Engine, settings: Settings) -> bool:
    now = datetime.now(UTC)
    with Session(engine) as db, db.begin():
        row = db.execute(
            select(AccountAction, User.email)
            .join(User, User.id == AccountAction.user_id)
            .where(AccountAction.deliver_at <= now, AccountAction.expires_at > now)
            .order_by(AccountAction.deliver_at)
            .limit(1)
            .with_for_update(of=AccountAction, skip_locked=True)
        ).first()
        if row is None:
            return False
        action, recipient = row
        nonce, purpose = action.nonce, action.purpose
        action.deliver_at = now + timedelta(minutes=2)
    send_message(settings, recipient, purpose, signed_token(settings, nonce, purpose))
    with Session(engine) as db, db.begin():
        action = db.get(AccountAction, nonce, with_for_update=True)
        if action is not None:
            action.deliver_at = None
    return True


def prune_account_actions(engine: Engine) -> None:
    cutoff = datetime.now(UTC) - timedelta(days=1)
    with Session(engine) as db, db.begin():
        pending_signups = db.scalars(
            select(User.id)
            .join(AccountAction, AccountAction.user_id == User.id)
            .where(
                User.password_hash.is_(None),
                AccountAction.purpose == "signup",
                AccountAction.expires_at < cutoff,
            )
            .limit(100)
            .with_for_update(of=User, skip_locked=True)
        ).all()
        if pending_signups:
            db.execute(delete(User).where(User.id.in_(pending_signups)))
        db.execute(
            delete(AccountAction).where(
                AccountAction.expires_at < cutoff, AccountAction.purpose != "signup"
            )
        )


@contextmanager
def mail_delivery(engine: Engine, settings: Settings) -> Iterator[None]:
    stop = Event()

    def run() -> None:
        next_prune = monotonic() + 60
        while not stop.is_set():
            try:
                if monotonic() >= next_prune:
                    prune_account_actions(engine)
                    next_prune = monotonic() + 60
                if not deliver_one(engine, settings):
                    stop.wait(2)
            except (OSError, SQLAlchemyError):
                logger.warning("account_mail_delivery_failed")
                stop.wait(5)

    worker = Thread(target=run, daemon=True)
    if settings.smtp_host:
        worker.start()
    try:
        yield
    finally:
        stop.set()
        if worker.is_alive():
            worker.join(timeout=1)


def clear_account_actions(db: Session, user_id: int) -> None:
    db.execute(delete(AccountAction).where(AccountAction.user_id == user_id))

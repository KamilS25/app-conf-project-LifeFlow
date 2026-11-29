import os
import re
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from app.account_actions import (
    action_account,
    action_owner,
    clear_account_actions,
    issue_action,
    signed_token,
)
from app.mfa import accept_code, enroll, recovery_codes, require_second_factor
from app.models import (
    DeletedAccount,
    FinanceTransaction,
    Goal,
    MfaCredential,
    Task,
    User,
)
from app.security import (
    CurrentUser,
    DatabaseSession,
    SessionToken,
    browser_session_guard,
    clear_session_cookie,
    hash_password,
    limit_auth_attempts,
    require_request_header,
    require_session_guard,
    revoke_all_sessions,
    revoke_session,
    start_session,
    verify_password,
)
from settings import Settings

router = APIRouter(
    prefix="/auth", tags=["Accounts"], dependencies=[Depends(require_request_header)]
)
EMAIL = re.compile(
    r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
)


class EmailInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Annotated[str, Field(max_length=254, examples=["person@example.com"])]

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        email = value.strip().lower()
        if (
            not EMAIL.fullmatch(email)
            or len(email.split("@", 1)[0]) > 64
            or email.endswith(".invalid")
        ):
            raise ValueError("Введите корректный email")
        return email


Password = Annotated[SecretStr, Field(min_length=1, max_length=128)]
NewPassword = Annotated[SecretStr, Field(min_length=15, max_length=128)]
Code = Annotated[SecretStr, Field(max_length=24)]


class Credentials(EmailInput):
    password: Password


class Registration(EmailInput):
    password: NewPassword | None = None


class TokenInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: Annotated[SecretStr, Field(min_length=108, max_length=108)]


class VerifyInput(TokenInput):
    password: Password


class ResetInput(TokenInput):
    password: NewPassword
    code: Code = SecretStr("")


class MfaLogin(TokenInput):
    code: Code


class Reauthentication(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: Password
    code: Code = SecretStr("")


class PasswordChange(Reauthentication):
    new_password: NewPassword


class Account(BaseModel):
    email: str | None
    demo: bool = False


class Pending(BaseModel):
    pending: str


class Challenge(BaseModel):
    challenge: str


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
)
def register(
    data: Registration,
    request: Request,
    response: Response,
    db: DatabaseSession,
    token: SessionToken,
) -> Account | Pending:
    limit_auth_attempts(request, db, "register", data.email)
    settings: Settings = request.app.state.settings
    if settings.confirm_email:
        if settings.smtp_host:
            db.execute(
                insert(User)
                .values(email=data.email)
                .on_conflict_do_nothing(index_elements=[User.email])
            )
            user = db.scalar(
                select(User).where(User.email == data.email).with_for_update()
            )
            if user is not None and user.password_hash is None:
                issue_action(db, user.id, "signup", mail=True)
            db.commit()
        response.status_code = 202
        return Pending(pending="email")

    if data.password is None:
        raise HTTPException(status_code=400, detail="Введите пароль")
    digest = hash_password(data.password.get_secret_value())
    user_id = db.scalar(
        insert(User)
        .values(email=data.email, password_hash=digest)
        .on_conflict_do_nothing(index_elements=[User.email])
        .returning(User.id)
    )
    if user_id is None:
        raise HTTPException(status_code=409, detail="Этот email уже зарегистрирован")

    start_session(db, user_id, token, response, secure=request.app.state.secure_cookies)
    return Account(email=data.email)


@router.post("/login")
def login(
    data: Credentials,
    request: Request,
    response: Response,
    db: DatabaseSession,
    token: SessionToken,
) -> Account | Pending | Challenge:
    limit_auth_attempts(request, db, "login", data.email)
    user = db.scalar(select(User).where(User.email == data.email))
    digest = user.password_hash if user is not None else None
    user_id = user.id if user is not None else None
    db.rollback()
    valid = verify_password(data.password.get_secret_value(), digest)
    user = (
        db.get(User, user_id, with_for_update=True)
        if user_id is not None and valid
        else None
    )
    if user is None or user.password_hash != digest:
        raise HTTPException(status_code=401, detail="Неверный email или пароль")

    settings: Settings = request.app.state.settings
    if settings.confirm_email and user.email_verified_at is None:
        if settings.smtp_host:
            issue_action(db, user.id, "verify_existing", mail=True)
            db.commit()
        response.status_code = 202
        return Pending(pending="email")
    return complete_sign_in(request, response, db, token, user)


def complete_sign_in(
    request: Request,
    response: Response,
    db: DatabaseSession,
    token: SessionToken,
    user: User,
) -> Account | Challenge:
    credential = db.get(MfaCredential, user.id)
    if credential is not None and credential.active:
        action = issue_action(db, user.id, "login", mail=False)
        challenge = signed_token(
            request.app.state.settings, action.nonce, action.purpose
        )
        db.commit()
        return Challenge(challenge=challenge)

    start_session(db, user.id, token, response, secure=request.app.state.secure_cookies)
    return Account(email=user.email)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, db: DatabaseSession, token: SessionToken) -> Response:
    require_session_guard(request, token)
    revoke_session(db, token)
    db.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_session_cookie(request, response)
    return response


@router.get("/me")
def read_account(user: CurrentUser, response: Response, token: SessionToken) -> Account:
    response.headers["X-LifeFlow-Session"] = browser_session_guard(token)
    if user.password_hash is None:
        return Account(email=None, demo=True)
    return Account(email=user.email)


@router.post("/verify")
def verify_email(
    data: VerifyInput,
    request: Request,
    response: Response,
    db: DatabaseSession,
    token: SessionToken,
) -> Account | Challenge:
    limit_auth_attempts(request, db, "verify")
    user, action = action_account(
        db,
        request.app.state.settings,
        data.token.get_secret_value(),
        ("signup", "verify_existing"),
    )
    if action.purpose == "signup" and user.password_hash is None:
        password = data.password.get_secret_value()
        if len(password) < 15:
            raise HTTPException(
                status_code=400, detail="Пароль должен содержать минимум 15 символов"
            )
        user.password_hash = hash_password(password)
    elif action.purpose != "verify_existing" or not verify_password(
        data.password.get_secret_value(), user.password_hash
    ):
        raise HTTPException(status_code=401, detail="Неверный пароль")
    user.email_verified_at = datetime.now(UTC)
    clear_account_actions(db, user.id)
    revoke_all_sessions(db, user.id)
    return complete_sign_in(request, response, db, token, user)


@router.post("/forgot", status_code=202)
def forgot_password(data: EmailInput, request: Request, db: DatabaseSession) -> Pending:
    limit_auth_attempts(request, db, "forgot", data.email)
    if request.app.state.settings.smtp_host:
        user = db.scalar(select(User).where(User.email == data.email).with_for_update())
        if user is not None and user.email_verified_at is not None:
            issue_action(db, user.id, "reset", mail=True)
        db.commit()
    return Pending(pending="email")


@router.post("/reset", status_code=204)
def reset_password(
    data: ResetInput, request: Request, response: Response, db: DatabaseSession
) -> None:
    settings: Settings = request.app.state.settings
    secret = data.token.get_secret_value()
    limit_auth_attempts(
        request, db, "reset", action_owner(db, settings, secret, "reset")
    )
    user, _ = action_account(db, settings, secret, ("reset",))
    require_second_factor(db, settings, user, data.code.get_secret_value())
    change_password(db, user, data.password)
    clear_session_cookie(request, response)


def change_password(db: DatabaseSession, user: User, password: SecretStr) -> None:
    user.password_hash = hash_password(password.get_secret_value())
    clear_account_actions(db, user.id)
    revoke_all_sessions(db, user.id)
    db.commit()


def personal_account(user: User) -> None:
    if user.password_hash is None:
        raise HTTPException(
            status_code=403, detail="Настройки доступны в личном аккаунте"
        )


def reauthenticate(
    request: Request,
    db: DatabaseSession,
    user: User,
    data: Reauthentication,
    action: str,
    *,
    mfa: bool = True,
) -> User:
    personal_account(user)
    user_id = user.id
    limit_auth_attempts(request, db, action, str(user_id))
    current = db.get(User, user_id, with_for_update=True, populate_existing=True)
    if current is None or not verify_password(
        data.password.get_secret_value(), current.password_hash
    ):
        raise HTTPException(status_code=401, detail="Неверный пароль")
    if mfa:
        require_second_factor(
            db, request.app.state.settings, current, data.code.get_secret_value()
        )
    return current


@router.get("/security")
def security_status(
    request: Request, db: DatabaseSession, user: CurrentUser
) -> dict[str, bool]:
    personal_account(user)
    credential = db.get(MfaCredential, user.id)
    return {
        "mfa_enabled": credential is not None and credential.active,
        "mfa_available": request.app.state.settings.account_key is not None,
    }


@router.post("/mfa/setup")
def setup_mfa(
    data: Reauthentication, request: Request, db: DatabaseSession, user: CurrentUser
) -> dict[str, str]:
    current = reauthenticate(request, db, user, data, "mfa-setup", mfa=False)
    credential = db.get(MfaCredential, current.id, with_for_update=True)
    if credential is not None and credential.active:
        raise HTTPException(status_code=409, detail="Двухфакторная защита уже включена")
    encrypted, secret, uri = enroll(request.app.state.settings, current)
    if credential is None:
        db.add(
            MfaCredential(
                user_id=current.id, secret=encrypted, active=False, recovery_hashes=[]
            )
        )
    else:
        credential.secret = encrypted
    db.commit()
    return {"secret": secret, "uri": uri}


@router.post("/mfa/enable")
def enable_mfa(
    data: Reauthentication,
    request: Request,
    response: Response,
    db: DatabaseSession,
    user: CurrentUser,
) -> dict[str, list[str]]:
    current = reauthenticate(request, db, user, data, "mfa-enable", mfa=False)
    credential = db.get(MfaCredential, current.id, with_for_update=True)
    if (
        credential is None
        or credential.active
        or not accept_code(
            request.app.state.settings,
            current,
            credential,
            data.code.get_secret_value(),
            recovery=False,
        )
    ):
        raise HTTPException(status_code=400, detail="Код настройки недействителен")
    credential.active = True
    codes = recovery_codes(credential)
    clear_account_actions(db, current.id)
    revoke_all_sessions(db, current.id)
    start_session(
        db, current.id, None, response, secure=request.app.state.secure_cookies
    )
    return {"recovery_codes": codes}


@router.post("/mfa/disable", status_code=204)
def disable_mfa(
    data: Reauthentication,
    request: Request,
    response: Response,
    db: DatabaseSession,
    user: CurrentUser,
) -> None:
    current = reauthenticate(request, db, user, data, "mfa-disable")
    db.execute(delete(MfaCredential).where(MfaCredential.user_id == current.id))
    clear_account_actions(db, current.id)
    revoke_all_sessions(db, current.id)
    start_session(
        db, current.id, None, response, secure=request.app.state.secure_cookies
    )


@router.post("/mfa/login")
def finish_mfa(
    data: MfaLogin,
    request: Request,
    response: Response,
    db: DatabaseSession,
    token: SessionToken,
) -> Account:
    settings: Settings = request.app.state.settings
    secret = data.token.get_secret_value()
    limit_auth_attempts(
        request, db, "mfa-login", action_owner(db, settings, secret, "login")
    )
    user, action = action_account(db, settings, secret, ("login",))
    credential = db.get(MfaCredential, user.id, with_for_update=True)
    if (
        credential is None
        or not credential.active
        or not accept_code(
            settings, user, credential, data.code.get_secret_value(), recovery=True
        )
    ):
        raise HTTPException(status_code=401, detail="Неверный код двухфакторной защиты")
    db.delete(action)
    start_session(db, user.id, token, response, secure=request.app.state.secure_cookies)
    return Account(email=user.email)


@router.post("/password", status_code=204)
def update_password(
    data: PasswordChange,
    request: Request,
    response: Response,
    db: DatabaseSession,
    user: CurrentUser,
) -> None:
    current = reauthenticate(request, db, user, data, "password")
    change_password(db, current, data.new_password)
    clear_session_cookie(request, response)


@router.post("/logout-all", status_code=204)
def logout_all(
    data: Reauthentication,
    request: Request,
    response: Response,
    db: DatabaseSession,
    user: CurrentUser,
) -> None:
    current = reauthenticate(request, db, user, data, "logout-all")
    clear_account_actions(db, current.id)
    revoke_all_sessions(db, current.id)
    db.commit()
    clear_session_cookie(request, response)


@router.delete("/account", status_code=204)
def erase_account(
    data: Reauthentication,
    request: Request,
    response: Response,
    db: DatabaseSession,
    user: CurrentUser,
) -> None:
    current = reauthenticate(request, db, user, data, "erase")
    settings: Settings = request.app.state.settings
    journal = settings.privacy_journal_file
    if journal is None and settings.app_env == "prod":
        raise HTTPException(
            status_code=503, detail="Удаление аккаунта временно недоступно"
        )
    if journal is not None:
        with journal.open("ab", buffering=0) as stream:
            stream.write(f"{current.account_uuid}\n".encode("ascii"))
            os.fsync(stream.fileno())
    db.add(
        DeletedAccount(account_uuid=current.account_uuid, deleted_at=datetime.now(UTC))
    )
    for record in (Task, FinanceTransaction, Goal):
        db.execute(delete(record).where(record.owner_id == current.id))
    db.delete(current)
    db.commit()
    clear_session_cookie(request, response)

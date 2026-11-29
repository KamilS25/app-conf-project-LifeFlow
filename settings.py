from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    app_env: Literal["dev", "prod"] = Field(default="dev", validation_alias="APP_ENV")
    database_url: SecretStr = Field(validation_alias="DATABASE_URL")
    db_connect_timeout: int = Field(
        default=3, ge=2, validation_alias="DB_CONNECT_TIMEOUT"
    )
    log_level: Literal["INFO", "WARNING", "ERROR"] = Field(
        default="INFO", validation_alias="LOG_LEVEL"
    )
    pg_database: str | None = Field(default=None, validation_alias="PGDATABASE")
    pg_user: str | None = Field(default=None, validation_alias="PGUSER")
    pg_password: SecretStr | None = Field(default=None, validation_alias="PGPASSWORD")
    pg_password_file: Path | None = Field(
        default=None, validation_alias="PGPASSWORD_FILE"
    )
    pg_sslmode: Literal["disable", "verify-full"] | None = Field(
        default=None, validation_alias="PGSSLMODE"
    )
    public_origin: str | None = Field(default=None, validation_alias="PUBLIC_ORIGIN")
    require_email_confirmation: bool | None = Field(
        default=None, validation_alias="REQUIRE_EMAIL_CONFIRMATION"
    )
    smtp_host: str = Field(default="", validation_alias="SMTP_HOST")
    smtp_port: int = Field(default=587, ge=1, le=65535, validation_alias="SMTP_PORT")
    smtp_from: str = Field(default="", validation_alias="SMTP_FROM")
    smtp_user: str = Field(default="", validation_alias="SMTP_USER")
    smtp_password_file: Path | None = Field(
        default=None, validation_alias="SMTP_PASSWORD_FILE"
    )
    smtp_password: SecretStr | None = None
    account_key_file: Path | None = Field(
        default=None, validation_alias="ACCOUNT_KEY_FILE"
    )
    account_key: SecretStr | None = None
    privacy_journal_file: Path | None = Field(
        default=None, validation_alias="PRIVACY_JOURNAL_FILE"
    )

    @model_validator(mode="after")
    def load_database_password(self) -> "Settings":
        if self.pg_password_file is not None:
            self.pg_password = read_secret_file(self.pg_password_file)
        if self.account_key_file is not None:
            self.account_key = read_secret_file(self.account_key_file)
        if self.account_key is not None:
            key = self.account_key.get_secret_value()
            if len(key) != 64 or any(
                digit not in "0123456789abcdefABCDEF" for digit in key
            ):
                raise ValueError("ACCOUNT_KEY_FILE must contain a 32-byte hex key")
        if self.public_origin is not None:
            origin = urlsplit(self.public_origin)
            if (
                origin.scheme
                not in ({"https"} if self.app_env == "prod" else {"http", "https"})
                or not origin.hostname
                or origin.username
                or origin.password
                or origin.query
                or origin.fragment
                or origin.path not in {"", "/"}
            ):
                raise ValueError("Invalid PUBLIC_ORIGIN")
            self.public_origin = self.public_origin.rstrip("/")
        if self.smtp_host:
            if not (self.smtp_from and self.public_origin and self.account_key):
                raise ValueError(
                    "SMTP requires SMTP_FROM, PUBLIC_ORIGIN and ACCOUNT_KEY_FILE"
                )
            if self.smtp_password_file is not None:
                credential = read_secret_file(self.smtp_password_file, allow_empty=True)
                self.smtp_password = credential
            if self.smtp_user and not self.smtp_password:
                raise ValueError("SMTP_USER requires SMTP_PASSWORD_FILE")
        return self

    @property
    def confirm_email(self) -> bool:
        if self.require_email_confirmation is not None:
            return self.require_email_confirmation
        return self.app_env == "prod" or bool(self.smtp_host)

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr) -> SecretStr:
        conninfo = value.get_secret_value()
        if not conninfo.strip():
            raise ValueError("Database connection string is empty")
        try:
            conninfo_to_dict(conninfo)
        except ProgrammingError:
            raise ValueError("Invalid PostgreSQL connection string") from None
        return value

    def database_conninfo(self) -> str:
        defaults = {
            "dbname": self.pg_database,
            "user": self.pg_user,
            "sslmode": self.pg_sslmode,
            "password": self.pg_password.get_secret_value()
            if self.pg_password
            else None,
        }
        options = conninfo_to_dict(self.database_url.get_secret_value())
        return make_conninfo("", **(defaults | options))


def read_secret_file(path: Path, *, allow_empty: bool = False) -> SecretStr:
    try:
        with path.open(encoding="utf-8") as source:
            raw = source.read(4097)
    except (OSError, UnicodeError):
        raise ValueError("Cannot read configured secret file") from None
    value = raw.rstrip("\r\n")
    if len(raw) > 4096 or (not value and not allow_empty):
        raise ValueError("Invalid configured secret file")
    return SecretStr(value)


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as error:
        fields = error.errors(
            include_input=False, include_context=False, include_url=False
        )
        variables = ", ".join(
            str(field["loc"][0]) if field["loc"] else "configuration"
            for field in fields
        )
        raise SystemExit(
            f"Missing or invalid environment variables: {variables}"
        ) from None

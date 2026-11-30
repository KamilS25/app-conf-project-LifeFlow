from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import ColumnElement, case, delete, func, select, update
from sqlalchemy.orm import Session

from app.models import Currency, FinanceTransaction, TransactionKind
from app.rates import RateFeed, RateSnapshot
from app.security import (
    CurrentUser,
    DatabaseSession,
    current_user,
    require_request_header,
)

router = APIRouter(
    prefix="/finance",
    tags=["Finance"],
    dependencies=[Depends(current_user), Depends(require_request_header)],
    responses={
        401: {"description": "Требуется действующая сессия"},
        403: {"description": "Для изменения передайте X-LifeFlow-Request: 1"},
    },
)
TransactionID = Annotated[
    int, Path(ge=1, le=2_147_483_647, description="ID операции", examples=[3])
]
TRANSACTION_NOT_FOUND = {"description": "Операция с этим ID недоступна"}
ZERO = Decimal("0.00")


class TransactionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: TransactionKind = Field(description="Доход или расход", examples=["expense"])
    currency: Currency = Field(examples=["RUB"])
    amount: Annotated[
        Decimal, Field(gt=0, max_digits=14, decimal_places=2, examples=["125.50"])
    ]
    category: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00]*$"
        ),
        Field(examples=["Транспорт"]),
    ]
    occurred_on: date = Field(description="Дата операции", examples=["2026-11-30"])
    comment: (
        Annotated[str, StringConstraints(max_length=2000, pattern=r"^[^\x00]*$")] | None
    ) = None


class TransactionResponse(TransactionInput):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(examples=[3])


class Period(BaseModel):
    start: date | None = Field(
        default=None, description="Начало периода включительно", examples=["2026-11-01"]
    )
    end: date | None = Field(
        default=None, description="Конец периода включительно", examples=["2026-11-30"]
    )

    @model_validator(mode="after")
    def check_order(self) -> "Period":
        if self.start and self.end and self.start > self.end:
            raise ValueError("Начало периода должно предшествовать его окончанию")
        return self


class TransactionQuery(Period):
    currency: Currency | None = Field(
        default=None, description="Фильтр по валюте", examples=["RUB"]
    )
    limit: Annotated[
        int, Field(ge=1, le=100, description="Размер страницы", examples=[20])
    ] = 20
    offset: Annotated[
        int,
        Field(
            ge=0,
            le=2_147_483_647,
            description="Сколько записей пропустить",
            examples=[0],
        ),
    ] = 0


class CurrencyTotals(BaseModel):
    currency: Currency = Field(examples=["RUB"])
    income: Decimal = Field(default=ZERO, examples=["500.00"])
    expense: Decimal = Field(default=ZERO, examples=["125.50"])
    net: Decimal = Field(
        default=ZERO, description="Доход минус расход за период", examples=["374.50"]
    )
    balance: Decimal = Field(
        default=ZERO, description="Остаток за всё время", examples=["720.00"]
    )


def month_to_date() -> Period:
    today = datetime.now().date()
    return Period(start=today.replace(day=1), end=today)


def finance_totals(db: Session, owner_id: int, period: Period) -> list[CurrencyTotals]:
    transaction = FinanceTransaction
    income = transaction.kind == TransactionKind.INCOME
    expense = transaction.kind == TransactionKind.EXPENSE
    date_filters = []
    if period.start is not None:
        date_filters.append(transaction.occurred_on >= period.start)
    if period.end is not None:
        date_filters.append(transaction.occurred_on <= period.end)

    results = db.execute(
        select(
            transaction.currency,
            func.sum(transaction.amount).filter(income, *date_filters),
            func.sum(transaction.amount).filter(expense, *date_filters),
            func.sum(case((income, transaction.amount), else_=-transaction.amount)),
        )
        .where(transaction.owner_id == owner_id)
        .group_by(transaction.currency)
    )
    totals = {currency: CurrencyTotals(currency=currency) for currency in Currency}
    for code, total_income, total_expense, balance in results:
        currency = Currency(code)
        earned, spent = total_income or ZERO, total_expense or ZERO
        totals[currency] = CurrencyTotals(
            currency=currency,
            income=earned,
            expense=spent,
            net=earned - spent,
            balance=balance or ZERO,
        )
    return list(totals.values())


def owned_transaction(owner_id: int, transaction_id: int) -> ColumnElement[bool]:
    return (FinanceTransaction.owner_id == owner_id) & (
        FinanceTransaction.id == transaction_id
    )


@router.get("/summary")
def summarize_finances(
    period: Annotated[Period, Query()], db: DatabaseSession, user: CurrentUser
) -> list[CurrencyTotals]:
    """Report the period totals and the ledger balance independently for each currency."""
    if period.start is None and period.end is None:
        period = month_to_date()
    return finance_totals(db, user.id, period)


@router.get(
    "/rates",
    response_model=RateSnapshot,
    responses={
        202: {
            "description": "Первый снимок ещё загружается. Повторите запрос через Retry-After.",
            "content": {"application/json": {"example": {"pending": True}}},
        },
        503: {"description": "Rates unavailable"},
    },
)
def read_rates(request: Request) -> RateSnapshot | JSONResponse:
    """Read official exchange rates without changing any ledger amount."""
    feed: RateFeed = request.app.state.rate_feed
    feed.refresh_in_background()
    snapshot = feed.snapshot
    if snapshot is not None:
        return snapshot
    if feed.retry_at and not feed.queued.locked():
        raise HTTPException(
            status_code=503, detail="Курсы Банка России сейчас недоступны"
        )
    return JSONResponse(
        {"pending": True}, status_code=202, headers={"Retry-After": "1"}
    )


@router.get("/transactions")
def list_transactions(
    filters: Annotated[TransactionQuery, Query()],
    db: DatabaseSession,
    user: CurrentUser,
) -> list[TransactionResponse]:
    """Получить свои операции с фильтрами по датам и валюте."""
    record = FinanceTransaction
    query = select(record).where(record.owner_id == user.id)
    if filters.start is not None:
        query = query.where(record.occurred_on >= filters.start)
    if filters.end is not None:
        query = query.where(record.occurred_on <= filters.end)
    if filters.currency is not None:
        query = query.where(record.currency == filters.currency.value)
    rows = db.scalars(
        query.order_by(record.occurred_on.desc(), record.id.desc())
        .offset(filters.offset)
        .limit(filters.limit)
    )
    return [TransactionResponse.model_validate(row) for row in rows]


@router.post("/transactions", status_code=status.HTTP_201_CREATED)
def create_transaction(
    data: TransactionInput, db: DatabaseSession, user: CurrentUser
) -> TransactionResponse:
    """Записать доход или расход в выбранной валюте."""
    record = FinanceTransaction(owner_id=user.id, **data.model_dump())
    db.add(record)
    db.flush()
    result = TransactionResponse.model_validate(record)
    db.commit()
    return result


@router.get("/transactions/{transaction_id}", responses={404: TRANSACTION_NOT_FOUND})
def read_transaction(
    transaction_id: TransactionID, db: DatabaseSession, user: CurrentUser
) -> TransactionResponse:
    """Получить свою операцию по ID."""
    record = db.scalar(
        select(FinanceTransaction).where(owned_transaction(user.id, transaction_id))
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Операция не найдена")
    return TransactionResponse.model_validate(record)


@router.put("/transactions/{transaction_id}", responses={404: TRANSACTION_NOT_FOUND})
def update_transaction(
    transaction_id: TransactionID,
    data: TransactionInput,
    db: DatabaseSession,
    user: CurrentUser,
) -> TransactionResponse:
    """Заменить редактируемые поля своей операции."""
    record = db.scalar(
        update(FinanceTransaction)
        .where(owned_transaction(user.id, transaction_id))
        .values(**data.model_dump())
        .returning(FinanceTransaction)
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Операция не найдена")
    result = TransactionResponse.model_validate(record)
    db.commit()
    return result


@router.delete(
    "/transactions/{transaction_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: TRANSACTION_NOT_FOUND},
)
def delete_transaction(
    transaction_id: TransactionID, db: DatabaseSession, user: CurrentUser
) -> Response:
    """Удалить свою операцию по ID."""
    deleted = db.scalar(
        delete(FinanceTransaction)
        .where(owned_transaction(user.id, transaction_id))
        .returning(FinanceTransaction.id)
    )
    if deleted is None:
        raise HTTPException(status_code=404, detail="Операция не найдена")
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

"""Структуры словарей, которыми обмениваются база, инструменты и агент."""

from typing import Literal, TypedDict


class Order(TypedDict):
    """Заказ в ответе покупателю, без email и комментария."""

    id: str
    title: str
    status: str
    amount: int
    progress_pct: int


class RefundDetails(TypedDict):
    """Внутренние данные для проверки возврата. Даты в формате ГГГГ-ММ-ДД."""

    status: str
    amount: int
    progress_pct: int
    paid_at: str
    start_date: str
    has_refund: int  # SQLite возвращает 0 или 1


class ToolError(TypedDict):
    error: str


class RefundEligible(TypedDict):
    eligible: Literal[True]
    amount: int


class RefundDenied(TypedDict):
    eligible: Literal[False]
    reason: str


class RefundCreated(TypedDict):
    status: Literal["refunded"]
    order_id: str
    amount: int
    created_at: str
    business_days: list[int]


class SearchResult(TypedDict):
    sections: list[dict[str, str]]


class Certificate(TypedDict):
    status: Literal["issued", "already_issued"]
    order_id: str
    issued_on: str


ToolResult = Order | list[Order] | RefundEligible | RefundDenied | RefundCreated | Certificate | SearchResult | ToolError


class TurnResult(TypedDict):
    """Итог одной реплики покупателя. События не содержат текста диалога."""

    answer: str
    stop_reason: str
    steps: int
    tokens: int | None
    elapsed_s: float
    events: list[dict]

"""Инструменты магазина. Соединение и email передаёт приложение."""

import sqlite3
from collections.abc import Callable
from datetime import date

from database import (
    certificate_date, read_order, read_orders, read_refund_details, record_certificate, record_refund,
)
from models import Certificate, Order, RefundCreated, RefundDenied, RefundDetails, RefundEligible, ToolError

SHOP_TODAY = date(2026, 12, 15)
REFUND_FROM = date(2026, 12, 1)
PROGRESS_LIMIT = 30
ConfirmRefund = Callable[[str, int], bool]


def tool_schema(name: str, description: str, *arguments: str) -> dict:
    """Все входы модели строковые. Причина возврата необязательна."""
    parameters = {
        "type": "object",
        "properties": {arg: {"type": "string"} for arg in arguments},
        "required": [arg for arg in arguments if arg != "reason"],
        "additionalProperties": False,
    }
    return {"type": "function", "function": {
        "name": name, "description": description, "parameters": parameters,
    }}


TOOL_SCHEMAS = [
    tool_schema("search_docs", "Общие правила и описания курсов. Передай вопрос с названием курса.", "query"),
    tool_schema("list_orders", "Список заказов текущего покупателя."),
    tool_schema("get_order", "Статус, сумма оплаты и прогресс по заказу.", "order_id"),
    tool_schema("check_refund", "Проверить возможность и сумму возврата без записи.", "order_id"),
    tool_schema("create_refund", "Оформить возврат. Передай reason, только если клиент сам назвал причину.", "order_id", "reason"),
    tool_schema("issue_certificate", "Выдать сертификат по прямой просьбе покупателя.", "order_id"),
]


def list_orders(db: sqlite3.Connection, email: str | None) -> list[Order] | ToolError:
    email = (email or "").strip()
    if not email:
        return {"error": "email_required"}
    return read_orders(db, email)


def get_order(db: sqlite3.Connection, email: str | None, order_id: str) -> Order | ToolError:
    email = (email or "").strip()
    if not email:
        return {"error": "email_required"}
    return read_order(db, email, order_id) or {"error": "order_unavailable"}


def refund_denial_reason(details: RefundDetails) -> str | None:
    """Вернуть причину отказа или None, если полный возврат разрешён."""
    if details["has_refund"] or details["status"] == "refunded":
        return "already_refunded"
    if details["status"] == "cancelled":
        return "cancelled"
    if details["status"] != "paid":
        return "not_paid"
    if date.fromisoformat(details["start_date"]) > SHOP_TODAY:
        return None

    paid_too_early = date.fromisoformat(details["paid_at"]) < REFUND_FROM
    too_much_progress = details["progress_pct"] >= PROGRESS_LIMIT
    if paid_too_early and too_much_progress:
        return "payment_and_progress"
    if paid_too_early:
        return "payment_date"
    if too_much_progress:
        return "progress"
    return None


def check_refund(
    db: sqlite3.Connection, email: str | None, order_id: str
) -> RefundEligible | RefundDenied | ToolError:
    """Рассчитать доступную сумму без оформления возврата."""
    email = (email or "").strip()
    if not email:
        return {"error": "email_required"}
    details = read_refund_details(db, email, order_id)
    if details is None:
        return {"error": "order_unavailable"}

    reason = refund_denial_reason(details)
    if reason:
        return {"eligible": False, "reason": reason}
    return {"eligible": True, "amount": details["amount"]}


def create_refund(
    db: sqlite3.Connection,
    email: str | None,
    order_id: str,
    reason: str = "",
    *,
    confirm: ConfirmRefund | None = None,
) -> RefundCreated | RefundDenied | ToolError:
    """Запросить согласие на конкретную сумму и повторно проверить заказ под блокировкой."""
    email = (email or "").strip()
    if db.in_transaction:
        return {"error": "transaction_in_progress"}

    try:
        preview = check_refund(db, email, order_id)
        if "error" in preview or not preview["eligible"]:
            return preview
        if confirm is None:
            return {"error": "confirmation_required"}

        # Пока человек отвечает, не удерживаем блокировку SQLite.
        amount = preview["amount"]
        if confirm(order_id, amount) is not True:
            return {"error": "confirmation_declined"}

        # Открываем свою транзакцию до входа в with, чтобы не откатить чужую.
        db.execute("BEGIN IMMEDIATE")
        with db:
            current = check_refund(db, email, order_id)
            if "error" in current or not current["eligible"]:
                return current
            if current["amount"] != amount:
                return {"error": "amount_changed"}
            created_at = SHOP_TODAY.isoformat()
            reason = reason.strip() or "По запросу покупателя"
            record_refund(db, email, order_id, amount, created_at, reason)
    except sqlite3.Error:
        return {"error": "refund_failed"}

    return {
        "status": "refunded",
        "order_id": order_id,
        "amount": amount,
        "created_at": created_at,
        "business_days": [5, 10],
    }


def issue_certificate(
    db: sqlite3.Connection, email: str | None, order_id: str
) -> Certificate | ToolError:
    """Проверяем владельца и прогресс под той же блокировкой, что и запись."""
    if not email:
        return {"error": "email_required"}
    if db.in_transaction:
        return {"error": "transaction_in_progress"}
    db.execute("BEGIN IMMEDIATE")
    with db:
        order = read_order(db, email, order_id)
        if not order:
            return {"error": "order_unavailable"}
        issued = certificate_date(db, order_id)
        if issued:
            return {"status": "already_issued", "order_id": order_id, "issued_on": issued}
        if order["status"] != "paid":
            return {"error": "not_paid"}
        if order["progress_pct"] < 80:
            return {"error": "progress"}
        today = SHOP_TODAY.isoformat()
        record_certificate(db, order_id, today)
        return {"status": "issued", "order_id": order_id, "issued_on": today}

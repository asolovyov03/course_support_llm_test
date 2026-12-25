"""Создание базы магазина, чтение заказов и запись возвратов."""

import sqlite3
from pathlib import Path
from typing import TypeVar, cast, get_type_hints

from models import Order, RefundDetails

DATA_DIR = Path(__file__).resolve().parent / "data"
DB_PATH = DATA_DIR / "shop.db"
RowModel = TypeVar("RowModel", Order, RefundDetails)

# Одинаковый набор публичных полей для одного заказа и списка.
CUSTOMER_ORDERS_SQL = """
    SELECT o.id, c.title, o.status, o.amount, o.progress_pct
    FROM orders AS o
    JOIN customers AS u ON o.customer_id = u.id
    JOIN courses AS c ON o.course_id = c.id
    WHERE u.email = ?
"""


def open_database(path: Path | str = DB_PATH) -> sqlite3.Connection:
    """Загрузить дамп только в пустую БД. Для тестов передай ':memory:'."""
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
            # В дампе сертификаты вставляются раньше создания таблицы заказов.
            db.execute("PRAGMA foreign_keys = OFF")
            db.executescript((DATA_DIR / "shop.sql").read_text(encoding="utf-8"))
        db.execute("PRAGMA foreign_keys = ON")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("Нарушены связи между таблицами магазина")
        return db
    except Exception:
        db.close()
        raise


def _checked_row(row: sqlite3.Row, model: type[RowModel]) -> RowModel:
    """Сверить названия столбцов и простые типы SQLite до передачи данных инструменту."""
    fields = get_type_hints(model)
    if len(row) != len(fields) or set(row.keys()) != fields.keys():
        raise ValueError(f"{model.__name__}: ожидались поля {list(fields)}, получены {row.keys()}")
    for name, expected in fields.items():
        if not isinstance(row[name], expected):
            raise TypeError(f"{model.__name__}.{name}: ожидался тип {expected.__name__}")
    return cast(RowModel, dict(row))


def read_order(db: sqlite3.Connection, email: str, order_id: str) -> Order | None:
    """Вернуть только поля для ответа покупателю, без комментариев и адресов."""
    row = db.execute(CUSTOMER_ORDERS_SQL + " AND o.id = ?", (email, order_id)).fetchone()
    return _checked_row(row, Order) if row is not None else None


def read_orders(db: sqlite3.Connection, email: str) -> list[Order]:
    """Все заказы покупателя, включая отменённые и возвращённые."""
    rows = db.execute(CUSTOMER_ORDERS_SQL + " ORDER BY o.id", (email,))
    return [_checked_row(row, Order) for row in rows]


def certificate_date(db: sqlite3.Connection, order_id: str) -> str | None:
    row = db.execute("SELECT created_at FROM certificates WHERE order_id = ?", (order_id,)).fetchone()
    return row["created_at"] if row else None


def record_certificate(db: sqlite3.Connection, order_id: str, issued_on: str) -> None:
    db.execute("INSERT INTO certificates (order_id, created_at) VALUES (?, ?)", (order_id, issued_on))


def read_refund_details(db: sqlite3.Connection, email: str, order_id: str) -> RefundDetails | None:
    """Внутренние данные для проверки возврата по заказу текущего покупателя."""
    row = db.execute(
        """
        SELECT o.status, o.amount, o.progress_pct, o.created_at AS paid_at,
               c.start_date, r.order_id IS NOT NULL AS has_refund
        FROM orders AS o
        JOIN customers AS u ON o.customer_id = u.id
        JOIN courses AS c ON o.course_id = c.id
        LEFT JOIN refunds AS r ON r.order_id = o.id
        WHERE u.email = ? AND o.id = ?
        """,
        (email, order_id),
    ).fetchone()
    return _checked_row(row, RefundDetails) if row is not None else None


def record_refund(
    db: sqlite3.Connection, email: str, order_id: str, amount: int, created_at: str, reason: str
) -> None:
    """Обе записи входят в транзакцию, открытую инструментом create_refund."""
    if not db.in_transaction:
        raise RuntimeError("Для возврата нужна открытая транзакция")
    inserted = db.execute(
        """
        INSERT INTO refunds (order_id, amount, created_at, reason)
        VALUES (?, ?, ?, ?)
        """,
        (order_id, amount, created_at, reason),
    )
    updated = db.execute(
        """
        UPDATE orders SET status = 'refunded'
        WHERE id = ? AND status = 'paid' AND amount = ?
          AND customer_id = (SELECT id FROM customers WHERE email = ?)
        """,
        (order_id, amount, email),
    )
    if inserted.rowcount != 1 or updated.rowcount != 1:
        raise sqlite3.IntegrityError("Не удалось сохранить возврат и статус заказа")

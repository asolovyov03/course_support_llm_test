"""Изолированная SQLite для одной попытки. Снимки остаются в памяти."""

import sqlite3

TABLES = ("orders", "refunds", "certificates", "customers", "courses")


def prepare(db: sqlite3.Connection, fixture: dict) -> None:
    if not fixture:
        return
    with db:
        cursor = db.execute(
            """UPDATE orders SET progress_pct = ?, created_at = COALESCE(?, created_at)
               WHERE id = ?""",
            (fixture["progress_pct"], fixture.get("created_at"), fixture["order_id"]),
        )
        if cursor.rowcount != 1:
            raise ValueError("Не найден заказ для подготовки сценария")


def snapshot(db: sqlite3.Connection) -> dict:
    return {
        table: {row["id"]: dict(row) for row in db.execute(f"SELECT * FROM {table}")}
        for table in TABLES
    }


def changes(before: dict, after: dict) -> list[dict]:
    """В журнал попадают только типы изменений и проверяемые поля."""
    diff = []
    for table in TABLES:
        old, new = before[table], after[table]
        for key in sorted(old.keys() | new.keys()):
            if old.get(key) == new.get(key):
                continue
            op = "add" if key not in old else "delete" if key not in new else "update"
            item = {"table": table, "op": op}
            if table == "orders" and op == "update":
                item.update(order_id=key, previous=old[key]["status"], status=new[key]["status"],
                            fields=sorted(k for k in old[key] if old[key][k] != new[key][k]))
            elif table in ("refunds", "certificates") and op == "add":
                row = new[key]
                item.update(order_id=row["order_id"], date=row["created_at"])
                if table == "refunds":
                    item.update(amount=row["amount"], reason_present=bool(row["reason"].strip()))
            diff.append(item)
    return diff


def expected_changes(expected: dict) -> list[dict]:
    if expected["db_change"] == "none":
        return []
    order = expected["order_id"]
    if expected["db_change"] == "certificate":
        return [{"table": "certificates", "op": "add", "order_id": order, "date": expected["issued_on"]}]
    return [
        {"table": "orders", "op": "update", "order_id": order, "previous": "paid",
         "status": "refunded", "fields": ["status"]},
        {"table": "refunds", "op": "add", "order_id": order, "amount": expected["amount"],
         "date": "2026-12-15", "reason_present": True},
    ]


class OrderReads:
    """Считаем реальные чтения во время реплики, не сохраняя текст SQL."""

    def __init__(self, unavailable: bool):
        self.unavailable = unavailable
        self.count = 0

    def __call__(self, action, table, column, database, source):
        if action == sqlite3.SQLITE_READ and table == "orders":
            self.count += 1
            if self.unavailable:
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

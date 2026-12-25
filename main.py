"""Чат с учебной моделью и отдельные команды для работы с SQLite."""

import argparse
import json
import sqlite3
from contextlib import closing

import llm
from agent import Agent, Session, execute_tool
from database import DB_PATH, open_database


def confirm_refund(order_id: str, amount: int) -> bool:
    try:
        answer = input(f"Вернуть {amount} ₽ за заказ {order_id}? Введите «да» для подтверждения: ")
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.strip().casefold() == "да"


def chat_loop(db: sqlite3.Connection, session: Session) -> None:
    print("Учебный API. Сервер журналирует запросы.")
    print("/reset — сменить покупателя, /exit — выйти.")
    agent = Agent(db, session=session, confirm_refund=confirm_refund)
    while True:
        try:
            text = input("Вы: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text == "/exit":
            break
        if text == "/reset":
            agent = Agent(db, confirm_refund=confirm_refund)
            print("Начат новый диалог. Данные магазина сохранены.")
        elif text:
            result = agent.run(text)
            for step in result["events"]:
                for tool in step["tools"]:
                    sources = ", ".join(tool.get("sources", []))
                    print(f'  {tool["name"]} → {sources or tool["result"]}')
            print("Агент:", result["answer"])
            tokens = result["tokens"] if result["tokens"] is not None else "нет данных"
            print(f'Шагов {result["steps"]} · Токенов {tokens} · '
                  f'{result["elapsed_s"]:.2f} с · {result["stop_reason"]}')


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--chat", action="store_true", help="Чат с учебной моделью через API")
    action.add_argument("--order", help="Проверить заказ, например A-107")
    action.add_argument("--check-refund", metavar="ORDER_ID", help="Узнать возможность и сумму возврата")
    action.add_argument("--create-refund", metavar="ORDER_ID", help="Оформить возврат после подтверждения")
    action.add_argument("--list-orders", action="store_true", help="Показать все заказы покупателя")
    parser.add_argument("--email", help="Учебный email покупателя")
    parser.add_argument("--reason", help="Причина возврата для --create-refund")
    parser.add_argument("--in-memory", action="store_true", help="Использовать временную БД из shop.sql")
    args = parser.parse_args()
    if args.reason is not None and args.create_refund is None:
        parser.error("--reason используется только с --create-refund")
    return args


def main() -> None:
    args = parse_args()
    if args.chat:
        llm.configure()
    session = Session(args.email)
    path = ":memory:" if args.in_memory else DB_PATH
    with closing(open_database(path)) as db:
        if args.chat:
            chat_loop(db, session)
            return
        if args.list_orders:
            name, params = "list_orders", {}
        elif args.order is not None:
            name, params = "get_order", {"order_id": args.order}
        elif args.check_refund is not None:
            name, params = "check_refund", {"order_id": args.check_refund}
        elif args.create_refund is not None:
            name = "create_refund"
            params = {"order_id": args.create_refund, "reason": args.reason or ""}
        else:
            count = db.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
            db_name = "в памяти" if args.in_memory else DB_PATH.name
            print(f"База {db_name} готова. Заказов в магазине — {count}.")
            print("Чат с учебной моделью: python main.py --chat --in-memory")
            print("Пример проверки: python main.py --email anna.belova@example.com --order A-107")
            return

        result = execute_tool(db, session, name, params, confirm_refund=confirm_refund)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

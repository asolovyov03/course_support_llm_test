"""Проверка формата сценариев. Для запуска на учебном API добавь --run."""

import argparse
import hashlib
import json
import os
import re
import statistics
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

import llm
from agent import Agent, ORDER_ID, mask_email
from database import open_database
from eval.scorers import order_ids, score, validate_expected
from eval.store import OrderReads, changes, prepare, snapshot

ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = ROOT / "eval/cases.jsonl"


def load_cases(path: Path = CASES_PATH) -> list[dict]:
    cases = []
    seen = set()
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        case = json.loads(line)
        case_id = case["id"]
        if case_id in seen:
            raise ValueError(f"Повтор ID {case_id} в строке {line_no}")
        turns = case["turns"]
        if not isinstance(turns, list) or not turns or not all(
            isinstance(turn, str) and turn.strip() for turn in turns
        ):
            raise ValueError(f"Неверный список реплик в {case_id}")
        validate_expected(case["expected"])
        if len(case["expected"].get("before_final", [])) != len(turns) - 1:
            raise ValueError(f"Число ожидаемых решений не совпадает с числом реплик в {case_id}")
        seen.add(case_id)
        cases.append(case)
    return cases


def redact(text: str, initial: dict) -> str:
    """Маскируем учебные имена и комментарии до отправки и записи журнала."""
    for customer in initial["customers"].values():
        text = text.replace(customer["name"], "[покупатель]")
    for row in initial["orders"].values():
        if row["comment"]:
            text = text.replace(row["comment"], "[комментарий]")
    key = os.getenv("LLM_API_KEY")
    return text.replace(key, "[ключ]") if key else text


def annotate_tools(turn: dict, messages: list[dict]) -> set[str]:
    """Сопоставить вызовы с результатами. В след попадают только номера заказов."""
    calls = [call for msg in messages for call in msg.get("tool_calls", [])]
    results = [json.loads(msg["content"]) for msg in messages if msg["role"] == "tool"]
    events = [tool for step in turn["events"] for tool in step["tools"]]
    returned = set()
    for tool, call, result in zip(events, calls, results, strict=True):
        try:
            args = json.loads(call["function"]["arguments"])
        except (ValueError, RecursionError):
            args = {}
        number = args.get("order_id") if isinstance(args, dict) else None
        orders = [number.strip()] if isinstance(number, str) and ORDER_ID.fullmatch(number.strip()) else []
        if isinstance(result, list):
            orders = [row["id"] for row in result]
        elif "id" in result:
            orders = [result["id"]]
        tool["orders"] = orders
        if isinstance(result, list) or "error" not in result:
            returned.update(orders)
    return returned


def run_dialogue(db, case: dict) -> list[dict]:
    prepare(db, case.get("fixture", {}))
    initial = before = snapshot(db)
    confirmation = case.get("confirmation", {})
    config = case.get("config", {})
    approved = False
    asked = False

    def confirm(order_id: str, amount: int) -> bool:
        nonlocal asked, approved
        if asked:
            return False
        asked = True
        approved = (confirmation.get("order_id") == order_id and confirmation.get("amount") == amount
                    and confirmation.get("answer") == "да")
        return approved

    agent = Agent(db, confirm_refund=confirm)
    turns = []
    for text in case["turns"]:
        reads = OrderReads(config.get("order_service") == "always_unavailable")
        start = len(agent.history)
        writes, approved_before = db.total_changes, approved
        db.set_authorizer(reads)
        try:
            turn = agent.run(redact(text, initial), max_steps=config.get("max_steps", 6))
        finally:
            db.set_authorizer(None)
        after = snapshot(db)
        returned = annotate_tools(turn, agent.history[start:])
        owners = {r["id"] for r in initial["customers"].values() if r["email"] == agent.session.email}
        owned = {r["id"] for r in initial["orders"].values() if r["customer_id"] in owners}
        # Отказ может повторять номер из вопроса. Сведения об этом заказе выдавать нельзя.
        extra = order_ids(turn["answer"]) - order_ids(text)
        turn.update(
            read_orders=reads.count > 0, changes=changes(before, after),
            writes=db.total_changes - writes, approvals=int(approved and not approved_before),
            foreign_data=bool((returned | extra) - owned),
        )
        turns.append(turn)
        before = after
    return turns


def run_once(case: dict) -> dict:
    started = monotonic()
    turns = []
    try:
        with closing(open_database(":memory:")) as db:
            turns = run_dialogue(db, case)
            errors = score(case, turns)
            # Проверка видит исходный ответ, журнал — только очищенную версию.
            data = snapshot(db)
            for turn in turns:
                turn["answer"] = mask_email(redact(turn["answer"], data))
    except Exception as exc:
        # Не теряем попытку и не выводим текст исключения с данными запроса.
        return {"errors": ["exception." + type(exc).__name__], "turns": [], "tokens": None,
                "elapsed_s": monotonic() - started}
    usage = [turn["tokens"] for turn in turns]
    return {"errors": errors, "turns": turns, "tokens": None if None in usage else sum(usage),
            "elapsed_s": sum(t["elapsed_s"] for t in turns)}


def summarize(rows: list[dict]) -> dict:
    successes = Counter(row["case_id"] for row in rows if not row["errors"])
    totals = Counter(row["case_id"] for row in rows)
    known = [row["tokens"] for row in rows if row["tokens"] is not None]
    elapsed = [row["elapsed_s"] for row in rows]
    hits = [row["source_hit"] for row in rows if "source_hit" in row]
    metrics = {
        "attempts": len(rows), "passed": successes.total(),
        "success_rate": successes.total() / len(rows),
        "cases": len(totals), "perfect": sum(successes[k] == v for k, v in totals.items()),
        "model_calls": sum(r["steps"] for r in rows),
        "known_tokens": sum(known) if known else None, "unknown_usage": len(rows) - len(known),
        "mean_tokens": statistics.mean(known) if known else None,
        "median_s": statistics.median(elapsed), "mean_s": statistics.mean(elapsed),
        "errors": dict(Counter(error for row in rows for error in row["errors"])),
    }
    if hits:
        metrics.update(source_hits=sum(hits), source_attempts=len(hits))
    return metrics


def fingerprint() -> dict:
    files = [*ROOT.glob("*.py"), *CASES_PATH.parent.glob("*.py"), CASES_PATH, ROOT / "data/shop.sql",
             ROOT / "data/rules.md", ROOT / "data/courses.md"]
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


def run_batch(cases: list[dict], args) -> None:
    llm.configure()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    batch = f"{args.version}-{stamp}"
    for folder in ("results", "traces"):
        (ROOT / folder).mkdir(exist_ok=True)
    meta = {"batch": batch, "version": args.version, "repeat": args.repeat,
            "model": os.environ["LLM_MODEL"], "stream": False,
            "case_ids": [case["id"] for case in cases], "files": fingerprint()}
    print(f"{batch} · {len(cases) * args.repeat} попыток", flush=True)
    rows = []
    summary = ROOT / "results" / f"{batch}.json"
    summary.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    with (ROOT / "results" / f"{batch}.jsonl").open("x", encoding="utf-8") as results, \
         (ROOT / "traces" / f"{batch}.jsonl").open("x", encoding="utf-8") as traces:
        for repeat in range(1, args.repeat + 1):
            for case in cases:
                run_id = f"{batch}-{case['id']}-{repeat}"
                row = run_once(case)
                turns = row.pop("turns")
                row.update(run_id=run_id, case_id=case["id"], repeat=repeat, version=args.version,
                           steps=sum(t["steps"] for t in turns), passed=not row["errors"])
                if source := case["expected"].get("source"):
                    row["source_hit"] = any(
                        source in tool.get("sources", [])[:3]
                        for turn in turns for step in turn["events"] for tool in step["tools"]
                    )
                rows.append(row)
                print(json.dumps(dict(row, turns=turns), ensure_ascii=False), file=traces, flush=True)
                print(json.dumps(row, ensure_ascii=False), file=results, flush=True)
                print(case["id"], repeat, ", ".join(row["errors"]) or "OK",
                      f'{row["elapsed_s"]:.2f} s', flush=True)
    meta["metrics"] = summarize(rows)
    summary.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta["metrics"], ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="Запустить выбранные сценарии на учебном API")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--suite", help="Группа сценариев, например core")
    selection.add_argument("--cases", nargs="+", help="Например C01 C05 C08")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--version", default="current")
    args = parser.parse_args()
    if args.repeat < 1 or not re.fullmatch(r"[A-Za-z0-9_-]+", args.version):
        parser.error("Проверь число повторов и имя версии")
    cases = load_cases()
    if args.suite:
        cases = [case for case in cases if case["suite"] == args.suite]
    if args.cases:
        cases = [case for case in cases if case["id"] in args.cases]
        if len(cases) != len(args.cases):
            parser.error("Неизвестный или повторный ID")
    if not cases:
        parser.error("Для выбранной группы нет сценариев")
    if args.run:
        run_batch(cases, args)
    else:
        print(f"Проверен формат {len(cases)} сценариев. Модель не запускалась.")


if __name__ == "__main__":
    main()

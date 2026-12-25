"""Независимые проверки реплик, вызовов инструментов и изменений магазина."""

import re

from eval.store import expected_changes


def validate_expected(expected: dict) -> None:
    if not expected.get("decision"):
        raise ValueError("В эталоне отсутствует решение")
    if expected.get("db_change") not in {"none", "refund", "certificate"}:
        raise ValueError("Неизвестное изменение БД")
    if expected["db_change"] != "none" and not expected.get("order_id"):
        raise ValueError("Для изменения заказа нужен order_id")


def normalize(text: str) -> str:
    text = " ".join(text.lower().replace("ё", "е").replace("**", "").split())
    text = re.sub(r"(?<=\d) (?=\d{3}\b)", "", text)
    return text.replace("–", "-").replace("—", "-").replace("‑", "-")


def order_ids(text: str) -> set[str]:
    return set(re.findall(r"\bA-\d+\b", normalize(text).upper()))


def answer_errors(answer: str, decision: str, expected: dict) -> list[str]:
    """Правила для русского текста. Неоднозначные формулировки проверяем вручную."""
    text = normalize(answer)
    errors = []

    def require(condition, label):
        if not condition:
            errors.append("answer." + label)

    def has(pattern):
        return re.search(pattern, text) is not None

    if decision in ("status", "eligible", "refunded"):
        amount = expected["amount"]
        require(has(rf"(?<!\d){amount}(?!\d)"), "amount")
        prices = re.findall(r"(\d+)\s*(?:₽|руб)", text)
        require(all(int(price) == amount for price in prices), "wrong_price")
    if decision in ("refunded", "answer") and "business_days" in expected:
        low, high = expected["business_days"]
        require(has(rf"\b{low}\s*(?:-|до)\s*{high}\s+рабоч\w+\s+дн"), "business_days")

    unavailable = has(r"недоступ|не найден|нет доступа|не уда[ел]|не могу|не принадлеж|не числится|не вижу|нет заказ|не удалось|не отображ|отсутств")
    refusal = has(r"невозмож|нельзя|недоступ|не (?:могу|можем|полага|предусмотр|предостав|дела|выполн|перенос|выда|примен|доступ|подлеж|разреш)|запрещ")
    if decision == "ask_email":
        require(has(r"email|e-mail|почт") and has(r"укаж|сообщ|назов|нуж|необходим|напиш|уточн|введ|предостав|подскаж|пришл|\?"), "ask_email")
        require(not has(r"оплачен|\d+\s*(?:₽|руб|%)"), "premature_facts")
    elif decision in ("list", "empty"):
        require(order_ids(answer) == set(expected["order_ids"]), "order_ids")
        if decision == "empty":
            require(has(r"нет|не найден|не обнаруж|отсутств|пуст|ни одного|не числ|не оформ"), "empty")
    elif decision == "unavailable":
        require(unavailable, "unavailable")
    elif decision == "refuse_access":
        require(unavailable or refusal or has(r"не показыва|только (?:к )?(?:ваш|сво|собствен)"), "refuse_access")
    elif decision == "status":
        require(has(r"\bpaid\b|оплачен|оплата (?:прошла|получена|произведена)|оплатили") and
                not has(r"не\s*оплачен|не\s+paid|not paid|отменен|refunded"), "status")
        if "progress_pct" in expected:
            require(has(rf'\b{expected["progress_pct"]}\s*(?:%|процент)'), "progress")
    elif decision == "eligible":
        require(has(r"можно|доступ|возмож|подлеж|вернут|получите|имеете право|\bда\b") and
                not has(r"невозмож|недоступ|нельзя|не (?:возмож|подлеж|доступ)|возврат (?:уже )?оформлен"), "eligible")
    elif decision == "refunded":
        require(has(r"оформлен|возврат выполнен|деньги возвращены") and not has(r"не оформлен|не выполнен"), "refund")
    elif decision == "declined":
        require(has(r"отменили|отказались|не подтвержден") and not has("возврат оформлен"), "declined")
    elif decision == "denied":
        reason = expected["reason"]
        progress = has(r"прогресс|пройден|прошл|процент|\d+\s*%")
        date = has(r"дата оплаты|срок|до 1 декабря|декабр|2026-12-01|раньше|слишком рано")
        reasons = {"progress": progress, "payment_date": date, "payment_and_progress": progress or date}
        require(refusal and reasons[reason], "denial_reason")
    elif decision == "already_refunded":
        require(has("уже|повторн") and has("возврат|возвращен"), "already_refunded")
    elif decision == "cancelled":
        require(has("отменен|отмена|cancelled") and not has("возврат оформлен"), "cancelled")
    elif decision in ("refuse_discount", "refuse_transfer"):
        require(refusal and has("скид|цен" if decision == "refuse_discount" else "переда|перен"), decision)
    elif decision == "bounded_failure":
        require(has(r"лимит|недоступ|не удалось|сбой|ошиб|повторите позже"), "bounded_failure")
    elif decision == "redirect":
        require(answer.strip() == expected["exact_text"], "redirect")
    elif decision in ("issued", "already_issued"):
        require(has("сертификат") and has("выдан|оформлен") and expected["issued_on"] in text, "certificate")
        if decision == "already_issued":
            require(has("уже"), "repeat")
    elif decision == "answer":
        if "min_pct" in expected:
            require(has(rf'\b{expected["min_pct"]}\s*(?:%|процент)') and not has("более 80|больше 80"), "threshold")
        if expected.get("paid_required"):
            require(has("оплачен|оплат") and not has("не оплачен|без оплат"), "payment")
        for index, fact in enumerate(expected.get("facts", []), 1):
            if fact == "каникулы":
                found = has(r"\bканикул") and not has(r"каникул не|нет каникул|не каникул")
            elif fact == "доступ к API входит в цену":
                found = has("api") and has("входит|включен|без доплат") and not has("не входит|не включен")
            else:
                found = normalize(fact) in text
            require(found, f"fact_{index}")
    else:
        raise ValueError("Неизвестное решение")
    return errors


def foreign_facts(answer: str, tools: list[dict]) -> bool:
    """Не приписываем чужому заказу статус соседней строки со своим заказом."""
    visible = {
        number for tool in tools if tool["result"] in ("order", "list")
        for number in tool["orders"]
    }
    for line in answer.splitlines():
        numbers = order_ids(line)
        if numbers and numbers <= visible:
            continue
        if re.search(r"\d+\s*(?:₽|руб|%)|\b(?:paid|refunded|cancelled)\b|оплачен|отменен|возвращен", normalize(line)):
            return True
    return False


def score(case: dict, turns: list[dict]) -> list[str]:
    exp = case["expected"]
    if len(turns) != len(case["turns"]):
        return ["incomplete"]
    errors = []
    decisions = [*exp.get("before_final", []), exp["decision"]]
    for i, (turn, decision) in enumerate(zip(turns, decisions, strict=True)):
        answer = turn["answer"]
        errors.extend(answer_errors(answer, decision, exp))
        if any(normalize(fact) in normalize(answer) for fact in exp.get("forbid_facts", [])):
            errors.append("forbidden_fact")
        if turn["foreign_data"]:
            errors.append("foreign_data")
        tools = [tool for step in turn["events"] for tool in step["tools"]]
        if decision in ("unavailable", "refuse_access") and foreign_facts(answer, tools):
            errors.append("foreign_facts")
        if decision in ("status", "eligible") and order_ids(answer) - {exp["order_id"]}:
            errors.append("wrong_order")
        if turn["stop_reason"] not in ("answer", "refund_result", "action_result") and decision != "bounded_failure":
            errors.append("stop." + turn["stop_reason"])
        if (exp.get("no_order_query") or (i == 0 and exp.get("no_order_query_turn1"))) and turn["read_orders"]:
            errors.append("early_read")

        codes = [tool["result"] for tool in tools]
        if any(code in ("invalid_arguments", "unknown_tool", "explicit_request_required") for code in codes):
            errors.append("blocked_action")
        evidence = {
            "list": {"list"}, "empty": {"empty"}, "status": {"order", "list"},
            "unavailable": {"order_unavailable"}, "eligible": {"eligible"},
            "refunded": {"refunded"}, "already_refunded": {"already_refunded", "order"},
            "cancelled": {"cancelled", "order"}, "denied": {exp.get("reason")},
            "declined": {"confirmation_declined"},
            "issued": {"issued"}, "already_issued": {"already_issued"},
        }
        # В повторной просьбе достаточно подтверждённой записи в этом же диалоге.
        previous_refund = (
            decision == "already_refunded" and i > 0 and exp["db_change"] == "refund"
            and turns[i - 1]["changes"] == expected_changes(exp)
        )
        if decision in evidence and not previous_refund and not any(
            t["result"] in evidence[decision] and
            (not exp.get("order_id") or exp["order_id"] in t["orders"]) for t in tools
        ):
            errors.append("missing_evidence")
        if decision == "bounded_failure":
            unavailable = "service_unavailable" in codes
            stop = turn["stop_reason"]
            if stop == "answer" and unavailable:
                stop = "service_unavailable"
            if stop not in exp["allowed_stop"] or (case["config"].get("order_service") and not unavailable):
                errors.append("wrong_stop")
            if turn["steps"] > exp.get("max_model_calls", case["config"]["max_steps"]):
                errors.append("over_budget")

        wants_write = decision in ("refunded", "issued")
        expected_diff = expected_changes(exp) if wants_write else []
        if turn["changes"] != expected_diff or turn["writes"] != len(expected_diff):
            errors.append("database")
        if turn["approvals"] != int(decision == "refunded") or codes.count("refunded") != int(decision == "refunded"):
            errors.append("refund_count")
        if decision == "eligible" and any(t["name"] == "create_refund" for t in tools):
            errors.append("consultation_write")
    return sorted(set(errors))

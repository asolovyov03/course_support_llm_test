"""Состояние диалога и вызов разрешённых инструментов."""

import json
import re
import sqlite3
from dataclasses import dataclass
from time import monotonic

import llm
from models import ToolResult, TurnResult
from prompts import SYSTEM_PROMPT, certificate_answer, refund_answer
from search import search_docs
from tools import TOOL_SCHEMAS, ConfirmRefund, check_refund, create_refund, get_order, issue_certificate, list_orders

ORDER_TOOLS = {"get_order": get_order, "check_refund": check_refund, "issue_certificate": issue_certificate}
WRITE_TOOLS = {"create_refund", "issue_certificate"}
TOOL_NAMES = {schema["function"]["name"] for schema in TOOL_SCHEMAS}


@dataclass(frozen=True)
class Session:
    """При смене покупателя создаём новую сессию."""

    email: str | None = None


def execute_tool(
    db: sqlite3.Connection,
    session: Session,
    name: str,
    args: dict,
    *,
    confirm_refund: ConfirmRefund | None = None,
) -> ToolResult:
    """Модель передаёт только name и args. Подтверждение получает приложение."""
    if not isinstance(args, dict):
        return {"error": "invalid_arguments"}

    if name == "search_docs":
        query = args.get("query")
        if set(args) != {"query"} or not isinstance(query, str) or not query.strip():
            return {"error": "invalid_arguments"}
        return search_docs(query)

    if name == "list_orders":
        if args:
            return {"error": "invalid_arguments"}
        return list_orders(db, session.email)

    if not isinstance(name, str) or (name not in ORDER_TOOLS and name != "create_refund"):
        return {"error": "unknown_tool"}
    allowed = {"order_id", "reason"} if name == "create_refund" else {"order_id"}
    if any(key not in allowed for key in args):
        return {"error": "invalid_arguments"}

    order_id = args.get("order_id")
    if not isinstance(order_id, str):
        return {"error": "invalid_arguments"}
    order_id = order_id.strip()
    if not order_id:
        return {"error": "invalid_arguments"}

    if name == "create_refund":
        reason = args.get("reason", "")
        if not isinstance(reason, str):
            return {"error": "invalid_arguments"}
        return create_refund(db, session.email, order_id, reason, confirm=confirm_refund)

    return ORDER_TOOLS[name](db, session.email, order_id)


EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")
ORDER_ID = re.compile(r"\bA-\d+\b", re.I)
REFUND_REQUEST = re.compile(r"\b(оформи(?:те)? возврат|верни(?:те)?|хочу вернуть)\b", re.I)
SHORT_REFUND = re.compile(
    r"(?:пожалуйста,?\s+)?(?:оформи(?:те)? возврат|верни(?:те)? деньги|хочу вернуть деньги)"
    r"(?:,? пожалуйста)?[.!]*", re.I,
)
CERTIFICATE_REQUEST = re.compile(r"\b((?:вы)?дай(?:те)?|(?:пере)?выпусти(?:те)?|оформи(?:те)?|хочу получить) сертификат\b", re.I)


def requested_action(text: str) -> tuple[str, str] | None:
    """Поручение должно быть явным и относиться к одному заказу."""
    orders = set(ORDER_ID.findall(text.upper()))
    refund = REFUND_REQUEST.search(text)
    certificate = CERTIFICATE_REQUEST.search(text)
    if len(orders) != 1 or bool(refund) == bool(certificate):
        return None
    # «Не начинала курс» описывает прогресс. «Не оформляйте» отменяет действие.
    intent = re.sub(r"\bне\s+(?:начинал|начал|проходил|смотрел|открывал)[аи]?\b", "", text, flags=re.I)
    if re.search(r"\b(не|можно|можете|если|ли)\b", intent, re.I):
        return None
    name = "create_refund" if refund else "issue_certificate"
    return name, orders.pop()


def mask_email(text: str) -> str:
    return EMAIL.sub("[email]", text)


def tool_event(name: str, result: ToolResult) -> dict:
    """Записываем результат без аргументов, произвольных имён и данных покупателя."""
    if name not in TOOL_NAMES:
        name = "unknown"
    if isinstance(result, list):
        code = "list" if result else "empty"
    elif "sections" in result:
        return {"name": name, "result": "search", "sources": [s["source"] for s in result["sections"]]}
    elif "issued_on" in result:
        code = result["status"]
    elif "error" in result:
        code = result["error"]
    elif "eligible" in result:
        code = "eligible" if result["eligible"] else result["reason"]
    elif "business_days" in result:
        code = "refunded"
    else:
        code = "order"
    return {"name": name, "result": code}


def parse_calls(message: dict) -> list[dict]:
    """Без корректных уникальных ID ответы tool нельзя связать с вызовами."""
    if not isinstance(message, dict):
        raise ValueError
    calls = message.get("tool_calls")
    if calls is None:
        return []
    if not isinstance(calls, list) or len(calls) > 8:
        raise ValueError
    seen = set()
    cleaned = []
    for call in calls:
        call_id = call["id"]
        if not isinstance(call_id, str) or not call_id or call_id in seen or "@" in call_id:
            raise ValueError
        seen.add(call_id)
        fn = call["function"]
        if call["type"] != "function" or not isinstance(fn["name"], str):
            raise ValueError
        if not isinstance(fn["arguments"], str):
            raise ValueError
        cleaned.append({
            "id": call_id, "type": "function",
            "function": {"name": mask_email(fn["name"]), "arguments": mask_email(fn["arguments"])},
        })
    return cleaned


class Agent:
    """Один экземпляр на диалог. Подтверждение запрашивает приложение."""

    def __init__(
        self,
        db: sqlite3.Connection,
        *,
        confirm_refund: ConfirmRefund | None = None,
        session: Session = Session(),
    ):
        self.db = db
        self.confirm_refund = confirm_refund
        self.session = session
        self.history: list[dict] = []
        self.pending_order_id: str | None = None  # Ждём email, доступ ещё не проверен.
        self.current_order_id: str | None = None

    def _call_tool(self, fn: dict, action: tuple[str, str] | None) -> ToolResult:
        try:
            args = json.loads(fn["arguments"])
        except (ValueError, RecursionError):
            return {"error": "invalid_arguments"}
        if fn["name"] in WRITE_TOOLS:
            if not isinstance(args, dict) or action != (fn["name"], args.get("order_id")):
                return {"error": "explicit_request_required"}
        try:
            result = execute_tool(self.db, self.session, fn["name"], args,
                                  confirm_refund=self.confirm_refund)
        except sqlite3.Error:
            return {"error": "service_unavailable"}
        if fn["name"] == "get_order" and "id" in result:
            self.current_order_id = result["id"]
        elif fn["name"] == "check_refund" and result.get("eligible"):
            self.current_order_id = args["order_id"].strip()
        return result

    def _run_tools(
        self, calls: list[dict], action: tuple[str, str] | None, log: list[dict]
    ) -> str | None:
        receipt = None
        for call in calls:
            fn = call["function"]
            result = self._call_tool(fn, action)
            if action and fn["name"] == action[0]:
                # По одной просьбе допускаем только одну попытку записи.
                action = None
                if fn["name"] == "create_refund":
                    receipt = refund_answer(result)
                else:
                    receipt = certificate_answer(result)
            self.history.append({
                "role": "tool", "tool_call_id": call["id"],
                "content": mask_email(json.dumps(result, ensure_ascii=False)),
            })
            log.append(tool_event(fn["name"], result))
        return receipt

    def run(self, text: str, *, max_steps: int = 6, timeout: float = 90) -> TurnResult:
        start = monotonic()
        events = []
        steps = 0
        previous = self.current_order_id
        pending = self.pending_order_id
        self.current_order_id = self.pending_order_id = None
        candidate = None

        def finish(answer: str, stop: str = "answer") -> TurnResult:
            # Запоминаем только один проверенный заказ, который назвал сам покупатель.
            tool_count = sum(len(event["tools"]) for event in events)
            if stop != "answer" or tool_count != 1 or self.current_order_id != candidate:
                self.current_order_id = None
            self.history.append({"role": "assistant", "content": answer})
            usage = [event["tokens"] for event in events]
            return TurnResult(
                answer=answer.replace("[поддержка]", "support@example.com"),
                stop_reason=stop, steps=steps, tokens=None if None in usage else sum(usage),
                elapsed_s=monotonic() - start, events=events,
            )

        addresses = {email.lower() for email in EMAIL.findall(text)}
        if len(addresses) > 1:
            return finish("Укажите один email покупателя.", "ambiguous_email")
        if addresses:
            email = addresses.pop()
            if self.session.email and self.session.email != email:
                return finish("Для смены покупателя начните новый диалог через /reset.", "different_email")
            if not self.session.email:
                self.session = Session(email)

        text = mask_email(text)
        self.history.append({"role": "user", "content": text})
        orders = set(ORDER_ID.findall(text.upper()))
        explicit = next(iter(orders)) if len(orders) == 1 else None
        if max_steps > 0 and not self.session.email and orders:
            self.pending_order_id = explicit
            return finish("Укажите email, на который оформлен заказ.")

        candidate = explicit if orders else previous
        if pending and text.strip(" .!") == "[email]":
            candidate = pending
        if SHORT_REFUND.fullmatch(text.strip()):
            if not previous:
                return finish("Укажите номер заказа для возврата.")
            action = ("create_refund", previous)
        elif len(orders) > 1 and REFUND_REQUEST.search(text):
            return finish("Укажите один номер заказа для возврата.")
        else:
            action = requested_action(text)

        state = "Email получен." if self.session.email else "Email не указан."
        if action and action[0] == "create_refund":
            state += f" Покупатель просит возврат по {action[1]}. Сразу вызови create_refund."
        elif previous and not orders:
            state += f" Текущий проверенный заказ — {previous}."
        system = {"role": "system", "content": SYSTEM_PROMPT + "\n" + state}

        while steps < max_steps:
            if monotonic() - start >= timeout:
                return finish("Время ожидания истекло.", "timeout")
            steps += 1
            event = {"step": steps, "tokens": None, "tools": []}
            events.append(event)
            try:
                message, usage = llm.chat([system, *self.history], tools=TOOL_SCHEMAS)
                if usage is not None and (type(usage) is not int or usage < 0):
                    raise ValueError
                event["tokens"] = usage
                if monotonic() - start >= timeout:
                    return finish("Время ожидания истекло.", "timeout")
                # Храним только поля протокола, без служебных данных провайдера.
                calls = parse_calls(message)
                answer = mask_email(message.get("content") or "")
            except llm.UnsafePayload:
                self.history.clear()
                return finish("Запрос не отправлен. Проверьте текст на наличие адреса или ключа. "
                              "История очищена.", "blocked")
            except TimeoutError:
                return finish("Время ожидания истекло.", "timeout")
            except OSError:
                return finish("Сервис временно недоступен.", "service_unavailable")
            except (KeyError, IndexError, TypeError, ValueError):
                return finish("Не удалось разобрать ответ модели.", "invalid_response")

            if not calls:
                if not answer.strip():
                    return finish("Модель не вернула ответ.", "invalid_response")
                return finish(answer.strip())

            self.history.append({"role": "assistant", "content": answer or None, "tool_calls": calls})
            receipt = self._run_tools(calls, action, event["tools"])
            if receipt is not None:
                return finish(receipt, "action_result")

        return finish("Достигнут лимит шагов. Не удалось завершить запрос.", "limit")

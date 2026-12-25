"""Проверка учебного Chat Completions API на фиктивном заказе. Python 3.10+."""
import json
import time
from urllib.error import HTTPError, URLError

from llm import UnsafePayload, chat, configure


TOOL = {
    "type": "function",
    "function": {
        "name": "demo_amount",
        "description": "Узнать оплаченную сумму учебного заказа в рублях.",
        "parameters": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
            "additionalProperties": False,
        },
    },
}


def main():
    configure()
    messages = [{"role": "user", "content": "Вызови demo_amount для заказа TEST-7. "
                 "Получив результат, ответь только суммой в рублях цифрами без пробелов."}]
    started = time.monotonic()
    reply, first = chat(messages, [TOOL])
    calls = reply.get("tool_calls") or []
    if len(calls) != 1:
        raise SystemExit("Ожидался один tool_call. Проверь модель, её настройки и поддержку tools.")
    call = calls[0]
    function = call["function"]
    if (not call.get("id") or function["name"] != "demo_amount"
            or json.loads(function["arguments"]) != {"order_id": "TEST-7"}):
        raise SystemExit("Имя инструмента, ID вызова или аргументы не прошли проверку.")
    messages.append({"role": "assistant", "content": reply.get("content"), "tool_calls": calls})
    messages.append({"role": "tool", "tool_call_id": call["id"], "content": '{"amount": 7341}'})
    answer, second = chat(messages)
    if answer.get("tool_calls") or (answer.get("content") or "").strip() != "7341":
        raise SystemExit("Вызов получен, но финальный ответ не совпал с ожидаемыми цифрами.")
    if not all(isinstance(n, int) and n > 0 for n in (first, second)):
        raise SystemExit("Обмен работает, но нет полного usage.total_tokens. Проверь учёт расхода.")
    print(f"Два запроса заняли {time.monotonic() - started:.2f} с.")
    print(f"Вызов, аргументы и ответ верны. Всего токенов — {first + second}.")


if __name__ == "__main__":
    try:
        main()
    except UnsafePayload:
        raise SystemExit("Запрос остановлен до отправки. Проверь настройки и содержимое запроса.") from None
    except HTTPError as error:
        raise SystemExit(f"HTTP {error.code}. Проверь адрес, доступ, имя модели и формат запроса.") from None
    except (URLError, TimeoutError, OSError):
        raise SystemExit("Нет ответа сервера. Проверь сеть, адрес и доступность API.") from None
    except (KeyError, ValueError, TypeError, IndexError, AttributeError):
        raise SystemExit("Проверь URL и совместимость ответа с форматом Chat Completions.") from None

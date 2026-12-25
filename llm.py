"""Клиент Chat Completions. Импорт модуля не выполняет сетевых запросов."""

import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


def configure() -> None:
    """Загрузить три настройки из окружения или локального .env без запуска shell."""
    keys = ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY")
    path = Path(__file__).with_name(".env")
    # Не соединяем ключ одного сервера с адресом другого из окружения.
    if not any(os.getenv(key) for key in keys) and path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            name, value = name.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            if name in keys and value:
                os.environ[name] = value

    missing = [key for key in keys if not os.getenv(key, "").strip()]
    if missing:
        raise SystemExit("Задай все параметры в одном месте (.env или окружение). Не хватает "
                         + ", ".join(missing))
    try:
        base = urlsplit(os.environ["LLM_BASE_URL"].strip())
        if (base.scheme not in ("http", "https") or not base.hostname or base.username is not None
                or base.query or base.fragment or base.path.rstrip("/").endswith("/chat/completions")):
            raise ValueError
    except ValueError:
        raise SystemExit("Проверь LLM_BASE_URL. Укажи базовый URL без ключа и /chat/completions.") from None


class UnsafePayload(ValueError):
    """Запрос остановлен до отправки на сервер."""


class NoRedirect(HTTPRedirectHandler):
    """Не пересылать заголовок авторизации по новому адресу."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def chat(messages, tools=None):
    payload = {"model": os.environ["LLM_MODEL"], "messages": messages, "stream": False}
    if tools:
        payload["tools"] = tools
    body = json.dumps(payload, ensure_ascii=False)
    key = os.environ["LLM_API_KEY"]
    # Сравниваем с тем, как ключ выглядел бы в JSON внутри текста сообщения.
    encoded_key = json.dumps(key, ensure_ascii=False)[1:-1]
    if "@" in body or encoded_key in json.dumps(messages, ensure_ascii=False):
        raise UnsafePayload("В теле запроса найден возможный адрес или ключ.")
    base = os.environ["LLM_BASE_URL"].strip().rstrip("/")
    request = Request(
        base + "/chat/completions",
        data=body.encode(),
        headers={"Authorization": "Bearer " + key,
                 "Content-Type": "application/json"},
    )
    with build_opener(NoRedirect()).open(request, timeout=90) as response:
        result = json.load(response)
    if not isinstance(result, dict) or not isinstance(result.get("usage") or {}, dict):
        raise ValueError("Некорректный ответ API")
    tokens = (result.get("usage") or {}).get("total_tokens")
    return result["choices"][0]["message"], tokens

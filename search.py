"""Поиск по разделам двух небольших Markdown-файлов магазина."""

import re

from database import DATA_DIR
from models import SearchResult


def load_documents() -> dict[str, str]:
    return {
        name: (DATA_DIR / name).read_text(encoding="utf-8")
        for name in ("rules.md", "courses.md")
    }


ALIASES = {
    "линукс": "linux", "питон": "python", "пайтон": "python", "докер": "docker",
    "гит": "git", "кубернетес": "kubernetes", "длительность": "длится",
    "преподает": "преподаватель", "ведет": "преподаватель",
}


def terms(text: str) -> set[str]:
    """Сравниваем начала слов, чтобы «сертификат» и «сертификата» совпадали."""
    words = re.findall(r"[а-яa-z0-9]+", text.lower().replace("ё", "е"))
    result = set()
    for word in words:
        word = ALIASES.get(word, word)
        if word in {"кто", "где", "как", "для", "что", "сколько", "какой", "курс", "курса", "курсе"}:
            continue
        if word.startswith(("верн", "возвр", "деньг")):
            result.add("возвр")
        elif len(word) >= 3 or word == "ии":
            result.add(word[:5])
    return result


def search_docs(query: str) -> SearchResult:
    """Совпадение в заголовке весит больше совпадения в тексте."""
    wanted = terms(query)
    matches = []
    for filename, document in load_documents().items():
        for section in document.split("\n## ")[1:]:
            title, body = section.split("\n", 1)
            score = 4 * len(wanted & terms(title)) + len(wanted & terms(body))
            if score:
                matches.append((score, {"source": f"{filename}#{title}", "text": body.strip()}))

    matches.sort(key=lambda item: item[0], reverse=True)
    if not matches:
        return {"sections": []}
    # При точном совпадении не отправляем модели случайные упоминания из других курсов.
    best = matches[0][0]
    return {"sections": [part for score, part in matches[:3] if score * 2 >= best]}

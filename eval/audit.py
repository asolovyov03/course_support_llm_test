"""Сверка сохранённых результатов и журналов без повторного вызова модели."""

import argparse
import json
from pathlib import Path

from eval.runner import ROOT, load_cases, summarize
from eval.scorers import score


def total(values):
    return None if None in values else sum(values)


def audit(summary_path: Path, *, rescore: bool = False) -> None:
    meta = json.loads(summary_path.read_text(encoding="utf-8"))
    batch = meta["batch"]
    expected = {
        f"{batch}-{case}-{repeat}"
        for case in meta["case_ids"] for repeat in range(1, meta["repeat"] + 1)
    }
    rows = []
    cases = {c["id"]: c for c in load_cases()} if rescore else {}
    reviewed = []
    traces = (ROOT / "traces" / f"{batch}.jsonl").read_text(encoding="utf-8")
    results = summary_path.with_suffix(".jsonl").read_text(encoding="utf-8")
    if "@" in traces or "@" in results:
        raise ValueError("В журнале найден возможный email")
    for result, trace in zip(results.splitlines(), traces.splitlines(), strict=True):
        row = json.loads(result)
        record = json.loads(trace)
        turns = record.pop("turns")
        run_id = row["run_id"]
        if (record != row or run_id not in expected
                or run_id != f'{batch}-{row["case_id"]}-{row["repeat"]}'):
            raise ValueError(f"Несогласованный или повторный результат {run_id}")
        expected.remove(run_id)
        if row["passed"] != (not row["errors"]) or (not turns and row["passed"]):
            raise ValueError(f"Неверный признак успеха {run_id}")
        for turn in turns:
            events = turn["events"]
            if [event["step"] for event in events] != list(range(1, turn["steps"] + 1)):
                raise ValueError(f"Неполные шаги {run_id}")
            if turn["tokens"] != total([e["tokens"] for e in events]):
                raise ValueError(f"Расхождение расхода по шагам {run_id}")
        if turns and row["tokens"] != total([t["tokens"] for t in turns]):
            raise ValueError(f"Расхождение расхода по репликам {run_id}")
        if row["steps"] != sum(t["steps"] for t in turns):
            raise ValueError(f"Расхождение числа вызовов {run_id}")
        rows.append(row)
        if rescore:
            case = cases[row["case_id"]]
            # Точный адрес поддержки замаскирован в журнале, его проверку не повторяем.
            errors = row["errors"]
            if turns and "exact_text" not in case["expected"]:
                errors = score(case, turns)
            if errors != row["errors"]:
                print(run_id, row["errors"], "→", errors)
            reviewed.append(dict(row, errors=errors, passed=not errors))
    if expected:
        raise ValueError(f"Отсутствуют попытки ({len(expected)})")
    if meta.get("metrics") != summarize(rows):
        raise ValueError("Метрики в сводке расходятся с результатами")
    print(f"{batch} · совпали {len(rows)} результатов и журналов, шаги, токены и метрики")
    if rescore:
        print(json.dumps(summarize(reviewed), ensure_ascii=False, indent=2))
        # Сравниваем версии на одинаковых группах, даже если полный набор вырос.
        groups = {}
        for row in reviewed:
            suite = cases[row["case_id"]]["suite"]
            groups.setdefault(suite, []).append(row)
        for suite, attempts in groups.items():
            stats = summarize(attempts)
            print(f'{suite}: {stats["passed"]}/{stats["attempts"]} · '
                  f'токенов {stats["known_tokens"]} · медиана {stats["median_s"]:.2f} с')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summaries", nargs="+", type=Path, help="Файлы results/*.json")
    parser.add_argument("--rescore", action="store_true", help="Повторить проверку по журналам без сети")
    args = parser.parse_args()
    for path in args.summaries:
        audit(path, rescore=args.rescore)

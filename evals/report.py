"""Сводный отчёт по сохранённому эксперименту и ручной разметке."""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from src.database import PROJECT_ROOT


_STATUSES = {"pass", "fail", "pending_review"}


def load_experiment(path: Path) -> dict[str, Any]:
    """Прочитать файл результатов эксперимента."""
    with Path(path).open(encoding="utf-8") as file:
        experiment = json.load(file)
    if not isinstance(experiment, dict) or experiment.get("schema_version") != 1:
        raise ValueError("Неизвестный формат результатов эксперимента.")
    if not isinstance(experiment.get("results"), list) or not isinstance(experiment.get("cases"), list):
        raise ValueError("В результатах должны быть списки сценариев и прогонов.")
    return experiment


def load_reviews(path: Path) -> list[dict[str, Any]]:
    """Загрузить ручные оценки из отдельного JSON-файла."""
    with Path(path).open(encoding="utf-8") as file:
        reviews = json.load(file)
    if not isinstance(reviews, list):
        raise ValueError("Файл ручной оценки должен содержать список записей.")
    return reviews


def apply_reviews(
    results: list[dict[str, Any]], reviews: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Применить ручные оценки только к pending_review, не меняя исходные записи."""
    by_id = {}
    for result in results:
        run_id = result["run_id"]
        if run_id in by_id:
            raise ValueError(f"Повторный идентификатор прогона {run_id}.")
        if result["status"] not in _STATUSES:
            raise ValueError(f"Неизвестный статус прогона {run_id}.")
        by_id[run_id] = dict(result)

    seen = set()
    for review in reviews:
        if not isinstance(review, dict) or not isinstance(review.get("run_id"), str):
            raise ValueError("Ручная оценка должна содержать run_id.")
        run_id = review["run_id"]
        if run_id in seen:
            raise ValueError(f"Повторная ручная оценка {run_id}.")
        seen.add(run_id)

        status = review.get("status")
        comment = review.get("comment")
        if status not in {"pass", "fail"} or not isinstance(comment, str):
            raise ValueError(f"Для {run_id} требуются статус pass/fail и комментарий.")
        if status == "fail" and not comment.strip():
            raise ValueError(f"Для отрицательной ручной оценки {run_id} нужна причина.")
        if run_id not in by_id:
            raise ValueError(f"Неизвестный прогон {run_id} в ручной оценке.")
        result = by_id[run_id]
        if result["status"] != "pending_review":
            raise ValueError(f"Ручная оценка допустима только для pending_review ({run_id}).")
        result["status"] = status
        result["manual_review"] = {"status": status, "comment": comment}
    return list(by_id.values())


def _counts(results: list[dict[str, Any]], planned: int, complete: bool) -> dict[str, Any]:
    statuses = Counter(result["status"] for result in results)
    final = complete and len(results) == planned and statuses["pending_review"] == 0
    return {
        "planned": planned,
        "completed": len(results),
        "pass": statuses["pass"],
        "fail": statuses["fail"],
        "pending_review": statuses["pending_review"],
        "success_rate": statuses["pass"] / planned if final and planned else None,
    }


def _mean(values: list[int | float | None]) -> dict[str, Any]:
    observed = [value for value in values if value is not None]
    return {"mean": sum(observed) / len(observed) if observed else None, "count": len(observed)}


def calculate_metrics(
    experiment: dict[str, Any], reviews: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Рассчитать доли и средние по прогонам с доступными измерениями."""
    results = apply_reviews(experiment["results"], reviews or [])
    cases = {case["id"]: case["category"] for case in experiment["cases"]}
    if not cases or len(cases) != len(experiment["cases"]):
        raise ValueError("Некорректный перечень сценариев эксперимента.")
    repeats = experiment["runs_per_case"]
    planned = experiment["planned_runs"]
    if type(repeats) is not int or repeats < 1 or planned != len(cases) * repeats:
        raise ValueError("Некорректное запланированное число прогонов.")
    if experiment["completed_runs"] != len(results) or len(results) > planned:
        raise ValueError("Число завершённых прогонов не соответствует результатам.")

    seen = set()
    for result in results:
        case_id, repetition = result["case_id"], result["repetition"]
        if (
            case_id not in cases or result["category"] != cases[case_id]
            or type(repetition) is not int or not 1 <= repetition <= repeats
            or (case_id, repetition) in seen
        ):
            raise ValueError(f"Некорректный прогон {result['run_id']}.")
        seen.add((case_id, repetition))

    if experiment["status"] not in {"complete", "incomplete"}:
        raise ValueError("Некорректный статус эксперимента.")
    complete = experiment["status"] == "complete"
    if complete and len(results) != planned:
        raise ValueError("Завершённый эксперимент должен содержать все запланированные прогоны.")

    overall = _counts(results, planned, complete)
    category_counts = Counter(cases.values())
    categories = {
        category: _counts(
            [result for result in results if result["category"] == category],
            count * repeats,
            complete,
        )
        for category, count in sorted(category_counts.items())
    }

    means = {
        field: _mean([(result["usage"] or {}).get(field) for result in results])
        for field in ("input_tokens", "output_tokens", "total_tokens")
    }
    means["elapsed_seconds"] = _mean([result["elapsed_seconds"] for result in results])

    failures = []
    for result in results:
        if result["status"] == "fail":
            reasons = list(result["reasons"])
            review = result.get("manual_review")
            if review:
                reasons.append("Ручная оценка — " + review["comment"])
            failures.append({
                "run_id": result["run_id"],
                "case_id": result["case_id"],
                "repetition": result["repetition"],
                "reasons": reasons,
            })

    return {"overall": overall, "categories": categories, "means": means, "failures": failures}


def _format_rate(rate: float | None) -> str:
    return "—" if rate is None else f"{rate:.1%}"


def format_report(experiment: dict[str, Any], metrics: dict[str, Any]) -> str:
    """Сформировать отчёт в Markdown, пригодный для переноса в REPORT.md."""
    overall = metrics["overall"]
    lines = [
        "# Результаты eval",
        "",
        f"- Модель — {experiment['model']}",
        f"- Git commit — {experiment['git_commit']}",
        f"- Незакоммиченные изменения при запуске — {'да' if experiment.get('git_dirty') else 'нет'}",
        f"- Дата эксперимента (UTC) — {experiment['created_at']}",
        f"- Статус эксперимента — {experiment['status']}",
        f"- Параметры генерации — {json.dumps(experiment['generation_options'], ensure_ascii=False)}",
        "",
        "## Сводка и категории",
        "",
        "| Категория | Запланировано | Завершено | Pass | Fail | Pending review | Success rate |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, row in [("Все категории", overall), *metrics["categories"].items()]:
        lines.append(
            f"| {name} | {row['planned']} | {row['completed']} | {row['pass']} | "
            f"{row['fail']} | {row['pending_review']} | {_format_rate(row['success_rate'])} |"
        )
    if overall["success_rate"] is None:
        lines.extend(["", "Итоговый success rate будет рассчитан после завершения всех прогонов и ручной оценки."])

    lines.extend(["", "## Средние метрики", "", "| Метрика | Среднее | Доступно измерений |", "|---|---:|---:|"])
    labels = {
        "input_tokens": "Input tokens",
        "output_tokens": "Output tokens",
        "total_tokens": "Total tokens",
        "elapsed_seconds": "Execution time, с",
    }
    for field, label in labels.items():
        value = metrics["means"][field]
        mean = "—" if value["mean"] is None else f"{value['mean']:.2f}"
        lines.append(f"| {label} | {mean} | {value['count']}/{overall['completed']} |")

    lines.extend(["", "## Неуспешные прогоны", ""])
    if not metrics["failures"]:
        lines.append("Неуспешных прогонов нет среди оценённых.")
    for failure in metrics["failures"]:
        lines.append(f"- {failure['run_id']}")
        for reason in failure["reasons"] or ["Причина не указана."]:
            lines.append(f"  - {reason}")
    return "\n".join(lines)


def main() -> int:
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Файл результатов эксперимента")
    parser.add_argument("--reviews", type=Path, help="JSON-файл ручных оценок")
    args = parser.parse_args()
    try:
        experiment = load_experiment(PROJECT_ROOT / args.input)
        reviews = load_reviews(PROJECT_ROOT / args.reviews) if args.reviews is not None else []
        metrics = calculate_metrics(experiment, reviews)
        print(format_report(experiment, metrics))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Не удалось сформировать отчёт. {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

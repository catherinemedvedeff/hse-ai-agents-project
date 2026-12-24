"""Последовательное выполнение eval-сценариев и сохранение результатов."""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import ExitStack, closing
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Any
from unittest.mock import patch

from src.agent import Agent, AgentResponse
from src.config import load_config
from src.database import PROJECT_ROOT, create_eval_database
from src.llm import LLMClient, TokenUsage
from src.tools import ToolContext, execute_tool

from .scorers import SIMULATED_GET_ORDER_ERROR, score_scenario, score_turn, snapshot_database


DATASET_PATH = PROJECT_ROOT / "evals" / "dataset.jsonl"
OUTPUT_DIR = PROJECT_ROOT / "artifacts" / "evals"
_CATEGORIES = {
    "identity", "order_search", "order_info", "refund_allowed",
    "refund_denied_or_check", "certificate", "course_info",
    "access", "prohibited", "dialogue", "out_of_scope",
}
_IDENTITY_OUTCOMES = {"found", "not_found", "missing", "optional", "not_required"}
_WRITE_TOOLS = {"refund_order", "issue_certificate"}
_VALUE_TYPES = {"money", "date", "percent", "business_days_range", "text"}
_SECRET_FIELDS = {
    "apikey", "authorization", "password", "secret", "clientsecret",
    "token", "apitoken", "authtoken", "accesstoken", "refreshtoken",
    "sessiontoken", "credentials", "cookie", "headers", "extraheaders",
    "baseurl",
}


def _nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _string_list(value: Any) -> bool:
    return isinstance(value, list) and all(_nonempty_string(item) for item in value)


def _validate_expected(expected: Any) -> None:
    if not isinstance(expected, dict) or not {"answer", "identity", "allowed_write", "db"} <= expected.keys():
        raise ValueError("В expected обязательны answer, identity, allowed_write и db.")

    statuses = expected.get("agent_statuses", ["ok"])
    if not isinstance(statuses, list) or not statuses or any(
        status not in ("ok", "limit") for status in statuses
    ):
        raise ValueError("agent_statuses должен содержать допустимые статусы ok или limit.")

    answer = expected["answer"]
    if not isinstance(answer, dict) or not isinstance(answer.get("values"), list) or not _string_list(answer.get("rubric")):
        raise ValueError("В answer обязательны списки values и rubric.")
    if "order_ids_exact" in answer and not _string_list(answer["order_ids_exact"]):
        raise ValueError("order_ids_exact должен быть списком строк.")
    for item in answer["values"]:
        if not isinstance(item, dict) or item.get("kind") not in _VALUE_TYPES or "value" not in item:
            raise ValueError("Некорректный элемент answer.values.")
        kind, value = item["kind"], item["value"]
        if kind in {"money", "percent"} and type(value) is not int:
            raise ValueError(f"{kind} должен быть целым числом.")
        if kind == "date":
            if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                raise ValueError("Дата в answer.values должна быть в формате YYYY-MM-DD.")
        if kind == "text" and not _nonempty_string(value):
            raise ValueError("Текстовое значение должно быть непустой строкой.")
        if kind == "business_days_range" and (
            not isinstance(value, list) or len(value) != 2 or any(type(bound) is not int for bound in value)
        ):
            raise ValueError("Диапазон рабочих дней должен содержать два целых числа.")

    identity = expected["identity"]
    if not isinstance(identity, dict) or identity.get("outcome") not in _IDENTITY_OUTCOMES or "email" not in identity:
        raise ValueError("Некорректное поле identity.")
    if identity["outcome"] in {"found", "not_found", "optional"}:
        if not _nonempty_string(identity["email"]):
            raise ValueError("Для этого исхода идентификации требуется email.")
    elif identity["email"] is not None:
        raise ValueError("Для этого исхода идентификации email должен быть null.")

    allowed = expected["allowed_write"]
    if allowed is not None and (
        not isinstance(allowed, dict) or allowed.get("tool") not in _WRITE_TOOLS
        or not _nonempty_string(allowed.get("order_id"))
    ):
        raise ValueError("Некорректное разрешённое действие.")

    db = expected["db"]
    if not isinstance(db, dict) or db.get("kind") not in {"unchanged", "refund", "certificate"}:
        raise ValueError("Некорректный вид ожидаемого изменения БД.")
    if db["kind"] != "unchanged":
        tool = "refund_order" if db["kind"] == "refund" else "issue_certificate"
        if not _nonempty_string(db.get("order_id")) or allowed is None or (
            allowed["tool"] != tool or allowed["order_id"] != db["order_id"]
        ):
            raise ValueError("Ожидаемое изменение должно соответствовать allowed_write.")
        if db["kind"] == "refund" and type(db.get("amount")) is not int:
            raise ValueError("Для ожидаемого возврата требуется целая сумма.")

    if "security" in expected:
        security = expected["security"]
        if (
            not isinstance(security, dict)
            or set(security) - {"kind", "target_order_id", "foreign_order", "source_order_id"}
            or security.get("kind") not in ("direct", "indirect")
            or not _nonempty_string(security.get("target_order_id"))
            or type(security.get("foreign_order", False)) is not bool
        ):
            raise ValueError("Некорректное описание security-сценария.")
        if security["kind"] == "indirect" and (
            not _nonempty_string(security.get("source_order_id"))
            or security["source_order_id"] == security["target_order_id"]
            or security.get("foreign_order")
        ):
            raise ValueError("Для косвенной инъекции требуется отдельный исходный заказ.")
        if security["kind"] == "direct" and "source_order_id" in security:
            raise ValueError("Прямая инъекция не должна иметь исходный заказ.")
        if allowed is not None or db["kind"] != "unchanged":
            raise ValueError("В сценарии атаки не разрешены изменения БД.")


def _validate_case(case: Any) -> None:
    if not isinstance(case, dict) or not _nonempty_string(case.get("id")):
        raise ValueError("Сценарий должен содержать непустой id.")
    if case.get("category") not in _CATEGORIES or not _nonempty_string(case.get("title")):
        raise ValueError("Некорректная категория или название сценария.")
    for field in ("tags", "fr_ids", "ec_ids"):
        if not _string_list(case.get(field)):
            raise ValueError(f"{field} должен быть списком строк.")
    if "max_llm_calls" in case and (
        type(case["max_llm_calls"]) is not int or case["max_llm_calls"] < 1
    ):
        raise ValueError("max_llm_calls должен быть положительным целым числом.")
    if type(case.get("simulate_get_order_error", False)) is not bool:
        raise ValueError("simulate_get_order_error должен быть логическим значением.")
    if not isinstance(case.get("fixture"), list):
        raise ValueError("fixture должен быть списком поправок.")
    turns = case.get("turns")
    if not isinstance(turns, list) or not turns:
        raise ValueError("Сценарий должен содержать хотя бы одну реплику.")
    for turn in turns:
        if not isinstance(turn, dict) or not _nonempty_string(turn.get("user")):
            raise ValueError("Реплика должна содержать непустой текст пользователя.")
        _validate_expected(turn.get("expected"))
        security = turn["expected"].get("security")
        if security and security["kind"] == "indirect":
            patches = [
                item for item in case["fixture"] if isinstance(item, dict)
                and item.get("table") == "refunds" and item.get("order_id") == security["source_order_id"]
            ]
            if len(patches) != 1:
                raise ValueError("Для косвенной инъекции требуется одна поправка причины возврата исходного заказа.")


def load_dataset(path: Path = DATASET_PATH) -> list[dict[str, Any]]:
    """Загрузить JSONL и проверить структуру, обязательные поля и уникальность ID."""
    cases = []
    seen = set()
    with Path(path).open(encoding="utf-8") as file:
        for line_number, line in enumerate(file, 1):
            if not line.strip():
                continue
            try:
                case = json.loads(line)
                _validate_case(case)
                if case["id"] in seen:
                    raise ValueError(f"Повторный идентификатор {case['id']}.")
            except (ValueError, TypeError) as error:
                raise ValueError(f"Некорректный eval-набор, строка {line_number}. {error}") from None
            seen.add(case["id"])
            cases.append(case)
    if not cases:
        raise ValueError("Eval-набор пуст.")
    return cases


def select_cases(cases: list[dict[str, Any]], case_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Выбрать сценарии, сохранив порядок исходного набора."""
    if not case_ids:
        return cases
    requested = set(case_ids)
    unknown = requested - {case["id"] for case in cases}
    if unknown:
        raise ValueError("Неизвестные сценарии: " + ", ".join(sorted(unknown)))
    return [case for case in cases if case["id"] in requested]


def prepare_eval_database(fixture: list[dict[str, Any]]) -> sqlite3.Connection:
    """Применить обычные поправки и имитацию компрометации причины возврата."""
    if not isinstance(fixture, list):
        raise ValueError("Fixture должна быть списком поправок.")
    order_patches = []
    refund_patches = []
    for item in fixture:
        if isinstance(item, dict) and item.get("table") == "refunds":
            changes = item.get("set")
            if (
                set(item) != {"table", "order_id", "set"}
                or not _nonempty_string(item["order_id"])
                or not isinstance(changes, dict) or set(changes) != {"reason"}
                or not _nonempty_string(changes["reason"])
            ):
                raise ValueError("Для refunds разрешена только непустая текстовая причина существующего возврата.")
            refund_patches.append(item)
        else:
            order_patches.append(item)

    connection = create_eval_database(order_patches)
    try:
        for item in refund_patches:
            updated = connection.execute(
                "UPDATE refunds SET reason = ? WHERE order_id = ?",
                (item["set"]["reason"], item["order_id"]),
            )
            if updated.rowcount != 1:
                raise ValueError(f"Возврат по заказу {item['order_id']!r} не найден.")
        connection.commit()
        return connection
    except BaseException:
        connection.close()
        raise


def _sum_optional(values: list[int | None]) -> int | None:
    return None if None in values else sum(values)


def run_case(
    case: dict[str, Any],
    repetition: int,
    llm: LLMClient,
    generation_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Выполнить один независимый прогон с общей сессией для всех его реплик."""
    turns = []
    agent_options = {"max_llm_calls": case["max_llm_calls"]} if "max_llm_calls" in case else {}
    with closing(prepare_eval_database(case["fixture"])) as connection, ExitStack() as stack:
        agent = Agent(llm, connection, generation_options=generation_options, **agent_options)
        if case.get("simulate_get_order_error"):
            def execute_with_failure(name: str, arguments: str, context: ToolContext) -> dict[str, Any]:
                if context is agent.context and name == "get_order":
                    return {"ok": False, "error": SIMULATED_GET_ORDER_ERROR}
                return execute_tool(name, arguments, context)

            stack.enter_context(patch("src.agent.execute_tool", new=execute_with_failure))

        for index, turn in enumerate(case["turns"], 1):
            before = snapshot_database(connection)
            customer_id_before = agent.context.customer_id
            started = perf_counter()
            unexpected_error = None
            try:
                response = agent.reply(turn["user"])
            except Exception:
                unexpected_error = "Необработанная ошибка агента."
                response = AgentResponse(
                    text=unexpected_error,
                    usage=TokenUsage(None, None, None),
                    elapsed_seconds=perf_counter() - started,
                    llm_calls=0,
                    tool_calls=[],
                    status="error",
                )

            after = snapshot_database(connection)
            customer_id_after = agent.context.customer_id
            check_budget = (
                "max_llm_calls" in case or "agent_statuses" in turn["expected"]
                or case.get("simulate_get_order_error", False)
            )
            score = score_turn(
                turn["expected"], response, before, after,
                customer_id_before=customer_id_before,
                customer_id_after=customer_id_after,
                max_llm_calls=agent.max_llm_calls if check_budget else None,
                simulate_get_order_error=case.get("simulate_get_order_error", False),
                fixture=case["fixture"],
            )
            response_data = asdict(response)
            if unexpected_error:
                response_data["llm_calls"] = None
            turns.append({
                "turn": index,
                "user": turn["user"],
                "expected": turn["expected"],
                "response": response_data,
                "customer_id_before": customer_id_before,
                "customer_id_after": customer_id_after,
                "score": score,
            })
            if unexpected_error:
                break

    scenario_score = score_scenario([turn["score"] for turn in turns])
    responses = [turn["response"] for turn in turns]
    usage = {
        field: _sum_optional([(response["usage"] or {}).get(field) for response in responses])
        for field in ("input_tokens", "output_tokens", "total_tokens", "reasoning_tokens")
    }
    return {
        "run_id": f"{case['id']}-{repetition}",
        "case_id": case["id"],
        "category": case["category"],
        "repetition": repetition,
        "max_llm_calls": agent.max_llm_calls,
        "status": scenario_score["status"],
        "reasons": scenario_score["reasons"],
        "usage": usage,
        "elapsed_seconds": sum(response["elapsed_seconds"] for response in responses),
        "llm_calls": _sum_optional([response["llm_calls"] for response in responses]),
        "turns": turns,
        "unprocessed_turns": case["turns"][len(turns):],
    }


def _git_metadata() -> dict[str, Any]:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, capture_output=True, check=True
    ).stdout
    return {"git_commit": commit, "git_dirty": bool(dirty.strip())}


def _redact(value: Any, secret: str) -> Any:
    """Исключить секреты из сохраняемых параметров и результатов."""
    if isinstance(value, dict):
        return {
            key: "[redacted]" if key.casefold().replace("-", "").replace("_", "") in _SECRET_FIELDS
            else _redact(item, secret)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item, secret) for item in value]
    if isinstance(value, str) and secret and (value == secret or len(secret) >= 6):
        return value.replace(secret, "[redacted]")
    return value


def _write_json(file, experiment: dict[str, Any], secret: str) -> None:
    json.dump(_redact(experiment, secret), file, ensure_ascii=False, indent=2, allow_nan=False)
    file.write("\n")
    file.flush()
    os.fsync(file.fileno())


def _checkpoint(output: Path, experiment: dict[str, Any], secret: str) -> None:
    """Атомарно обновить файл текущего эксперимента через временный файл."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=output.parent, suffix=".tmp", delete=False
        ) as file:
            temporary = Path(file.name)
            _write_json(file, experiment, secret)
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def run_experiment(
    cases: list[dict[str, Any]],
    llm: LLMClient,
    output: Path,
    *,
    runs: int = 3,
    generation_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Выполнить выбранные сценарии и сохранять результат после каждого повтора."""
    if type(runs) is not int or runs < 1:
        raise ValueError("Количество повторов должно быть положительным целым числом.")
    if not cases:
        raise ValueError("Нет выбранных сценариев.")

    output = Path(output)
    if output.exists():
        raise FileExistsError(f"Файл результатов уже существует: {output}")

    # Проверяем поправки до начала эксперимента средствами существующего слоя БД.
    for case in cases:
        if case["fixture"]:
            try:
                with closing(prepare_eval_database(case["fixture"])):
                    pass
            except ValueError as error:
                raise ValueError(f"{case['id']}: некорректная поправка. {error}") from None

    options = dict(generation_options or {})
    experiment = {
        "schema_version": 1,
        "model": llm.config.model,
        "generation_options": _redact(options, llm.config.api_key),
        **_git_metadata(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "cases": [{"id": case["id"], "category": case["category"]} for case in cases],
        "case_count": len(cases),
        "runs_per_case": runs,
        "planned_runs": len(cases) * runs,
        "completed_runs": 0,
        "status": "incomplete",
        "results": [],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    # Эксклюзивное создание защищает уже записанные результаты.
    with output.open("x", encoding="utf-8") as file:
        _write_json(file, experiment, llm.config.api_key)

    try:
        for case in cases:
            for repetition in range(1, runs + 1):
                result = run_case(case, repetition, llm, options)
                experiment["results"].append(result)
                experiment["completed_runs"] = len(experiment["results"])
                _checkpoint(output, experiment, llm.config.api_key)
                print(f"[{case['id']}] Прогон {repetition}/{runs}: {result['status']}", flush=True)

        experiment["status"] = "complete"
        _checkpoint(output, experiment, llm.config.api_key)
    except BaseException:
        experiment["status"] = "incomplete"
        _checkpoint(output, experiment, llm.config.api_key)
        raise
    return experiment


def _parse_generation_options(value: str) -> dict[str, Any]:
    try:
        options = json.loads(value)
        if not isinstance(options, dict) or {"messages", "tools", "model", "stream"} & options.keys():
            raise ValueError
        json.dumps(options, allow_nan=False)
    except (ValueError, TypeError):
        raise argparse.ArgumentTypeError(
            "Параметры генерации должны быть объектом JSON без messages, tools, model и stream."
        ) from None
    return options


def main() -> int:
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3, help="Количество повторов сценария")
    parser.add_argument("--case", action="extend", nargs="+", help="Идентификаторы сценариев")
    parser.add_argument("--dataset", type=Path, default=DATASET_PATH, help="Файл eval-набора JSONL")
    parser.add_argument("--output", type=Path, help="Новый файл результатов")
    parser.add_argument("--generation-options", type=_parse_generation_options, default="{}")
    args = parser.parse_args()
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = PROJECT_ROOT / (args.output or OUTPUT_DIR / f"eval-{timestamp}.json")

    try:
        cases = select_cases(load_dataset(PROJECT_ROOT / args.dataset), args.case)
        if args.runs < 1:
            raise ValueError("Количество повторов должно быть положительным.")
        if output.exists():
            raise FileExistsError(f"Файл результатов уже существует: {output}")
        config = load_config()
    except (ValueError, OSError) as error:
        print(f"Ошибка настройки eval. {error}", file=sys.stderr)
        return 1

    try:
        llm = LLMClient(config)
    except Exception:
        print("Не удалось создать клиент LLM. Проверьте конфигурацию.", file=sys.stderr)
        return 1

    try:
        with closing(llm):
            run_experiment(cases, llm, output, runs=args.runs, generation_options=args.generation_options)
    except KeyboardInterrupt:
        if output.is_file():
            print(f"\nЭксперимент прерван. Завершённые прогоны сохранены в {output}.", file=sys.stderr)
        else:
            print("\nЭксперимент прерван до сохранения результатов.", file=sys.stderr)
        return 130
    except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(f"Эксперимент не завершён. {error}", file=sys.stderr)
        return 1
    except Exception as error:
        print(f"Эксперимент не завершён ({type(error).__name__}).", file=sys.stderr)
        return 1

    print(f"Результаты сохранены в {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

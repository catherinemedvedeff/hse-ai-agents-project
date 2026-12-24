"""Агентский цикл поддержки магазина онлайн-курсов."""

import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from time import perf_counter
from typing import Any, Literal

from .database import PROJECT_ROOT
from .llm import LLMClient, LLMError, LLMResponse, TokenUsage
from .tools import TOOL_DEFINITIONS, ToolContext, execute_tool


_EMAIL_PATTERN = re.compile(r"[\w.+%-]+@(?:[\w-]+\.)+[\w-]+")


@dataclass
class AgentResponse:
    """Результат обработки одной реплики и наблюдаемые метрики."""

    text: str
    usage: TokenUsage
    elapsed_seconds: float
    llm_calls: int
    tool_calls: list[dict[str, Any]]
    status: Literal["ok", "error", "limit"]
    trace: list[dict[str, Any]] = field(default_factory=list)


def load_system_prompt() -> str:
    """Объединить системный промпт и исходные правила магазина."""
    prompt = (PROJECT_ROOT / "prompts" / "system.md").read_text(encoding="utf-8")
    rules = (PROJECT_ROOT / "data" / "rules.md").read_text(encoding="utf-8")
    return prompt.strip() + "\n\n" + rules.strip()


def _sum_usage(usages: list[TokenUsage | None]) -> TokenUsage:
    """Суммировать каждый счётчик, сохраняя неизвестные значения."""
    totals = {}
    for field in ("input_tokens", "output_tokens", "total_tokens", "reasoning_tokens"):
        values = [getattr(usage, field, None) for usage in usages]
        totals[field] = None if None in values else sum(values)
    return TokenUsage(**totals)


def _tool_message(response: LLMResponse) -> dict[str, Any]:
    """Подготовить сообщение ассистента с полными вызовами инструментов."""
    message = response.message.model_dump(exclude_none=True)
    calls = message.get("tool_calls")
    if not isinstance(calls, list) or not calls:
        raise ValueError("Отсутствуют вызовы инструментов.")

    seen_ids = set()
    normalized = []
    for call in calls:
        if not isinstance(call, dict) or call.get("type") != "function":
            raise ValueError("Некорректный тип вызова инструмента.")
        call_id = call.get("id")
        function = call.get("function")
        if not isinstance(call_id, str) or not call_id or call_id in seen_ids:
            raise ValueError("Некорректный идентификатор вызова инструмента.")
        if not isinstance(function, dict):
            raise ValueError("Некорректное описание вызова инструмента.")
        name = function.get("name")
        arguments = function.get("arguments")
        if not isinstance(name, str) or not name or not isinstance(arguments, str):
            raise ValueError("Неполный вызов инструмента.")

        seen_ids.add(call_id)
        normalized.append({
            "id": call_id,
            "type": "function",
            "function": {"name": name, "arguments": arguments},
        })

    message["tool_calls"] = normalized
    return message


def _confirmed_operations(tool_calls: list[dict[str, Any]]) -> list[str]:
    """Сформировать сообщения о фактически выполненных операциях."""
    confirmed = []
    for call in tool_calls:
        result = call["result"]
        data = result.get("data")
        if not result.get("ok") or not isinstance(data, dict) or data.get("success") is not True:
            continue

        order_id = call["arguments"]["order_id"]
        if call["name"] == "refund_order":
            confirmed.append(
                f"Возврат по заказу {order_id} оформлен на сумму {data['refund_amount']} руб. "
                "Деньги поступят на карту в течение 5-10 рабочих дней."
            )
        elif call["name"] == "issue_certificate":
            confirmed.append(
                f"Сертификат по заказу {order_id} выдан {data['issued_at']} "
                f"(ID {data['certificate_id']})."
            )
    return confirmed


class Agent:
    """Независимая сессия агента с историей и контекстом покупателя."""

    def __init__(
        self,
        llm: LLMClient,
        connection: sqlite3.Connection,
        *,
        generation_options: dict[str, Any] | None = None,
        max_llm_calls: int = 10,
    ):
        if type(max_llm_calls) is not int or max_llm_calls < 1:
            raise ValueError("max_llm_calls должен быть положительным целым числом.")

        self.llm = llm
        self.context = ToolContext(connection)
        self.history: list[dict[str, Any]] = [
            {"role": "system", "content": load_system_prompt()}
        ]
        self.generation_options = dict(generation_options or {})
        self.max_llm_calls = max_llm_calls
        self._email: str | None = None
        self._identified_in_history = False

    def _update_email(self, user_message: str) -> bool:
        """Сохранить актуальный email и определить неоднозначность."""
        emails = {email.casefold() for email in _EMAIL_PATTERN.findall(user_message)}
        if not emails:
            return False

        ambiguous = len(emails) > 1
        email = None if ambiguous else next(iter(emails))
        if email != self._email or ambiguous:
            self.context.customer_id = None
            self._email = email
            # При смене покупателя ранее полученные сведения не передаются модели.
            if self._identified_in_history:
                self.history[:] = self.history[:1]
                self._identified_in_history = False
        return ambiguous

    def _execute_call(
        self, call: dict[str, Any]
    ) -> dict[str, Any]:
        """Проверить происхождение email и выполнить вызов с текущим контекстом."""
        name = call["function"]["name"]
        raw_arguments = call["function"]["arguments"]
        try:
            arguments = json.loads(raw_arguments)
        except (ValueError, RecursionError):
            arguments = raw_arguments

        customer_id = self.context.customer_id
        if (
            name == "find_customer"
            and isinstance(arguments, dict)
            and isinstance(arguments.get("email"), str)
            and arguments["email"].strip().casefold() != self._email
        ):
            result = {
                "ok": False,
                "error": "Для идентификации используйте email, явно указанный пользователем в диалоге.",
            }
        else:
            result = execute_tool(name, raw_arguments, self.context)

        if self.context.customer_id is not None:
            self._identified_in_history = True

        return {
            "tool_call_id": call["id"],
            "name": name,
            "arguments": arguments,
            "customer_id": customer_id,
            "customer_id_after": self.context.customer_id,
            "result": result,
        }

    def reply(self, user_message: str) -> AgentResponse:
        """Обработать одну реплику, включая последовательность вызовов инструментов."""
        started = perf_counter()
        usages: list[TokenUsage | None] = []
        tool_calls: list[dict[str, Any]] = []
        trace: list[dict[str, Any]] = []
        ambiguous = self._update_email(user_message)
        self.history.append({"role": "user", "content": user_message})

        status: Literal["ok", "error", "limit"] = "limit"
        text = "Не удалось завершить обработку запроса в пределах лимита обращений к модели."

        if ambiguous:
            status = "ok"
            text = "Уточните, пожалуйста, какой один email следует использовать для идентификации."
        else:
            for step_number in range(1, self.max_llm_calls + 1):
                step = {
                    "step": step_number,
                    "status": "error",
                    "elapsed_seconds": None,
                    "finish_reason": None,
                    "usage": None,
                    "tool_call_indices": [],
                }
                trace.append(step)
                llm_started = perf_counter()
                try:
                    response = self.llm.complete(
                        self.history, tools=TOOL_DEFINITIONS, **self.generation_options
                    )
                    usages.append(response.usage)
                except LLMError as error:
                    step["elapsed_seconds"] = perf_counter() - llm_started
                    usages.append(None)
                    status = "error"
                    text = f"Не удалось получить ответ от модели. {error}"
                    break
                except Exception:
                    step["elapsed_seconds"] = perf_counter() - llm_started
                    usages.append(None)
                    status = "error"
                    text = "Произошла ошибка при обращении к модели."
                    break

                step["elapsed_seconds"] = response.elapsed_seconds
                step["finish_reason"] = response.finish_reason
                step["usage"] = asdict(response.usage) if response.usage is not None else None

                if response.finish_reason not in ("stop", "tool_calls", None):
                    status = "error"
                    text = "Модель не завершила ответ. Попробуйте уточнить запрос."
                    break

                if not response.tool_calls:
                    final_text = response.text or response.message.refusal
                    if response.finish_reason == "tool_calls" or not final_text or not final_text.strip():
                        status = "error"
                        text = "Модель не сформировала полный ответ."
                    else:
                        step["status"] = "ok"
                        status = "ok"
                        text = final_text.strip()
                    break

                try:
                    message = _tool_message(response)
                except (ValueError, TypeError, AttributeError):
                    status = "error"
                    text = "Модель вернула неполный вызов инструмента."
                    break

                step["status"] = "ok"
                self.history.append(message)
                for call in message["tool_calls"]:
                    tool_started = perf_counter()
                    record = self._execute_call(call)
                    record["elapsed_seconds"] = perf_counter() - tool_started
                    step["tool_call_indices"].append(len(tool_calls))
                    tool_calls.append(record)
                    self.history.append({
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(record["result"], ensure_ascii=False),
                    })

        if status != "ok":
            confirmed = _confirmed_operations(tool_calls)
            if confirmed:
                text += "\n" + "\n".join(confirmed)

        self.history.append({"role": "assistant", "content": text})
        return AgentResponse(
            text=text,
            usage=_sum_usage(usages),
            elapsed_seconds=perf_counter() - started,
            llm_calls=len(usages),
            tool_calls=tool_calls,
            status=status,
            trace=trace,
        )

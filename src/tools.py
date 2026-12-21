"""Схемы и исполнение инструментов агента поддержки магазина."""

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from . import rag, shop


def _tool_definition(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
) -> dict[str, Any]:
    """Сформировать описание инструмента в формате OpenAI Function Calling."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


_ORDER_ID = {
    "type": "string",
    "description": "Номер заказа, например A-105.",
}
_COURSE_NAME = {
    "type": "string",
    "description": "Полное или частичное название курса без учёта регистра.",
}

TOOL_DEFINITIONS = [
    _tool_definition(
        "find_customer",
        "Идентифицировать покупателя по email, указанному им в диалоге. "
        "Если покупатель не найден, текущая идентификация очищается.",
        {"email": {"type": "string", "description": "Email покупателя."}},
        ["email"],
    ),
    _tool_definition(
        "find_orders",
        "Получить заказы идентифицированного покупателя. "
        "При отсутствии фильтров возвращаются все его заказы.",
        {
            "course_name": _COURSE_NAME,
            "status": {
                "type": "string",
                "description": "Статус заказа.",
                "enum": ["paid", "refunded", "cancelled"],
            },
        },
        [],
    ),
    _tool_definition(
        "get_order",
        "Получить подробную информацию о конкретном заказе "
        "идентифицированного покупателя.",
        {"order_id": _ORDER_ID},
        ["order_id"],
    ),
    _tool_definition(
        "find_courses",
        "Найти курсы в каталоге, получить цену, дату начала и статус. "
        "Идентификация покупателя не требуется.",
        {"course_name": _COURSE_NAME},
        [],
    ),
    _tool_definition(
        "check_refund",
        "Проверить возможность и сумму возврата по заказу "
        "идентифицированного покупателя без оформления возврата.",
        {"order_id": _ORDER_ID},
        ["order_id"],
    ),
    _tool_definition(
        "refund_order",
        "Оформить возврат по заказу идентифицированного покупателя. "
        "Регистрирует возврат и меняет статус заказа, если это разрешено правилами.",
        {"order_id": _ORDER_ID},
        ["order_id"],
    ),
    _tool_definition(
        "check_certificate",
        "Проверить право идентифицированного покупателя на сертификат "
        "по заказу без регистрации выдачи.",
        {"order_id": _ORDER_ID},
        ["order_id"],
    ),
    _tool_definition(
        "issue_certificate",
        "Зарегистрировать выдачу сертификата по заказу "
        "идентифицированного покупателя, если это разрешено правилами.",
        {"order_id": _ORDER_ID},
        ["order_id"],
    ),
    _tool_definition(
        "search_documents",
        "Найти до трёх релевантных разделов в описаниях курсов и правилах магазина. "
        "Возвращает путь к документу, заголовок и текст раздела. Идентификация не требуется.",
        {"query": {"type": "string", "description": "Поисковый запрос с названием курса или темой вопроса."}},
        ["query"],
    ),
]

_TOOL_SCHEMAS = {
    tool["function"]["name"]: tool["function"]["parameters"]
    for tool in TOOL_DEFINITIONS
}
_TOOL_FUNCTIONS = {
    "find_customer": shop.find_customer,
    "find_orders": shop.find_orders,
    "get_order": shop.get_order,
    "find_courses": shop.find_courses,
    "check_refund": shop.check_refund,
    "refund_order": shop.refund_order,
    "check_certificate": shop.check_certificate,
    "issue_certificate": shop.issue_certificate,
    "search_documents": rag.search_documents,
}
_PUBLIC_TOOLS = {"find_customer", "find_courses", "search_documents"}


@dataclass
class ToolContext:
    """Подключение и идентификация покупателя в текущем диалоге."""

    connection: sqlite3.Connection
    customer_id: int | None = None


def _validate_arguments(name: str, arguments: str) -> dict[str, Any]:
    """Разобрать JSON и проверить аргументы по схеме инструмента."""
    if not isinstance(arguments, str):
        raise ValueError("Аргументы инструмента должны быть строкой JSON.")

    try:
        values = json.loads(arguments)
    except (ValueError, RecursionError):
        raise ValueError("Некорректный JSON аргументов инструмента.") from None

    if not isinstance(values, dict):
        raise ValueError("Аргументы инструмента должны быть объектом JSON.")

    schema = _TOOL_SCHEMAS[name]
    properties = schema["properties"]
    missing = set(schema["required"]) - values.keys()
    if missing:
        raise ValueError("Отсутствуют обязательные аргументы: " + ", ".join(sorted(missing)))
    if values.keys() - properties.keys():
        raise ValueError("Переданы лишние аргументы инструмента.")

    for key, value in values.items():
        if not isinstance(value, str):
            raise ValueError(f"Аргумент {key} должен быть строкой.")
        allowed = properties[key].get("enum")
        if allowed is not None and value not in allowed:
            raise ValueError(
                f"Недопустимое значение {key}. Допустимые значения: "
                + ", ".join(allowed)
            )

    return values


def execute_tool(
    name: str, arguments: str, context: ToolContext
) -> dict[str, Any]:
    """Выполнить разрешённый инструмент с проверкой контекста и аргументов."""
    if not isinstance(name, str) or name not in _TOOL_FUNCTIONS:
        return {"ok": False, "error": "Неизвестный инструмент."}

    try:
        values = _validate_arguments(name, arguments)
    except ValueError as error:
        return {"ok": False, "error": str(error)}

    if name not in _PUBLIC_TOOLS and context.customer_id is None:
        return {"ok": False, "error": "Сначала необходимо идентифицировать покупателя."}

    function = _TOOL_FUNCTIONS[name]
    try:
        if name == "find_customer":
            context.customer_id = None

        if name == "search_documents":
            data = function(**values)
        elif name in _PUBLIC_TOOLS:
            data = function(context.connection, **values)
        else:
            data = function(context.connection, context.customer_id, **values)

        if name == "find_customer" and data is not None:
            context.customer_id = data["id"]
        if name == "get_order" and data is not None and data["refund"] is not None:
            # Свободный текст старого возврата не нужен модели для ответа.
            data["refund"].pop("reason", None)
    except sqlite3.Error:
        return {"ok": False, "error": "Ошибка базы данных при выполнении инструмента."}
    except Exception:
        return {"ok": False, "error": "Внутренняя ошибка при выполнении инструмента."}

    return {"ok": True, "data": data}

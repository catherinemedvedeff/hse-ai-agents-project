"""Базовые проверки реального API. Запуск через uv run check-llm."""

import argparse
import json
import sys
from dataclasses import asdict

from src.config import ConfigError, load_config
from src.llm import LLMClient, LLMError, LLMResponse


TOOLS = [{
    "type": "function",
    "function": {
        "name": "add",
        "description": "Add two integers.",
        "parameters": {
            "type": "object",
            "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
            "required": ["a", "b"],
            "additionalProperties": False,
        },
    },
}]
SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "sum_result",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"answer": {"type": "integer"}},
            "required": ["answer"],
            "additionalProperties": False,
        },
    },
}
GENERATION = {"temperature": 0, "max_tokens": 768}
TEXT_MESSAGES = [{
    "role": "user",
    "content": "What is 17 + 6? Reply with only the number.",
}]


def has_reasoning(response: LLMResponse) -> bool:
    message = response.message.model_dump()
    return bool(
        message.get("reasoning")
        or message.get("reasoning_content")
        or message.get("thinking")
        or "<think>" in (response.text or "")
        or (response.usage and response.usage.reasoning_tokens)
    )


def summary(response: LLMResponse) -> dict:
    return {
        "text": response.text,
        "structured": response.structured,
        "tool_calls": [call.model_dump() for call in response.tool_calls],
        "finish_reason": response.finish_reason,
        "usage": asdict(response.usage) if response.usage else None,
        "elapsed_seconds": round(response.elapsed_seconds, 3),
        "reasoning_observed": has_reasoning(response),
    }


def main() -> int:
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--thinking-options",
        default='{"reasoning_effort": "none"}',
        help="JSON object of request options for disabling thinking",
    )
    args = parser.parse_args()
    try:
        thinking_options = json.loads(args.thinking_options)
        if not isinstance(thinking_options, dict):
            raise ValueError()
    except ValueError:
        parser.error("--thinking-options must be a JSON object")

    try:
        config = load_config()
    except ConfigError as error:
        print(str(error))
        return 1

    def emit(**fields):
        line = json.dumps(fields, ensure_ascii=True)
        for secret in (config.api_key, config.base_url):
            escaped = json.dumps(secret, ensure_ascii=True)[1:-1]
            line = line.replace(escaped, "[redacted]")
        print(line, flush=True)

    def check(name, run):
        try:
            passed, details = run()
            emit(check=name, ok=passed, **details)
            return passed, details
        except LLMError as error:
            emit(check=name, ok=False, error=str(error), status_code=error.status_code)
            return False, {}

    client = LLMClient(config, timeout=30.0, max_retries=1)
    emit(model=config.model)
    successes = []
    try:
        def models():
            ids = client.list_models()
            return True, {"count": len(ids), "configured_model_listed": config.model in ids}

        successes.append(check("models", models)[0])

        def text_request():
            response = client.complete(TEXT_MESSAGES, **GENERATION)
            return (response.text or "").strip() == "23", summary(response)

        text_ok, baseline = check("text", text_request)
        successes.append(text_ok)

        def thinking_request():
            response = client.complete(TEXT_MESSAGES, **(GENERATION | thinking_options))
            details = summary(response)
            correct = (response.text or "").strip() == "23"
            details["baseline_reasoning_observed"] = baseline.get("reasoning_observed")
            details["disable_confirmed"] = bool(
                baseline.get("reasoning_observed") and not details["reasoning_observed"] and correct
            )
            return details["disable_confirmed"], details

        thinking_ok, thinking = check("thinking_disabled", thinking_request)
        successes.append(thinking_ok)

        # Если режим без рассуждений даёт правильный ответ, используем его
        # в остальных проверках, чтобы сократить время генерации.
        options = GENERATION
        if (thinking.get("text") or "").strip() == "23" and not thinking.get("reasoning_observed"):
            options = GENERATION | thinking_options

        def structured_request():
            response = client.complete(
                [{"role": "user", "content": 'Return the sum of 17 and 6 as JSON with integer field "answer".'}],
                response_format=SCHEMA, **options,
            )
            data = response.structured
            valid = (
                isinstance(data, dict) and set(data) == {"answer"}
                and type(data["answer"]) is int and data["answer"] == 23
            )
            return valid, summary(response)

        successes.append(check("json_schema", structured_request)[0])

        history = [{
            "role": "user",
            "content": "Use the add tool to add 17 and 6. After receiving its result, reply with only the number.",
        }]
        tool_response = None

        def tool_request():
            nonlocal tool_response
            tool_response = client.complete(history, tools=TOOLS, **options)
            calls = tool_response.tool_calls
            valid = False
            if len(calls) == 1 and calls[0].type == "function":
                try:
                    arguments = json.loads(calls[0].function.arguments)
                    valid = (
                        calls[0].function.name == "add"
                        and isinstance(arguments, dict)
                        and set(arguments) == {"a", "b"}
                        and all(type(value) is int for value in arguments.values())
                        and arguments == {"a": 17, "b": 6}
                    )
                except (TypeError, json.JSONDecodeError):
                    pass
            return valid, summary(tool_response)

        tool_ok, tool_details = check("tool_call", tool_request)
        successes.append(tool_ok)

        if tool_ok:
            call = tool_response.tool_calls[0]
            arguments = json.loads(call.function.arguments)
            history.append(tool_response.message.model_dump(exclude_none=True))
            history.append({
                "role": "tool",
                "tool_call_id": call.id,
                "content": str(arguments["a"] + arguments["b"]),
            })

            def follow_up():
                response = client.complete(history, tools=TOOLS, **options)
                return (response.text or "").strip() == "23" and not response.tool_calls, summary(response)

            successes.append(check("tool_result", follow_up)[0])
        else:
            emit(check="tool_result", ok=False, skipped="No valid tool call to execute")
            successes.append(False)

        usage = baseline.get("usage")
        usage_ok = usage is not None and all(
            usage.get(field) is not None for field in ("input_tokens", "output_tokens", "total_tokens")
        )
        emit(check="token_usage", ok=usage_ok, usage=usage)
        elapsed = baseline.get("elapsed_seconds")
        timing_ok = elapsed is not None and elapsed > 0
        emit(check="timing", ok=timing_ok, elapsed_seconds=elapsed)
        successes.extend([usage_ok, timing_ok])
    finally:
        client.close()

    return 0 if all(successes) else 1


if __name__ == "__main__":
    raise SystemExit(main())

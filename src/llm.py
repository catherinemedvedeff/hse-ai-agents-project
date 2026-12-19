"""Синхронный клиент Chat Completions, независимый от провайдера."""

import json
from dataclasses import dataclass
from time import perf_counter
from typing import Any

import openai
from openai.types.chat import ChatCompletion, ChatCompletionMessage

from .config import LLMConfig, load_config


class LLMError(RuntimeError):
    """Описание ошибки запроса к LLM без раскрытия конфиденциальных данных."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    reasoning_tokens: int | None = None


@dataclass(frozen=True)
class LLMResponse:
    message: ChatCompletionMessage
    structured: Any
    usage: TokenUsage | None
    elapsed_seconds: float
    finish_reason: str | None

    @property
    def text(self) -> str | None:
        return self.message.content

    @property
    def tool_calls(self):
        return self.message.tool_calls or []


def _api_error(error: openai.APIError) -> LLMError:
    if isinstance(error, openai.APITimeoutError):
        return LLMError("LLM request timed out.")
    if isinstance(error, openai.APIConnectionError):
        return LLMError("Could not connect to the LLM API.")
    if isinstance(error, openai.APIResponseValidationError):
        return LLMError("Invalid response from the LLM API.")
    if isinstance(error, openai.APIStatusError):
        status = error.status_code
        if status in (401, 403):
            return LLMError("LLM API authorization failed. Check the credentials and permissions.", status)
        return LLMError(f"LLM API returned HTTP {status}.", status)
    return LLMError("LLM API request failed.")


class LLMClient:
    def __init__(
        self,
        config: LLMConfig | None = None,
        *,
        timeout: float = 60.0,
        max_retries: int = 2,
    ):
        self.config = config if config is not None else load_config()
        self._client = openai.OpenAI(
            base_url=self.config.base_url,
            api_key=self.config.api_key,
            timeout=timeout,
            max_retries=max_retries,
        )

    def close(self) -> None:
        self._client.close()

    def list_models(self) -> list[str]:
        """Получить идентификаторы моделей из настроенного API."""
        try:
            return [model.id for model in self._client.models.list()]
        except openai.APIError as error:
            raise _api_error(error) from None
        except (AttributeError, TypeError, json.JSONDecodeError):
            raise LLMError("Invalid model list from the LLM API.") from None

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | None = None,
        **request_options: Any,
    ) -> LLMResponse:
        """Вернуть первый вариант ответа Chat Completions без потоковой передачи.

        Параметры генерации (temperature, max_tokens, tool_choice и другие)
        передаются как именованные аргументы, а параметры провайдера — через extra_body.
        Аргументы функций в вызовах инструментов сохраняются в виде строк JSON.
        Сообщение ассистента можно повторно добавить в историю с помощью model_dump().
        """
        if tools is not None:
            request_options["tools"] = tools
        if response_format is not None:
            request_options["response_format"] = response_format

        started = perf_counter()
        try:
            completion = self._client.chat.completions.create(
                model=self.config.model,
                messages=messages,
                stream=False,
                **request_options,
            )
        except openai.APIError as error:
            raise _api_error(error) from None
        except json.JSONDecodeError:
            raise LLMError("Invalid JSON response from the LLM API.") from None
        elapsed_seconds = perf_counter() - started

        if not isinstance(completion, ChatCompletion) or not completion.choices:
            raise LLMError("LLM API returned no completion choices.")

        choice = completion.choices[0]
        message = getattr(choice, "message", None)
        if not isinstance(message, ChatCompletionMessage) or message.role != "assistant":
            raise LLMError("LLM API returned an invalid assistant message.")
        if message.content is not None and not isinstance(message.content, str):
            raise LLMError("LLM API returned invalid message content.")
        if not (message.content or message.tool_calls or message.refusal):
            raise LLMError("LLM API returned an empty assistant message.")

        structured = None
        if response_format and response_format.get("type") in ("json_schema", "json_object"):
            if not message.tool_calls and not message.refusal:
                try:
                    structured = json.loads(message.content)
                except (TypeError, json.JSONDecodeError):
                    raise LLMError("LLM did not return valid structured JSON.") from None

        usage = None
        if completion.usage is not None:
            raw = completion.usage
            details = getattr(raw, "completion_tokens_details", None)
            usage = TokenUsage(
                input_tokens=getattr(raw, "prompt_tokens", None),
                output_tokens=getattr(raw, "completion_tokens", None),
                total_tokens=getattr(raw, "total_tokens", None),
                reasoning_tokens=getattr(details, "reasoning_tokens", None),
            )

        return LLMResponse(
            message=message,
            structured=structured,
            usage=usage,
            elapsed_seconds=elapsed_seconds,
            finish_reason=choice.finish_reason,
        )

from types import SimpleNamespace
from unittest.mock import Mock, patch

import openai
import pytest
from openai.types.chat import ChatCompletion

from src.config import LLMConfig
from src.llm import LLMClient, LLMError, TokenUsage


CONFIG = LLMConfig("https://example.test/v1", "test-key", "test-model")
MESSAGES = [{"role": "user", "content": "Calculate 2 + 3"}]
TOOLS = [{"type": "function", "function": {"name": "add"}}]


def completion(message, *, usage=None, finish_reason="stop"):
    return ChatCompletion.model_validate({
        "id": "test",
        "object": "chat.completion",
        "created": 1,
        "model": "test-model",
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", **message},
            "finish_reason": finish_reason,
        }],
        "usage": usage,
    })


@pytest.fixture
def client():
    with patch("src.llm.openai.OpenAI") as constructor:
        sdk = constructor.return_value
        llm = LLMClient(CONFIG)
        constructor.assert_called_once_with(
            base_url=CONFIG.base_url,
            api_key=CONFIG.api_key,
            timeout=60.0,
            max_retries=2,
        )
        yield llm, sdk


def test_text_and_missing_usage(client):
    llm, sdk = client
    sdk.chat.completions.create.return_value = completion({"content": "5"})

    result = llm.complete(
        MESSAGES, temperature=0, max_tokens=50,
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )

    assert result.text == "5"
    assert result.structured is None
    assert result.tool_calls == []
    assert result.usage is None
    assert result.elapsed_seconds >= 0
    sdk.chat.completions.create.assert_called_once_with(
        model=CONFIG.model, messages=MESSAGES, stream=False,
        temperature=0, max_tokens=50,
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )


def test_structured_response(client):
    llm, sdk = client
    response_format = {
        "type": "json_schema",
        "json_schema": {
            "name": "answer",
            "schema": {"type": "object", "properties": {"answer": {"type": "integer"}}},
        },
    }
    sdk.chat.completions.create.return_value = completion({"content": '{"answer":5}'})

    result = llm.complete(MESSAGES, response_format=response_format)

    assert result.text == '{"answer":5}'
    assert result.structured == {"answer": 5}
    assert sdk.chat.completions.create.call_args.kwargs["response_format"] == response_format


def test_tool_calls_and_usage(client):
    llm, sdk = client
    sdk.chat.completions.create.return_value = completion(
        {"tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": "add", "arguments": '{"a":2,"b":3}'},
        }]},
        usage={"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19},
        finish_reason="tool_calls",
    )

    result = llm.complete(MESSAGES, tools=TOOLS, tool_choice="auto")

    assert result.text is None
    assert result.finish_reason == "tool_calls"
    assert result.tool_calls[0].id == "call_1"
    assert result.tool_calls[0].function.name == "add"
    assert result.tool_calls[0].function.arguments == '{"a":2,"b":3}'
    assert result.usage == TokenUsage(12, 7, 19)
    assert sdk.chat.completions.create.call_args.kwargs["tools"] == TOOLS
    assert sdk.chat.completions.create.call_args.kwargs["tool_choice"] == "auto"


def test_partial_token_usage_preserves_missing_fields(client):
    llm, sdk = client
    response = completion({"content": "5"})
    response.usage = SimpleNamespace(prompt_tokens=0)
    sdk.chat.completions.create.return_value = response

    assert llm.complete(MESSAGES).usage == TokenUsage(0, None, None)


@pytest.mark.parametrize("response", [
    "invalid response",
    ChatCompletion.model_construct(choices=[]),
    completion({"content": None}),
])
def test_invalid_responses(client, response):
    llm, sdk = client
    sdk.chat.completions.create.return_value = response

    with pytest.raises(LLMError):
        llm.complete(MESSAGES)


def test_invalid_structured_json(client):
    llm, sdk = client
    sdk.chat.completions.create.return_value = completion({"content": "not JSON"})

    with pytest.raises(LLMError, match="structured JSON"):
        llm.complete(MESSAGES, response_format={"type": "json_object"})


@pytest.mark.parametrize(("error", "message", "status"), [
    (openai.APIConnectionError(request=Mock(headers={})), "connect", None),
    (openai.APITimeoutError(request=Mock(headers={})), "timed out", None),
    (openai.AuthenticationError(
        "secret server response",
        response=Mock(request=Mock(headers={}), status_code=401, headers={}, history=[], next_request=None),
        body=None,
    ), "authorization", 401),
    (openai.APIStatusError(
        "secret server response",
        response=Mock(request=Mock(headers={}), status_code=503, headers={}, history=[], next_request=None),
        body=None,
    ), "HTTP 503", 503),
])
def test_api_errors(client, error, message, status):
    llm, sdk = client
    sdk.chat.completions.create.side_effect = error

    with pytest.raises(LLMError, match=message) as result:
        llm.complete(MESSAGES)

    assert result.value.status_code == status
    assert "secret server response" not in str(result.value)
    assert result.value.__suppress_context__
    sdk.chat.completions.create.assert_called_once()


def test_list_models(client):
    llm, sdk = client
    sdk.models.list.return_value = [SimpleNamespace(id="test-model")]

    assert llm.list_models() == ["test-model"]

import json

import httpx
import pytest

from zeno.config import MODEL, Settings
from zeno.provider import OpenRouter, ProviderError


async def test_model_is_pinned_and_key_only_in_authorization_header():
    def respond(request):
        body = json.loads(request.content)
        assert request.url == "https://openrouter.ai/api/v1/chat/completions"
        assert body["model"] == MODEL
        assert "models" not in body
        # Haiku endpoints do not advertise this parameter; the engine enforces single-action turns.
        assert "parallel_tool_calls" not in body
        assert request.headers["authorization"] == "Bearer test-key"
        assert "test-key" not in request.content.decode()
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Done"}}]
            },
        )

    provider = OpenRouter(Settings(api_key="test-key"), httpx.MockTransport(respond))
    try:
        assert (await provider.complete([{"role": "user", "content": "Hello"}]))["content"] == "Done"
    finally:
        await provider.close()


async def test_error_body_is_not_exposed():
    provider = OpenRouter(
        Settings(api_key="test-key"),
        httpx.MockTransport(
            lambda request: httpx.Response(401, json={"error": {"message": "sensitive-upstream-value"}})
        ),
    )
    try:
        with pytest.raises(ProviderError) as error:
            await provider.complete([])
        assert "sensitive-upstream-value" not in str(error.value)
        assert "401" in str(error.value)
    finally:
        await provider.close()


async def test_incomplete_model_response_never_becomes_a_computer_action():
    provider = OpenRouter(
        Settings(api_key="test-key"),
        httpx.MockTransport(
            lambda request: httpx.Response(
                200, json={"choices": [{"finish_reason": "length", "message": {}}]}
            )
        ),
    )
    try:
        with pytest.raises(ProviderError, match="incomplete"):
            await provider.complete([])
    finally:
        await provider.close()


@pytest.mark.parametrize(
    ("provider_id", "url", "token_limit"),
    [
        ("openai", "https://api.openai.com/v1/chat/completions", "max_completion_tokens"),
        ("anthropic", "https://api.anthropic.com/v1/chat/completions", "max_tokens"),
        ("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "max_tokens"),
    ],
)
async def test_provider_presets_keep_vision_and_tools(provider_id, url, token_limit):
    from zeno.connections import Connection
    from zeno.provider import ChatCompletions

    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,fixture"}}

    def respond(request):
        body = json.loads(request.content)
        assert request.url == url
        assert request.headers["authorization"] == "Bearer test-key"
        assert body["messages"][0]["content"][0] == image
        assert body[token_limit] == 4000 and body["tools"]
        assert "provider" not in body and "reasoning" not in body
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Done"}}]
            },
        )

    connection = Connection(id="test", provider=provider_id, model="vision-model", api_key="test-key")
    provider = ChatCompletions(Settings(), httpx.MockTransport(respond), connection=connection)
    try:
        assert (await provider.complete([{"role": "user", "content": [image]}]))["content"] == "Done"
    finally:
        await provider.close()

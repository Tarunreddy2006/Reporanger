"""Tests for OpenRouter/Gemini provider routing, .env model config, and fallback logic."""

import httpx

from app.agents.llm_client import (
    OpenRouterClient,
    create_llm_client,
    extract_json_payload,
    strip_reasoning_tags,
)
from app.core.config import Settings
from app.schemas.agents import ReviewerOutput


def test_settings_auto_detects_openrouter_and_reads_env_model() -> None:
    cfg = Settings(
        _env_file=None,
        api_key="sk-or-v1-test-key",
        llm_model="nvidia/nemotron-3-ultra-550b-a55b:free",
        llm_fallback_model="google/gemini-carbon-latest",
    )
    assert cfg.llm_provider == "openrouter"
    assert cfg.openrouter_api_key == "sk-or-v1-test-key"
    assert cfg.analyst_model == "nvidia/nemotron-3-ultra-550b-a55b:free"
    assert cfg.developer_model == "nvidia/nemotron-3-ultra-550b-a55b:free"
    assert cfg.reviewer_model == "nvidia/nemotron-3-ultra-550b-a55b:free"
    assert cfg.chat_model == "nvidia/nemotron-3-ultra-550b-a55b:free"
    assert isinstance(create_llm_client(cfg), OpenRouterClient)


def test_extract_json_handles_think_tags_and_fences() -> None:
    raw = (
        "<think>Analyzing code quality step by step...</think>\n"
        "```json\n"
        '{"approved": true, "review_score": 92, "feedback": "Good", "blocking_issues": []}\n'
        "```"
    )
    assert "<think>" not in strip_reasoning_tags(raw)
    parsed = extract_json_payload(raw)
    assert parsed["approved"] is True
    assert parsed["review_score"] == 92


def test_openrouter_client_falls_back_on_primary_model_error(monkeypatch) -> None:
    cfg = Settings(
        _env_file=None,
        llm_provider="openrouter",
        api_key="sk-or-v1-test-key",
        llm_model="nvidia/nemotron-3-ultra-550b-a55b:free",
        llm_fallback_model="google/gemini-carbon-latest",
    )
    client = OpenRouterClient(cfg)
    attempted_models = []

    def fake_post(self, url, headers=None, json=None):
        attempted_models.append(json["model"])
        req = httpx.Request("POST", url)
        if json["model"] == "nvidia/nemotron-3-ultra-550b-a55b:free":
            return httpx.Response(429, text="rate limited", request=req)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"approved": true, "review_score": 91, "feedback": "Fallback passed", "blocking_issues": []}'
                        }
                    }
                ],
                "usage": {"total_tokens": 111},
            },
            request=req,
        )

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    res = client.generate_structured(
        model_name=cfg.reviewer_model,
        system_instruction="Verify",
        contents=["code"],
        response_schema=ReviewerOutput,
    )

    assert attempted_models == [
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "google/gemini-carbon-latest",
    ]
    assert res.model_used == "google/gemini-carbon-latest"
    assert res.tokens_used == 111
    assert isinstance(res.parsed, ReviewerOutput)
    assert res.parsed.approved is True

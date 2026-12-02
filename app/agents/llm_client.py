"""Multi-provider LLM client supporting OpenRouter (REST) and Google Gemini SDK."""

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Protocol, Type, TypeVar

from google import genai
from google.genai import types
import httpx
from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)
THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


@dataclass
class ToolInvocation:
    """Normalized record of a function call emitted by the LLM."""

    name: str
    args: Dict[str, Any]


@dataclass
class LLMResult:
    """Normalized response wrapper containing text, parsed model, tools, and telemetry."""

    text: str = ""
    parsed: Optional[Any] = None
    tool_calls: List[ToolInvocation] = field(default_factory=list)
    tokens_used: int = 0
    latency_ms: int = 0
    model_used: str = ""
    reasoning_details: Optional[Any] = None


class LLMClientProtocol(Protocol):
    """Protocol implemented by OpenRouterClient, GeminiClientWrapper, and test mocks."""

    def is_configured(self) -> bool: ...
    def supports_files_api(self) -> bool: ...
    def upload_context_file(self, file_path: Path, display_name: str) -> str: ...
    def get_file(self, file_name: str) -> Any: ...
    def generate_structured(
        self,
        *,
        model_name: str,
        system_instruction: str,
        contents: List[Any],
        response_schema: Type[TModel],
        temperature: float = 0.2,
    ) -> LLMResult: ...
    def generate_with_tools(
        self,
        *,
        model_name: str,
        system_instruction: str,
        contents: List[Any],
        function_declarations: List[Dict[str, Any]],
        mode: str = "AUTO",
        temperature: float = 0.2,
    ) -> LLMResult: ...


SAVE_CODE_TOOL_SPEC: Dict[str, Any] = {
    "name": "save_code_tool",
    "description": "Save complete refactored source code to an output artifact file.",
    "parameters_json_schema": {
        "type": "object",
        "properties": {
            "filename": {
                "type": "string",
                "description": "Target filename (e.g. service.py)",
            },
            "content": {
                "type": "string",
                "description": "Complete, runnable refactored file contents",
            },
        },
        "required": ["filename", "content"],
    },
}


def strip_reasoning_tags(text: str) -> str:
    """Remove <think>...</think> reasoning blocks emitted by reasoning models."""
    return THINK_TAG_RE.sub("", text).strip()


def extract_json_payload(raw_text: str) -> Optional[Any]:
    """Extract a JSON object from raw text, markdown fences, or reasoning responses."""
    cleaned = strip_reasoning_tags(raw_text)
    if not cleaned:
        return None

    # Direct parse
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Fenced ```json ... ``` block
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.IGNORECASE)
    if fence_match:
        try:
            return json.loads(fence_match.group(1).strip())
        except json.JSONDecodeError:
            pass

    # Outermost braces fallback
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError:
            pass
    return None


class OpenRouterClient:
    """OpenRouter OpenAI-compatible HTTP client with automatic fallback model support."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def is_configured(self) -> bool:
        """Return True when an OpenRouter API key is configured."""
        return bool((self.settings.openrouter_api_key or self.settings.api_key).strip())

    def supports_files_api(self) -> bool:
        """OpenRouter uses inline/DB context instead of Google Gemini Files API."""
        return False

    def upload_context_file(self, file_path: Path, display_name: str) -> str:
        raise NotImplementedError("OpenRouter provider does not use Gemini Files API.")

    def get_file(self, file_name: str) -> Any:
        return None

    def _api_key(self) -> str:
        key = (self.settings.openrouter_api_key or self.settings.api_key).strip()
        if not key:
            raise RuntimeError(
                "OpenRouter API key (API_KEY or OPENROUTER_API_KEY) is not configured in .env."
            )
        return key

    @staticmethod
    def _flatten_contents(contents: List[Any]) -> str:
        parts = [str(item) for item in contents if isinstance(item, str) and item.strip()]
        return "\n\n".join(parts)

    def _chat_completions_url(self) -> str:
        """Resolve chat completions endpoint without duplicating /chat/completions."""
        base = self.settings.openrouter_base_url.strip().rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _post_chat_completion(
        self, payload: Dict[str, Any], timeout: float = 180.0
    ) -> Dict[str, Any]:
        url = self._chat_completions_url()
        headers = {
            "Authorization": f"Bearer {self._api_key()}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/Tarunreddy2006/Reporanger",
            "X-Title": self.settings.app_name,
        }
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                raise httpx.HTTPStatusError(
                    f"OpenRouter HTTP {resp.status_code}: {resp.text[:500]}",
                    request=resp.request,
                    response=resp,
                )
            return resp.json()

    def _request_with_fallback(
        self,
        *,
        primary_model: str,
        build_payload: Any,
    ) -> tuple[Dict[str, Any], str, int]:
        models_to_try = [primary_model]
        fallback = self.settings.llm_fallback_model.strip()
        if fallback and fallback != primary_model:
            models_to_try.append(fallback)

        last_exc: Optional[Exception] = None
        for idx, model in enumerate(models_to_try):
            payload = build_payload(model)
            start = time.perf_counter()
            try:
                data = self._post_chat_completion(payload)
                latency_ms = int((time.perf_counter() - start) * 1000)
                return data, model, latency_ms
            except httpx.HTTPStatusError as exc:
                last_exc = exc
                status = exc.response.status_code
                # Retry without optional response_format / tool_choice / reasoning if rejected by model
                if status == 400 and (
                    "response_format" in payload
                    or "tool_choice" in payload
                    or "reasoning" in payload
                ):
                    stripped = dict(payload)
                    stripped.pop("response_format", None)
                    stripped.pop("tool_choice", None)
                    stripped.pop("reasoning", None)
                    try:
                        data = self._post_chat_completion(stripped)
                        latency_ms = int((time.perf_counter() - start) * 1000)
                        return data, model, latency_ms
                    except Exception as inner_exc:
                        last_exc = inner_exc

                # Brief retry for transient upstream 5xx overload before switching models
                if status in {502, 503, 504}:
                    time.sleep(1.5)
                    try:
                        data = self._post_chat_completion(payload)
                        latency_ms = int((time.perf_counter() - start) * 1000)
                        return data, model, latency_ms
                    except Exception as retry_exc:
                        last_exc = retry_exc

                if idx + 1 < len(models_to_try):
                    logger.warning(
                        "OpenRouter model %s failed (%s); falling back to %s",
                        model,
                        exc,
                        models_to_try[idx + 1],
                    )
            except Exception as exc:
                last_exc = exc
                if idx + 1 < len(models_to_try):
                    logger.warning(
                        "OpenRouter call error for %s (%s); falling back to %s",
                        model,
                        exc,
                        models_to_try[idx + 1],
                    )

        assert last_exc is not None
        raise last_exc

    def generate_structured(
        self,
        *,
        model_name: str,
        system_instruction: str,
        contents: List[Any],
        response_schema: Type[TModel],
        temperature: float = 0.2,
    ) -> LLMResult:
        """Request schema-validated JSON output from OpenRouter."""
        schema_json = json.dumps(response_schema.model_json_schema(), indent=2)
        augmented_system = (
            f"{system_instruction}\n\n"
            "OUTPUT REQUIREMENT: Respond strictly with a single valid JSON object matching "
            f"this JSON Schema (no surrounding commentary):\n{schema_json}"
        )
        user_text = self._flatten_contents(contents)

        def build_payload(model: str) -> Dict[str, Any]:
            body: Dict[str, Any] = {
                "model": model,
                "temperature": temperature,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": augmented_system},
                    {"role": "user", "content": user_text},
                ],
            }
            if self.settings.openrouter_reasoning_enabled:
                body["reasoning"] = {"enabled": True}
            return body

        data, used_model, latency_ms = self._request_with_fallback(
            primary_model=model_name,
            build_payload=build_payload,
        )
        message = (data.get("choices") or [{}])[0].get("message", {})
        raw_content = message.get("content") or message.get("reasoning") or ""
        raw_text = strip_reasoning_tags(raw_content)
        tokens = int((data.get("usage") or {}).get("total_tokens", 0) or 0)

        parsed = None
        payload_obj = extract_json_payload(raw_text)
        if payload_obj is not None:
            try:
                parsed = response_schema.model_validate(payload_obj)
            except Exception as exc:
                logger.warning("Structured Pydantic validation fallback failed: %s", exc)

        return LLMResult(
            text=raw_text,
            parsed=parsed,
            tokens_used=tokens,
            latency_ms=latency_ms,
            model_used=used_model,
            reasoning_details=message.get("reasoning_details"),
        )

    def generate_with_tools(
        self,
        *,
        model_name: str,
        system_instruction: str,
        contents: List[Any],
        function_declarations: List[Dict[str, Any]],
        mode: str = "AUTO",
        temperature: float = 0.2,
    ) -> LLMResult:
        """Invoke OpenRouter with OpenAI-compatible function tool definitions."""
        user_text = self._flatten_contents(contents)
        tools_payload = [
            {
                "type": "function",
                "function": {
                    "name": spec["name"],
                    "description": spec["description"],
                    "parameters": spec["parameters_json_schema"],
                },
            }
            for spec in function_declarations
        ]

        def build_payload(model: str) -> Dict[str, Any]:
            body: Dict[str, Any] = {
                "model": model,
                "temperature": temperature,
                "messages": [
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": user_text},
                ],
            }
            if tools_payload:
                body["tools"] = tools_payload
                body["tool_choice"] = "required" if mode.upper() == "ANY" else "auto"
            if self.settings.openrouter_reasoning_enabled:
                body["reasoning"] = {"enabled": True}
            return body

        data, used_model, latency_ms = self._request_with_fallback(
            primary_model=model_name,
            build_payload=build_payload,
        )
        message = (data.get("choices") or [{}])[0].get("message", {})
        raw_content = message.get("content") or message.get("reasoning") or ""
        raw_text = strip_reasoning_tags(raw_content)
        tokens = int((data.get("usage") or {}).get("total_tokens", 0) or 0)

        invocations: List[ToolInvocation] = []
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function") or {}
            name = fn.get("name", "")
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed_args = (
                    json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                )
            except json.JSONDecodeError:
                parsed_args = {}
            if name:
                invocations.append(ToolInvocation(name=name, args=parsed_args))

        return LLMResult(
            text=raw_text,
            tool_calls=invocations,
            tokens_used=tokens,
            latency_ms=latency_ms,
            model_used=used_model,
            reasoning_details=message.get("reasoning_details"),
        )


class GeminiClientWrapper:
    """Production Gemini SDK client backed by google-genai."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self._client: Optional[genai.Client] = None

    def is_configured(self) -> bool:
        """Return True when a non-empty Gemini API key is configured."""
        return bool(self.settings.gemini_api_key.strip())

    def supports_files_api(self) -> bool:
        """Google Gemini supports native Files API context caching."""
        return True

    def _get_client(self) -> genai.Client:
        if not self.is_configured():
            raise RuntimeError(
                "GEMINI_API_KEY (or API_KEY) is not configured in the environment or .env file."
            )
        if self._client is None:
            self._client = genai.Client(api_key=self.settings.gemini_api_key.strip())
        return self._client

    def upload_context_file(self, file_path: Path, display_name: str) -> str:
        """Upload a repository context file to Gemini Files API and wait until active."""
        client = self._get_client()
        uploaded = client.files.upload(
            file=str(file_path),
            config=types.UploadFileConfig(display_name=display_name, mime_type="text/plain"),
        )
        deadline = time.monotonic() + 60.0
        while getattr(uploaded.state, "name", "") == "PROCESSING" and time.monotonic() < deadline:
            time.sleep(1.0)
            uploaded = client.files.get(name=uploaded.name)
        return uploaded.name

    def get_file(self, file_name: str) -> Any:
        """Retrieve a Gemini File reference by resource name."""
        client = self._get_client()
        return client.files.get(name=file_name)

    @staticmethod
    def _extract_tokens(response: Any) -> int:
        usage = getattr(response, "usage_metadata", None)
        if usage is None:
            return 0
        total = getattr(usage, "total_token_count", None)
        return total if isinstance(total, int) else 0

    @staticmethod
    def _extract_tool_calls(response: Any) -> List[ToolInvocation]:
        invocations: List[ToolInvocation] = []
        direct_calls = getattr(response, "function_calls", None) or []
        for fc in direct_calls:
            invocations.append(ToolInvocation(name=fc.name, args=dict(fc.args or {})))
        if invocations:
            return invocations

        candidates = getattr(response, "candidates", None) or []
        if candidates and getattr(candidates[0], "content", None):
            parts = getattr(candidates[0].content, "parts", None) or []
            for part in parts:
                fc = getattr(part, "function_call", None)
                if fc is not None:
                    invocations.append(
                        ToolInvocation(name=fc.name, args=dict(fc.args or {}))
                    )
        return invocations

    @staticmethod
    def _safety_settings() -> List[types.SafetySetting]:
        return [
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
                threshold=types.HarmBlockThreshold.BLOCK_NONE,
            )
        ]

    def generate_structured(
        self,
        *,
        model_name: str,
        system_instruction: str,
        contents: List[Any],
        response_schema: Type[TModel],
        temperature: float = 0.2,
    ) -> LLMResult:
        """Generate a schema-validated Pydantic response via Gemini structured outputs."""
        client = self._get_client()
        start = time.perf_counter()
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=temperature,
            response_mime_type="application/json",
            response_schema=response_schema,
            safety_settings=self._safety_settings(),
        )
        response = client.models.generate_content(
            model=model_name,
            contents=contents,
            config=config,
        )
        latency_ms = int((time.perf_counter() - start) * 1000)

        parsed = getattr(response, "parsed", None)
        text = getattr(response, "text", None) or ""
        if parsed is None and text:
            payload = extract_json_payload(text)
            if payload is not None:
                try:
                    parsed = response_schema.model_validate(payload)
                except Exception as exc:
                    logger.warning("Structured JSON parse fallback failed: %s", exc)

        return LLMResult(
            text=text,
            parsed=parsed,
            tokens_used=self._extract_tokens(response),
            latency_ms=latency_ms,
            model_used=model_name,
        )

    def generate_with_tools(
        self,
        *,
        model_name: str,
        system_instruction: str,
        contents: List[Any],
        function_declarations: List[Dict[str, Any]],
        mode: str = "AUTO",
        temperature: float = 0.2,
    ) -> LLMResult:
        """Generate content with Gemini function declarations enabled."""
        client = self._get_client()
        start = time.perf_counter()

        declarations = [
            types.FunctionDeclaration(
                name=spec["name"],
                description=spec["description"],
                parameters_json_schema=spec["parameters_json_schema"],
            )
            for spec in function_declarations
        ]
        tool = types.Tool(function_declarations=declarations)
        fc_mode = getattr(
            types.FunctionCallingConfigMode,
            mode.upper(),
            types.FunctionCallingConfigMode.AUTO,
        )
        tool_config = types.ToolConfig(
            function_calling_config=types.FunctionCallingConfig(mode=fc_mode)
        )

        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=temperature,
            tools=[tool],
            tool_config=tool_config,
            safety_settings=self._safety_settings(),
        )
        response = client.models.generate_content(
            model=model_name,
            contents=contents,
            config=config,
        )
        latency_ms = int((time.perf_counter() - start) * 1000)

        return LLMResult(
            text=getattr(response, "text", None) or "",
            tool_calls=self._extract_tool_calls(response),
            tokens_used=self._extract_tokens(response),
            latency_ms=latency_ms,
            model_used=model_name,
        )


def create_llm_client(settings: Optional[Settings] = None) -> LLMClientProtocol:
    """Factory returning the active LLM client based on Settings.llm_provider."""
    cfg = settings or get_settings()
    if cfg.llm_provider == "openrouter":
        return OpenRouterClient(cfg)
    return GeminiClientWrapper(cfg)

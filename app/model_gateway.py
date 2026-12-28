"""
ARK Model Gateway & Provider Abstraction Layer.

Provides a unified, provider-independent model interface for ARK.
Supports:
  1. Groq (default, cloud high-throughput reasoning)
  2. Ollama (local-first models via native REST adapter)
  3. Extensible provider protocol for future backends

Preserves task routing, tier classification, usage tracking, vision reasoning,
and 100% backward compatibility for all existing ARK capabilities.
"""

import os
import json
import base64
import mimetypes
import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Set, Tuple
from datetime import datetime
import requests
from dotenv import load_dotenv

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
)
from langchain_core.outputs import ChatGeneration, ChatResult

load_dotenv()

logger = logging.getLogger("ark.model_gateway")

# ── Capabilities ────────────────────────────────────────────────────────────
CAPABILITY_TEXT = "text"
CAPABILITY_STRUCTURED_OUTPUT = "structured_output"
CAPABILITY_VISION = "vision"


# ── Exceptions ──────────────────────────────────────────────────────────────
class ModelGatewayError(Exception):
    """Base exception for Model Gateway errors."""
    pass


class ConfigurationError(ModelGatewayError):
    """Raised when required configuration or API keys are missing/invalid."""
    pass


class ProviderUnavailableError(ModelGatewayError):
    """Raised when a selected model provider is offline, unreachable, or missing credentials."""
    pass


class ModelUnavailableError(ModelGatewayError):
    """Raised when a specific model is not found on the active provider."""
    pass


class CapabilityNotSupportedError(ModelGatewayError):
    """Raised when a requested capability (e.g. vision) is not supported by the provider/model."""
    pass


# ── Task Routing Constants ──────────────────────────────────────────────────
FAST = "FAST"
STRONG = "STRONG"

TASK_ROUTING = {
    "simple_chat":          (FAST,   0.7),
    "query_classification": (FAST,   0.0),
    "intent_routing":       (FAST,   0.0),
    "planning":             (FAST,   0.0),
    # Explicit STRONG-tier planning for a goal app.request_complexity's
    # zero-LLM classifier flags as multi-step/document/open-ended (see
    # AgentRuntime._choose_planning_task_type) -- before this existed,
    # EVERY planning call used FAST regardless of real complexity; only
    # a raw character-length overflow ever promoted one to STRONG.
    # Config-switchable via ARK_ADAPTIVE_TIER_ROUTING (default on).
    "planning_complex":     (STRONG, 0.0),
    "query_rewrite":        (FAST,   0.0),
    "fact_extraction":      (FAST,   0.0),
    "answer_generation":    (STRONG, 0.3),
    "verification":         (STRONG, 0.0),
    "code_generation":      (STRONG, 0.2),
    "vision":               (STRONG, 0.2),
}
DEFAULT_ROUTING = (STRONG, 0.0)
LONG_INPUT_THRESHOLD = 2000

USAGE_LOG_FILE = os.path.join("vector_store", "model_usage.json")


# ── Base Model Provider Interface ───────────────────────────────────────────
class BaseModelProvider(ABC):
    """
    Abstract Base Class for all ARK Model Providers.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Identifier for the provider (e.g. 'groq', 'ollama')."""
        pass

    @property
    @abstractmethod
    def capabilities(self) -> Set[str]:
        """Set of supported capabilities."""
        pass

    @abstractmethod
    def is_available(self) -> bool:
        """Returns True if the provider is configured and reachable."""
        pass

    @abstractmethod
    def get_chat_model(
        self,
        task_type: str,
        text_length: int = 0,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> BaseChatModel:
        """Returns a LangChain-compatible BaseChatModel instance for the task."""
        pass

    @abstractmethod
    def describe_image(self, image_path: str, prompt: Optional[str] = None) -> str:
        """Sends an image to the vision model and returns factual description."""
        pass

    def describe_image_bytes(self, image_bytes: bytes, mime_type: str = "image/png", prompt: Optional[str] = None) -> str:
        """
        Same as describe_image(), but takes raw image bytes directly --
        no file is read, written, or required to exist anywhere.
        Added for app.screen_qa's ask_about_screen tool, whose explicit
        requirement is that a captured screenshot is NEVER saved to disk
        at any point. Default implementation here (not abstract, so
        existing subclasses don't need to change) raises
        CapabilityNotSupportedError -- only providers that override this
        (GroqProvider) actually support it.
        """
        raise CapabilityNotSupportedError(f"{type(self).__name__} does not support describe_image_bytes().")


# ── Native Ollama Chat Model (LangChain BaseChatModel adapter) ───────────────
class NativeOllamaChatModel(BaseChatModel):
    """
    Minimal, robust LangChain BaseChatModel adapter for Ollama /api/chat.
    Uses existing requests library with zero extra dependencies.
    """

    model_name: str = "llama3.2"
    base_url: str = "http://localhost:11434"
    temperature: float = 0.7
    max_tokens: Optional[int] = None
    timeout: float = 45.0

    @property
    def _llm_type(self) -> str:
        return "ollama-chat"

    def _convert_messages(self, messages: List[BaseMessage]) -> List[Dict[str, Any]]:
        ollama_msgs = []
        for msg in messages:
            if isinstance(msg, SystemMessage):
                role = "system"
            elif isinstance(msg, HumanMessage):
                role = "user"
            elif isinstance(msg, AIMessage):
                role = "assistant"
            else:
                role = getattr(msg, "role", "user")

            ollama_msgs.append({
                "role": role,
                "content": str(msg.content),
            })
        return ollama_msgs

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Optional[Any] = None,
        **kwargs: Any,
    ) -> ChatResult:
        payload_messages = self._convert_messages(messages)
        endpoint = f"{self.base_url.rstrip('/')}/api/chat"

        options: Dict[str, Any] = {"temperature": self.temperature}
        if self.max_tokens is not None:
            options["num_predict"] = self.max_tokens
        if stop:
            options["stop"] = stop

        payload = {
            "model": self.model_name,
            "messages": payload_messages,
            "stream": False,
            "options": options,
        }

        try:
            resp = requests.post(endpoint, json=payload, timeout=self.timeout)
        except requests.exceptions.ConnectionError as ce:
            raise ProviderUnavailableError(
                f"Ollama server is unreachable at '{self.base_url}'. "
                "Ensure Ollama is running (`ollama serve`) or switch to ARK_MODEL_PROVIDER=groq."
            ) from ce
        except requests.exceptions.Timeout as te:
            raise ProviderUnavailableError(
                f"Ollama request timed out after {self.timeout}s at '{self.base_url}'."
            ) from te
        except Exception as e:
            raise ModelGatewayError(f"Ollama request error: {e}") from e

        if resp.status_code == 404:
            raise ModelUnavailableError(
                f"Ollama model '{self.model_name}' was not found. "
                f"Pull the model first via `ollama pull {self.model_name}`."
            )

        if resp.status_code != 200:
            raise ModelGatewayError(
                f"Ollama returned HTTP {resp.status_code}: {resp.text}"
            )

        try:
            data = resp.json()
            message_dict = data.get("message", {})
            content = message_dict.get("content", "")

            # Preserve metadata honestly from Ollama response
            response_metadata = {
                "model": data.get("model", self.model_name),
                "total_duration": data.get("total_duration"),
                "eval_count": data.get("eval_count"),
                "eval_duration": data.get("eval_duration"),
                "prompt_eval_count": data.get("prompt_eval_count"),
            }

            ai_message = AIMessage(content=content, response_metadata=response_metadata)
            return ChatResult(generations=[ChatGeneration(message=ai_message)])
        except Exception as parse_err:
            raise ModelGatewayError(f"Failed to parse Ollama response: {parse_err}") from parse_err


# ── Groq Provider Implementation ────────────────────────────────────────────
class GroqProvider(BaseModelProvider):
    """
    Groq Cloud Provider wrapping langchain_groq.ChatGroq and groq.Groq client.
    """

    def __init__(self):
        self._fast_model = os.getenv("ARK_FAST_MODEL") or os.getenv("ARK_MODEL_NAME") or "openai/gpt-oss-20b"
        self._strong_model = os.getenv("ARK_STRONG_MODEL") or os.getenv("ARK_MODEL_NAME") or "openai/gpt-oss-120b"
        # Live-checked against Groq's real /v1/models endpoint (see
        # check_models.py): qwen3.6-27b is gone from this key's model list
        # (a real 404, not a rate limit -- genuinely retired), replaced by
        # qwen3.8-27b, its direct successor and -- as of this check -- the
        # ONLY model on this key with "image" in input_modalities. Re-run
        # check_models.py (prints full metadata incl. input_modalities) to
        # re-verify if this 404s again later.
        self._vision_model = os.getenv("ARK_VISION_MODEL") or "qwen/qwen3.8-27b"
        self._chat_cache: Dict[Tuple[str, float, Optional[int]], BaseChatModel] = {}

    @property
    def name(self) -> str:
        return "groq"

    @property
    def capabilities(self) -> Set[str]:
        return {CAPABILITY_TEXT, CAPABILITY_STRUCTURED_OUTPUT, CAPABILITY_VISION}

    def is_available(self) -> bool:
        return bool(os.getenv("GROQ_API_KEY"))

    def _classify_model(self, task_type: str, text_length: int = 0) -> Tuple[str, str, float]:
        tier, default_temp = TASK_ROUTING.get(task_type, DEFAULT_ROUTING)
        if tier == FAST and text_length > LONG_INPUT_THRESHOLD:
            tier = STRONG

        model = self._fast_model if tier == FAST else self._strong_model
        return tier, model, default_temp

    def get_chat_model(
        self,
        task_type: str,
        text_length: int = 0,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> BaseChatModel:
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            raise ConfigurationError(
                "GROQ_API_KEY environment variable is not set. "
                "Please configure GROQ_API_KEY or set ARK_MODEL_PROVIDER=ollama."
            )

        tier, model, default_temp = self._classify_model(task_type, text_length)
        eff_temp = default_temp if temperature is None else temperature

        cache_key = (model, eff_temp, max_tokens)
        if cache_key not in self._chat_cache:
            try:
                from langchain_groq import ChatGroq
            except ImportError as ie:
                raise ConfigurationError(
                    "langchain_groq package is not installed. Run `pip install langchain_groq`."
                ) from ie

            kwargs: Dict[str, Any] = {
                "api_key": api_key,
                "model_name": model,
                "temperature": eff_temp,
            }
            if max_tokens is not None:
                kwargs["max_tokens"] = max_tokens
            # Fail fast when the model can't be reached or is rate-limited
            # (app.model_errors turns the failure into a friendly message).
            from app import model_errors
            kwargs["timeout"] = model_errors.request_timeout()
            kwargs["max_retries"] = model_errors.max_retries()

            self._chat_cache[cache_key] = ChatGroq(**kwargs)

        return self._chat_cache[cache_key]

    def describe_image(self, image_path: str, prompt: Optional[str] = None) -> str:
        # Checked in this exact order (api key, then file) to preserve
        # describe_image's pre-existing, tested behavior -- a missing
        # key is reported even when the path is also bad.
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            return "Error: GROQ_API_KEY is not set. Please set GROQ_API_KEY in your .env file."

        if not os.path.exists(image_path):
            return f"Error: image file not found at '{image_path}'"

        ext = os.path.splitext(image_path)[1].lower()
        if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
            return f"Error: unsupported image format '{ext}' — please use PNG, JPG, or WEBP."

        mime_type = mimetypes.guess_type(image_path)[0] or "image/png"
        with open(image_path, "rb") as f:
            image_bytes = f.read()
        return self.describe_image_bytes(image_bytes, mime_type=mime_type, prompt=prompt)

    def describe_image_bytes(self, image_bytes: bytes, mime_type: str = "image/png", prompt: Optional[str] = None) -> str:
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            return "Error: GROQ_API_KEY is not set. Please set GROQ_API_KEY in your .env file."

        try:
            from groq import Groq
            client = Groq(api_key=api_key)

            b64_image = base64.b64encode(image_bytes).decode("utf-8")

            default_prompt = (
                "Describe this image in detail and factually. Cover: what objects or "
                "subjects are visible, any text visible in the image (transcribe it "
                "exactly as shown), and if it's a chart, diagram, or graph, explain "
                "what it shows."
            )
            final_prompt = prompt.strip() if prompt and prompt.strip() else default_prompt

            response = client.chat.completions.create(
                model=self._vision_model,
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": final_prompt},
                        {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64_image}"}},
                    ],
                }],
                temperature=0.2,
                max_tokens=1024,
                reasoning_effort="none",
            )
            content = response.choices[0].message.content
            return content.strip() if content else "The vision model returned an empty response."
        except Exception as e:
            return f"Error: failed to analyze image with Groq vision — {type(e).__name__}: {e}"


# ── Ollama Provider Implementation ──────────────────────────────────────────
class OllamaProvider(BaseModelProvider):
    """
    Ollama Local Provider connecting directly to Ollama REST API.
    """

    def __init__(self):
        self._base_url = os.getenv("ARK_OLLAMA_BASE_URL") or "http://localhost:11434"
        self._fast_model = (
            os.getenv("ARK_OLLAMA_FAST_MODEL")
            or os.getenv("ARK_OLLAMA_MODEL")
            or os.getenv("ARK_MODEL_NAME")
            or "llama3.2"
        )
        self._strong_model = (
            os.getenv("ARK_OLLAMA_STRONG_MODEL")
            or os.getenv("ARK_OLLAMA_MODEL")
            or os.getenv("ARK_MODEL_NAME")
            or "llama3.2"
        )
        self._vision_model = (
            os.getenv("ARK_OLLAMA_VISION_MODEL")
            or "llama3.2-vision"
        )
        self._chat_cache: Dict[Tuple[str, float, Optional[int]], BaseChatModel] = {}

    @property
    def name(self) -> str:
        return "ollama"

    @property
    def capabilities(self) -> Set[str]:
        caps = {CAPABILITY_TEXT, CAPABILITY_STRUCTURED_OUTPUT}
        if self._vision_model:
            caps.add(CAPABILITY_VISION)
        return caps

    def is_available(self) -> bool:
        try:
            resp = requests.get(f"{self._base_url.rstrip('/')}/api/tags", timeout=1.5)
            return resp.status_code == 200
        except Exception:
            return False

    def _classify_model(self, task_type: str, text_length: int = 0) -> Tuple[str, str, float]:
        tier, default_temp = TASK_ROUTING.get(task_type, DEFAULT_ROUTING)
        if tier == FAST and text_length > LONG_INPUT_THRESHOLD:
            tier = STRONG

        model = self._fast_model if tier == FAST else self._strong_model
        return tier, model, default_temp

    def get_chat_model(
        self,
        task_type: str,
        text_length: int = 0,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> BaseChatModel:
        tier, model, default_temp = self._classify_model(task_type, text_length)
        eff_temp = default_temp if temperature is None else temperature

        cache_key = (model, eff_temp, max_tokens)
        if cache_key not in self._chat_cache:
            self._chat_cache[cache_key] = NativeOllamaChatModel(
                model_name=model,
                base_url=self._base_url,
                temperature=eff_temp,
                max_tokens=max_tokens,
            )
        return self._chat_cache[cache_key]

    def describe_image(self, image_path: str, prompt: Optional[str] = None) -> str:
        if not self._vision_model:
            raise CapabilityNotSupportedError(
                "Ollama vision model is not configured. Set ARK_OLLAMA_VISION_MODEL (e.g. 'llama3.2-vision' or 'llava')."
            )

        if not os.path.exists(image_path):
            return f"Error: image file not found at '{image_path}'"

        ext = os.path.splitext(image_path)[1].lower()
        if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
            return f"Error: unsupported image format '{ext}' — please use PNG, JPG, or WEBP."

        with open(image_path, "rb") as f:
            image_bytes = f.read()
        return self.describe_image_bytes(image_bytes, prompt=prompt)

    def describe_image_bytes(self, image_bytes: bytes, mime_type: str = "image/png", prompt: Optional[str] = None) -> str:
        if not self._vision_model:
            raise CapabilityNotSupportedError(
                "Ollama vision model is not configured. Set ARK_OLLAMA_VISION_MODEL (e.g. 'llama3.2-vision' or 'llava')."
            )

        try:
            b64_image = base64.b64encode(image_bytes).decode("utf-8")

            default_prompt = (
                "Describe this image in detail and factually. Cover: what objects or "
                "subjects are visible, any text visible in the image (transcribe it "
                "exactly as shown), and if it's a chart, diagram, or graph, explain "
                "what it shows."
            )
            final_prompt = prompt.strip() if prompt and prompt.strip() else default_prompt

            endpoint = f"{self._base_url.rstrip('/')}/api/chat"
            payload = {
                "model": self._vision_model,
                "messages": [{
                    "role": "user",
                    "content": final_prompt,
                    "images": [b64_image],
                }],
                "stream": False,
                "options": {"temperature": 0.2},
            }

            resp = requests.post(endpoint, json=payload, timeout=60.0)
            if resp.status_code == 404:
                return (
                    f"Error: Ollama vision model '{self._vision_model}' is not installed. "
                    f"Run `ollama pull {self._vision_model}`."
                )
            if resp.status_code != 200:
                return f"Error: Ollama returned status {resp.status_code}: {resp.text}"

            data = resp.json()
            content = data.get("message", {}).get("content", "")
            return content.strip() if content else "The vision model returned an empty response."
        except requests.exceptions.ConnectionError:
            return (
                f"Error: Ollama server is unreachable at '{self._base_url}'. "
                "Ensure Ollama is running (`ollama serve`)."
            )
        except Exception as e:
            return f"Error: failed to analyze image with Ollama vision — {type(e).__name__}: {e}"


# ── Model Gateway Dispatcher ────────────────────────────────────────────────
class ModelGateway:
    """
    Central Model Gateway managing provider selection, tier routing, and usage logs.
    """

    def __init__(self):
        self._providers: Dict[str, BaseModelProvider] = {
            "groq": GroqProvider(),
            "ollama": OllamaProvider(),
        }

    def get_provider(self, provider_name: Optional[str] = None) -> BaseModelProvider:
        name = (provider_name or os.getenv("ARK_MODEL_PROVIDER") or "groq").strip().lower()
        provider = self._providers.get(name)
        if not provider:
            supported = ", ".join(self._providers.keys())
            raise ConfigurationError(
                f"Unsupported model provider '{name}'. Supported providers: {supported}."
            )
        return provider

    def get_active_provider(self) -> BaseModelProvider:
        return self.get_provider()

    def get_llm(
        self,
        task_type: str = "general_chat",
        text_length: int = 0,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> BaseChatModel:
        provider = self.get_active_provider()
        llm = provider.get_chat_model(
            task_type=task_type,
            text_length=text_length,
            temperature=temperature,
            max_tokens=max_tokens,
        )

        tier, _ = TASK_ROUTING.get(task_type, DEFAULT_ROUTING)
        if tier == FAST and text_length > LONG_INPUT_THRESHOLD:
            tier = STRONG

        model_name = getattr(llm, "model_name", getattr(llm, "model", provider.name))
        _log_usage(task_type, tier, str(model_name))
        return llm

    def describe_image(self, image_path: str, question: Optional[str] = None) -> str:
        provider = self.get_active_provider()
        return provider.describe_image(image_path=image_path, prompt=question)

    def describe_image_bytes(self, image_bytes: bytes, mime_type: str = "image/png", question: Optional[str] = None) -> str:
        provider = self.get_active_provider()
        return provider.describe_image_bytes(image_bytes=image_bytes, mime_type=mime_type, prompt=question)

    def get_capabilities(self, provider_name: Optional[str] = None) -> Set[str]:
        return self.get_provider(provider_name).capabilities


# ── Global Gateway Singleton & Public Helpers ───────────────────────────────
_gateway = ModelGateway()


def get_llm(
    task_type: str = "general_chat",
    text_length: int = 0,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
) -> BaseChatModel:
    """
    Returns a LangChain-compatible chat model configured for the specified task type,
    using the active provider (default Groq, or Ollama if configured).
    """
    return _gateway.get_llm(
        task_type=task_type,
        text_length=text_length,
        temperature=temperature,
        max_tokens=max_tokens,
    )


def describe_image(image_path: str, question: Optional[str] = None) -> str:
    """
    Multimodal image description using the active model provider.
    """
    return _gateway.describe_image(image_path=image_path, question=question)


def describe_image_bytes(image_bytes: bytes, mime_type: str = "image/png", question: Optional[str] = None) -> str:
    """
    Same as describe_image(), but takes raw image bytes directly -- no
    file is ever read, written, or required to exist. Used by
    app.screen_qa's ask_about_screen tool, whose captured screenshot
    must never touch disk.
    """
    return _gateway.describe_image_bytes(image_bytes=image_bytes, mime_type=mime_type, question=question)


class _StreamedResponse:
    """Mimics a LangChain BaseChatModel.invoke() return value's one
    relevant attribute (.content) so callers of invoke_llm() need no
    other change whether a response was streamed or not."""
    def __init__(self, content: str):
        self.content = content


def invoke_llm(llm: BaseChatModel, messages: List[BaseMessage], on_token=None):
    """
    Single call site for "ask this chat model for a response, optionally
    streaming tokens as they arrive" -- used by the latency-reduction
    task's streaming feature (item 3) so app.chat/app.web_mode/
    app.doc_mode don't each reimplement the same streaming-vs-invoke
    branch. When `on_token` is None (the default -- every pre-existing
    caller), behavior is EXACTLY llm.invoke(messages), unchanged. When
    `on_token` is given, streams via llm.stream(messages) (LangChain's
    standard provider-agnostic streaming interface -- ChatGroq genuinely
    streams token-by-token, not one invoke wrapped as a single chunk),
    calling on_token(delta) for each non-empty text delta as it arrives,
    and returns an object whose .content is the full accumulated text --
    same shape contract as llm.invoke()'s response, so callers never
    need to branch on which path ran. A broken on_token callback is
    logged and otherwise ignored, never allowed to break generation.
    """
    if on_token is None:
        return llm.invoke(messages)

    chunks: List[str] = []
    for chunk in llm.stream(messages):
        delta = chunk.content if isinstance(chunk.content, str) else ""
        if not delta:
            continue
        chunks.append(delta)
        try:
            on_token(delta)
        except Exception as e:
            logger.warning(f"on_token callback failed, continuing generation: {e}")

    return _StreamedResponse("".join(chunks))


def get_active_provider() -> BaseModelProvider:
    """Returns the currently active BaseModelProvider."""
    return _gateway.get_active_provider()


def get_provider(provider_name: Optional[str] = None) -> BaseModelProvider:
    """Returns the requested BaseModelProvider."""
    return _gateway.get_provider(provider_name)


def get_capabilities(provider_name: Optional[str] = None) -> Set[str]:
    """Returns the capabilities supported by the active (or specified) provider."""
    return _gateway.get_capabilities(provider_name)


def classify_task(task_type: str, text_length: int = 0) -> Tuple[str, str, float]:
    """Backward-compatible helper returning (tier, model, temperature)."""
    tier, temp = TASK_ROUTING.get(task_type, DEFAULT_ROUTING)
    if tier == FAST and text_length > LONG_INPUT_THRESHOLD:
        tier = STRONG
    return tier, task_type, temp


# ── Usage Log (Preserved for analytics and UI dashboards) ────────────────────
def _load_usage() -> dict:
    if os.path.exists(USAGE_LOG_FILE):
        try:
            with open(USAGE_LOG_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "total_calls":  0,
        "fast_calls":   0,
        "strong_calls": 0,
        "call_history": [],
    }


def _save_usage(data: dict) -> None:
    os.makedirs("vector_store", exist_ok=True)
    try:
        with open(USAGE_LOG_FILE, "w") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        logger.warning(f"Failed to persist model usage stats: {e}")


def _log_usage(task_type: str, tier: str, model: str) -> None:
    data = _load_usage()
    data["total_calls"] = data.get("total_calls", 0) + 1
    data[f"{tier.lower()}_calls"] = data.get(f"{tier.lower()}_calls", 0) + 1

    data.setdefault("call_history", []).append({
        "time":      datetime.now().strftime("%H:%M:%S"),
        "task_type": task_type,
        "tier":      tier,
        "model":     model,
    })
    data["call_history"] = data["call_history"][-200:]
    _save_usage(data)


def get_usage_stats() -> dict:
    """Returns current model usage statistics."""
    return _load_usage()


def reset_usage_stats() -> None:
    """Resets model usage statistics."""
    _save_usage({
        "total_calls":  0,
        "fast_calls":   0,
        "strong_calls": 0,
        "call_history": [],
    })

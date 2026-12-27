"""Plain-language messages for model failures (demo review, Part 2).

When the model can't be reached, is rate-limited or has no key, the window
used to show the provider's raw error text ("Error code: 429 - {...}") or
"ARK execution failed.". This module turns those into one short, friendly
sentence. It only changes what is shown: nothing here decides, approves or
runs anything.

Speed: GroqProvider builds its client with `request_timeout()` and
`max_retries()` from here, so an unreachable model fails in about
CONNECT_SECONDS and a 429 comes back at once instead of being retried
behind a long Retry-After wait.
"""

import os
from typing import Optional

CONNECT_SECONDS = 3.0      # no answer to the connection -> "can't reach"
READ_SECONDS = 45.0        # an answer that started but stalls; long plans need time


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, "") or default)
        return value if value > 0 else default
    except ValueError:
        return default


def request_timeout():
    """The HTTP timeout for model calls: short to connect, longer to read."""
    connect = _env_float("ARK_MODEL_CONNECT_TIMEOUT", CONNECT_SECONDS)
    read = _env_float("ARK_MODEL_READ_TIMEOUT", READ_SECONDS)
    try:
        import httpx
        return httpx.Timeout(read, connect=connect)
    except ImportError:        # pragma: no cover - httpx ships with groq
        return (connect, read)


def max_retries() -> int:
    """No SDK retries by default: a 429 retry can sit behind a 60 s Retry-After."""
    try:
        return max(0, int(os.environ.get("ARK_MODEL_MAX_RETRIES", "0")))
    except ValueError:
        return 0


MESSAGES = {
    "rate_limited": ("The AI model is busy right now (too many requests). "
                     "Nothing was changed. Please wait a minute and try again."),
    "unreachable": ("ARK can't reach the AI model. Check the internet connection and try again. "
                    "Nothing was changed."),
    "timeout": ("The AI model took too long to answer. Nothing was changed. Please try again."),
    "no_key": ("The AI model isn't set up: no model key was found. "
               "Add it in the setup and restart ARK. Nothing was changed."),
}

# Exception class names (any provider SDK / httpx / requests), checked along the cause chain.
_BY_TYPE = {
    "RateLimitError": "rate_limited",
    "APITimeoutError": "timeout",
    "ReadTimeout": "timeout",
    "WriteTimeout": "timeout",
    "PoolTimeout": "timeout",
    "TimeoutException": "timeout",
    "Timeout": "timeout",
    "APIConnectionError": "unreachable",
    "ConnectError": "unreachable",
    "ConnectTimeout": "unreachable",
    "ConnectionError": "unreachable",
    "NetworkError": "unreachable",
}

# Fallback on the text, for errors that were re-raised as plain strings.
_BY_TEXT = (
    ("error code: 429", "rate_limited"),
    ("rate_limit", "rate_limited"),
    ("rate limit", "rate_limited"),
    ("too many requests", "rate_limited"),
    ("groq_api_key environment variable is not set", "no_key"),
    ("request timed out", "timeout"),
    ("connection error", "unreachable"),
)
# Text that only counts when the message is about the model (a tool can time out too).
_MODEL_HINTS = ("model", "groq", "llm", "ollama")
_BY_TEXT_WITH_HINT = (
    ("timed out", "timeout"),
    ("getaddrinfo failed", "unreachable"),
    ("name or service not known", "unreachable"),
    ("connection refused", "unreachable"),
    ("actively refused", "unreachable"),
    ("failed to establish a new connection", "unreachable"),
)


def _chain(exc: BaseException):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def classify(error) -> Optional[str]:
    """'rate_limited' | 'unreachable' | 'timeout' | 'no_key', or None if it isn't a model failure."""
    if error is None:
        return None
    if isinstance(error, BaseException):
        found = set()
        for e in _chain(error):
            if type(e).__name__ == "ConfigurationError" and "GROQ_API_KEY" in str(e):
                found.add("no_key")
            for klass in type(e).__mro__:
                if klass.__module__ == "builtins":      # a plain OSError/TimeoutError from a tool isn't the model
                    continue
                kind = _BY_TYPE.get(klass.__name__)
                if kind:
                    found.add(kind)
                    break
        # A connect timeout is wrapped as APITimeoutError: "can't reach" is the truer message.
        for kind in ("no_key", "rate_limited", "unreachable", "timeout"):
            if kind in found:
                return kind
        text = " ".join(str(e) for e in _chain(error))
    else:
        text = str(error)
    low = text.lower()
    for needle, kind in _BY_TEXT:
        if needle in low:
            return kind
    if any(h in low for h in _MODEL_HINTS):
        for needle, kind in _BY_TEXT_WITH_HINT:
            if needle in low:
                return kind
    return None


def friendly(error) -> Optional[str]:
    """The friendly sentence for a model failure, or None for any other error."""
    kind = classify(error)
    return MESSAGES[kind] if kind else None


def friendly_or(error, fallback: str) -> str:
    return friendly(error) or fallback

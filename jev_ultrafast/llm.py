"""Model clients, all on the OpenAI SDK: the gateway (chat and /decide) and, when set up, Jev on OpenRouter."""

import os
import time
from functools import lru_cache

import httpx2
import openai

from . import usage as log

TIMEOUT = 300
ATTEMPTS = 3
DEFAULT_MODEL = "qwen3.5:4b"
JEV_TIMEOUT = 30
DEFAULT_JEV_URL = "https://openrouter.ai/api/v1"
DEFAULT_JEV_MODEL = "typesafe/jev-1.14"
# BRAIN_MODEL=groq/<model> or xai/<model> uses that company's own API. Any other name is an OpenRouter model.
PROVIDERS = {
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "xai": ("https://api.x.ai/v1", "XAI_API_KEY"),
}
SERVICES = {"groq": "Groq", "xai": "xAI", "openrouter": "OpenRouter"}  # names in the usage log
BRAIN_TIMEOUT = 90
REQUIRED = ("LLM_BASE_URL", "LLM_API_KEY", "CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET")


def make_client(**options):
    """Build a client from the environment. Missing variables raise, naming the variable only."""
    values = {}
    for name in REQUIRED:
        values[name] = os.environ.get(name, "").strip()
        if not values[name]:
            raise RuntimeError(f"Missing environment variable {name}.")
    return openai.OpenAI(
        base_url=values["LLM_BASE_URL"],
        api_key=values["LLM_API_KEY"],
        default_headers={
            "CF-Access-Client-Id": values["CF_ACCESS_CLIENT_ID"],
            "CF-Access-Client-Secret": values["CF_ACCESS_CLIENT_SECRET"],
        },
        timeout=TIMEOUT,
        max_retries=0,
        **options,
    )


@lru_cache(maxsize=1)
def get_client():
    return make_client()


def jev_enabled():
    """With a Jev key, the gateway model is the brain and Jev picks the element."""
    return bool(os.environ.get("JEV_API_KEY", "").strip())


def jev_model():
    return os.environ.get("JEV_MODEL") or DEFAULT_JEV_MODEL


def make_jev_client(**options):
    """A separate client, so the gateway's key and access headers never go to the Jev provider."""
    key = os.environ.get("JEV_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Missing environment variable JEV_API_KEY.")
    return openai.OpenAI(
        base_url=os.environ.get("JEV_BASE_URL") or DEFAULT_JEV_URL,
        api_key=key,
        timeout=JEV_TIMEOUT,
        max_retries=0,
        **options,
    )


@lru_cache(maxsize=1)
def get_jev_client():
    return make_jev_client()


def result_model():
    """The hosted model that writes the JSON result. Default: the brain."""
    return os.environ.get("RESULT_MODEL", "").strip()


def brain_route(name=None):
    """(provider, model) of a hosted brain, or None when the gateway's LLM_MODEL is the brain."""
    name = name or os.environ.get("BRAIN_MODEL", "").strip()
    if not name:
        return None
    provider, _, model = name.partition("/")
    return (provider, model) if provider in PROVIDERS and model else ("openrouter", name)


def brain_hosted(name=None):
    return brain_route(name) is not None


def brain_model():
    return os.environ.get("BRAIN_MODEL", "").strip() or default_model()


def make_brain_client(provider, **options):
    """A hosted provider's client. Each provider gets only its own key, never gateway credentials."""
    url, variable = PROVIDERS.get(provider, (os.environ.get("JEV_BASE_URL") or DEFAULT_JEV_URL, "JEV_API_KEY"))
    key = os.environ.get(variable, "").strip()
    if not key:
        raise RuntimeError(f"Missing environment variable {variable}.")
    return openai.OpenAI(base_url=url, api_key=key, timeout=BRAIN_TIMEOUT, max_retries=0, **options)


@lru_cache(maxsize=4)
def get_brain_client(provider):
    return make_brain_client(provider)


def default_model():
    return os.environ.get("LLM_MODEL") or DEFAULT_MODEL


def text_model():
    return os.environ.get("LLM_TEXT_MODEL") or default_model()


def _headers(session_id):
    return {"X-Session-Id": str(session_id)} if session_id else {}


def _failure(what, error, service="Gateway"):
    """A RuntimeError with the HTTP status and request id, never keys, headers or bodies."""
    if isinstance(error, openai.APIStatusError):
        request = error.response.headers.get("x-request-id") or "unknown"
        status = error.status_code
        return RuntimeError(f"{service} {what} failed: HTTP {status} (request {request}); no action executed.")
    if isinstance(error, openai.APITimeoutError):
        return RuntimeError(f"{service} {what} timed out; no action executed.")
    return RuntimeError(f"{service} {what} connection failed; no action executed.")


def _retryable(error, service="Gateway"):
    """Gateway: only HTTP 5xx, and never the permanent context-length 500. Hosted services: also 429 and dropped
    connections. A model call never touches the page, so asking again is safe."""
    if service != "Gateway" and isinstance(error, (openai.APIConnectionError, httpx2.HTTPError)):
        return True
    if getattr(error, "code", None) == "json_validate_failed":
        return True  # Groq stopped a reply that broke the JSON format
    if not isinstance(error, openai.APIStatusError):
        return False
    if error.status_code == 429 and service != "Gateway":
        return True
    if error.status_code < 500:
        return False
    return "context length" not in str(getattr(error, "message", "")).lower()


def _with_retries(what, call, service="Gateway"):
    for attempt in range(ATTEMPTS):
        try:
            return call()
        except (openai.OpenAIError, httpx2.HTTPError) as error:
            if attempt + 1 < ATTEMPTS and _retryable(error, service):
                time.sleep(0.5 * 2**attempt)
                continue
            raise _failure(what, error, service) from None


def _usage(result):
    return result.get("usage") if isinstance(result, dict) else None


def decide(body, session_id=None):
    def call():
        return get_client().post("/decide", body=body, cast_to=dict, options={"headers": _headers(session_id)})

    result = log.logged(
        "Gateway", str(body.get("model") or default_model()), "decide", lambda: _with_retries("decide", call), _usage
    )
    if not isinstance(result, dict):
        raise RuntimeError("Gateway decide returned an unexpected reply; no action executed.")
    return result


def jev(body):
    """One Jev decision. `body` holds state and questions; the model is added here."""
    def call():
        return get_jev_client().post("/systemone", body={"model": jev_model(), **body}, cast_to=dict)

    result = log.logged(
        "OpenRouter", jev_model(), "pick element", lambda: _with_retries("decision", call, "Jev"), _usage
    )
    if not isinstance(result, dict):
        raise RuntimeError("Jev returned an unexpected reply; no action executed.")
    return result


def stream_chat(messages, *, model=None, schema=None, max_tokens=256, session_id=None, purpose="text"):
    """Return (text, usage). `schema` is a JSON schema the reply must follow."""
    extra = {"reasoning_effort": "none", **_reply_format(schema)}
    return _stream(
        "Gateway", get_client, model or text_model(), messages, max_tokens, extra, _headers(session_id), purpose,
    )


def _reply_format(schema, any_json=False):
    if schema:
        shape = {"name": "reply", "schema": schema, "strict": True}
        return {"response_format": {"type": "json_schema", "json_schema": shape}}
    return {"response_format": {"type": "json_object"}} if any_json else {}


def brain_chat(messages, *, schema=None, max_tokens=800, session_id=None, name=None, purpose="chat"):
    """One JSON reply from the brain: hosted when BRAIN_MODEL is set, else the gateway's LLM_MODEL.
    name: another hosted model for this one call. purpose: what the usage log says it was for."""
    route, extra = brain_route(name), _reply_format(schema, any_json=True)
    if not route:
        extra["reasoning_effort"] = "none"
        headers = _headers(session_id)
        return _stream("Gateway", get_client, default_model(), messages, max_tokens, extra, headers, purpose)
    provider, model = route
    if provider == "openrouter":
        # Fast replies, and only providers that do not keep prompts for training.
        extra["reasoning"] = {"enabled": False}
        extra["provider"] = {"data_collection": "deny", "require_parameters": True}
    else:
        max_tokens += 2000  # These models may think before they answer.
        if provider == "groq":
            extra["reasoning_effort"] = "low" if "gpt-oss" in model else "none"

    def call():  # Not streamed: Groq enforces the JSON schema only on whole replies.
        reply = get_brain_client(provider).chat.completions.create(
            model=model, messages=messages, max_tokens=max_tokens, extra_body=extra
        )
        text = reply.choices[0].message.content if reply.choices else ""
        return text or "", reply.usage.model_dump() if reply.usage else {}

    return log.logged(
        SERVICES[provider], model, purpose, lambda: _with_retries("chat", call, "Brain"), lambda r: r[1]
    )


def _stream(service, client, model, messages, max_tokens, extra, headers, purpose):
    def call():
        stream = client().chat.completions.create(
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            stream=True,
            stream_options={"include_usage": True},
            extra_headers=headers,
            extra_body=extra,
        )
        parts, usage = [], {}
        for chunk in stream:
            if chunk.usage:
                usage = chunk.usage.model_dump()
            if chunk.choices and chunk.choices[0].delta.content:
                parts.append(chunk.choices[0].delta.content)
        return "".join(parts), usage

    return log.logged(service, model, purpose, lambda: _with_retries("chat", call, service), lambda r: r[1])


def check():
    """One small call to each model in use. Prints model, time and result. Without a gateway address the gateway
    is skipped, which is fine when the brain is hosted and Jev is on."""
    if os.environ.get("LLM_BASE_URL", "").strip() or not (brain_hosted() and jev_enabled()):
        started = time.perf_counter()
        text, usage = stream_chat([{"role": "user", "content": "Reply with the single word OK."}], max_tokens=16)
        taken = time.perf_counter() - started
        print(f"chat   model={text_model()} {taken:.1f}s reply={text.strip()[:40]!r} usage={usage}")
    if brain_hosted():
        started = time.perf_counter()
        text, _usage = brain_chat([{"role": "user", "content": 'Reply with this JSON: {"ok": true}'}], max_tokens=50)
        print(f"brain  model={brain_model()} {time.perf_counter() - started:.1f}s reply={text.strip()[:40]!r}")
    if result_model():
        started = time.perf_counter()
        ask = [{"role": "user", "content": 'Reply with this JSON: {"ok": true}'}]
        text, _usage = brain_chat(ask, max_tokens=50, name=result_model())
        print(f"result model={result_model()} {time.perf_counter() - started:.1f}s reply={text.strip()[:40]!r}")
    if jev_enabled():
        question = {"type": "choice", "criteria": {"1": "Go", "2": "Cancel"}, "instructions": "Click the Go button"}
        started = time.perf_counter()
        result = jev({"state": {}, "questions": {"target": question}})
        choice = (result.get("answers") or {}).get("target", {}).get("choice")
        print(f"jev    model={result.get('model')} {time.perf_counter() - started:.1f}s choice={choice} (expected 1)")
        return
    body = {
        "model": default_model(),
        "instruction": "Click the Go button",
        "page": {"url": "", "title": "Check", "text": "Go", "elements": [{
            "role": "button", "label": "Go", "index": 1, "tag": "button", "name": "Go", "text": "Go",
            "operations": ["CLICK"],
        }]},
        "history": [],
    }
    started = time.perf_counter()
    result = decide(body)
    print(f"decide model={result.get('model')} {time.perf_counter() - started:.1f}s action={result.get('action')}")

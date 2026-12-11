"""Model calls through the OpenAI-compatible API (Bailian, DeepSeek, OpenAI, local Ollama...).

- Address, key and model come from config.toml (config.model_config); the key is never logged or returned.
- Network errors, rate limits and server errors are retried with exponential backoff.
- Replies must be JSON matching a Pydantic model; if not, the model gets the error and tries again.
- Every call adds its tokens (and cost, when prices are configured) to a Usage counter.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

import openai
from openai import OpenAI
from pydantic import BaseModel, ValidationError

from .config import model_config
from .i18n import AppError

NET_RETRIES = 4      # attempts for network errors / rate limits / 5xx
FORMAT_RETRIES = 2   # extra attempts when the reply isn't valid JSON for the schema


class LLMError(AppError):
    """A model call failed. fatal=True means further calls will fail too (bad key, no connection): stop the job."""

    def __init__(self, key: str, fatal: bool = False, **kw):
        super().__init__(key, status=502, **kw)
        self.fatal = fatal


class Usage:
    """Running token count and cost of a job. Thread-safe: several requests finish at the same time."""

    def __init__(self, cfg: dict):
        self.lock = threading.Lock()
        self.calls = self.prompt = self.completion = 0
        self.price_in, self.price_out = cfg.get("price_in"), cfg.get("price_out")

    def add(self, prompt: int, completion: int) -> None:
        with self.lock:
            self.calls += 1
            self.prompt += prompt
            self.completion += completion

    def cost(self) -> float | None:
        """Yuan, or None when config.toml has no prices for this model."""
        if self.price_in is None or self.price_out is None:
            return None
        return (self.prompt * float(self.price_in) + self.completion * float(self.price_out)) / 1e6

    def as_dict(self) -> dict:
        c = self.cost()
        return {"calls": self.calls, "prompt": self.prompt, "completion": self.completion,
                "cost": round(c, 4) if c is not None else None}


def client(cfg: dict) -> OpenAI:
    # The SDK's own retries are off: ours (below) also cover bad JSON and tell the job what is happening
    return OpenAI(api_key=cfg["api_key"], base_url=cfg["base_url"], timeout=cfg["timeout"], max_retries=0)


def image_part(f: Path) -> dict:
    """A local JPG as an OpenAI-style image message part (base64 data URL)."""
    b64 = base64.b64encode(f.read_bytes()).decode()
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}


def extract_json(text: str) -> dict:
    """The JSON object in a reply. Models sometimes wrap it in ```json fences or add a sentence around it."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    if not text.startswith("{"):
        a, b = text.find("{"), text.rfind("}")
        if a >= 0 and b > a:
            text = text[a:b + 1]
    return json.loads(text)


def _create(cl: OpenAI, cfg: dict, messages: list, stop: threading.Event | None, temperature: float = 0.2):
    """One request with retries for transient errors. Raises LLMError."""
    delay = 2.0
    for attempt in range(NET_RETRIES):
        if stop is not None and stop.is_set():
            raise LLMError("llm.stopped")
        try:
            return cl.chat.completions.create(model=cfg["model"], messages=messages, temperature=temperature,
                                              extra_body=cfg["extra"] or None)
        except openai.AuthenticationError:
            raise LLMError("llm.badKey", fatal=True, provider=cfg["provider"]) from None
        except openai.PermissionDeniedError as e:
            raise LLMError("llm.denied", fatal=True, provider=cfg["provider"], detail=_msg(e)) from None
        except openai.NotFoundError as e:
            raise LLMError("llm.noModel", fatal=True, model=cfg["model"], detail=_msg(e)) from None
        except openai.BadRequestError as e:
            raise LLMError("llm.badRequest", detail=_msg(e)) from None
        except (openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError) as e:
            if attempt == NET_RETRIES - 1:
                if isinstance(e, openai.APIConnectionError):
                    raise LLMError("llm.offline", fatal=True, provider=cfg["provider"]) from None
                if isinstance(e, openai.RateLimitError):
                    raise LLMError("llm.rateLimit", fatal=True, provider=cfg["provider"], detail=_msg(e)) from None
                raise LLMError("llm.server", detail=_msg(e)) from None
            time.sleep(delay)
            delay *= 2
        except openai.APIStatusError as e:
            raise LLMError("llm.server", detail=_msg(e)) from None


def _msg(e: openai.APIStatusError) -> str:
    """The provider's error text, short. (Error bodies don't contain the key.)"""
    try:
        body = e.response.json()
        err = body.get("error", body)
        text = err.get("message") if isinstance(err, dict) else str(err)
    except Exception:  # noqa: BLE001
        text = str(e)
    return f"{e.status_code} {text}"[:300]


def chat_json(cfg: dict, messages: list, schema: type[BaseModel], usage: Usage,
              stop: threading.Event | None = None, cl: OpenAI | None = None,
              check: Callable[[BaseModel], str | None] | None = None, lenient: bool = False,
              temperature: float = 0.2) -> BaseModel:
    """Ask for JSON matching schema. If the reply doesn't parse or validate, show the model its mistake and ask again.
    check: optional extra rule beyond the schema; returns what is wrong with the reply, or None if it is fine.
    lenient: when the retries run out and only check still complains, return the last valid reply anyway
    (the caller shows the remaining problems to the user instead of throwing the paid answer away).
    temperature: low for checking and planning; higher where varied wording is the point (titles)."""
    cl = cl or client(cfg)
    msgs = list(messages)
    last = ""
    valid = None
    for _ in range(FORMAT_RETRIES + 1):
        resp = _create(cl, cfg, msgs, stop, temperature)
        u = resp.usage
        usage.add(getattr(u, "prompt_tokens", 0) or 0, getattr(u, "completion_tokens", 0) or 0)
        text = resp.choices[0].message.content or ""
        try:
            result = schema.model_validate(extract_json(text))
        except (json.JSONDecodeError, ValidationError) as e:
            last = str(e)[:600]
            problem = "The reply is not valid for the required format:\n" + last
        else:
            valid = result
            last = check(result) if check else None
            if not last:
                return result
            problem = last
        msgs = msgs + [{"role": "assistant", "content": text},
                       {"role": "user", "content": problem + "\nReply again with only the corrected JSON object."}]
    if lenient and valid is not None:
        return valid
    raise LLMError("llm.badJson", detail=last[:200])


def vision_config() -> dict:
    return model_config("vision")


def text_config() -> dict:
    return model_config("text")

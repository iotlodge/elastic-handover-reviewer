"""Configurable model providers behind one structured-output call (PROJECT.md §4).

Inexpensive model tiers only (owner decision, docs/DECISIONS.md D16): reliability comes from the
graph structure and deterministic checks, not from model size. Claude is called through the
official `anthropic` SDK and OpenAI through the official `openai` SDK; no shims.

Every call returns the validated Pydantic output plus usage, latency and the model that actually
served the request, so runs can record provider settings and alias limitations.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ValidationError

from elastic_handover.config import ConfigError, Settings, get_settings


@dataclass(frozen=True)
class ModelSpec:
    key: str
    # "elastic-*": Elastic Inference Service models, called only by the Elastic-native variant's workflow (via
    # Agent Builder `inference-id`), never by `structured_call`. Provider = the upstream model vendor.
    provider: Literal["anthropic", "openai", "elastic-zai", "elastic-qwen", "elastic-anthropic", "elastic-moonshot"]
    model_id: str
    pinned: bool  # True when model_id is an immutable snapshot rather than a moving alias
    effort: str
    max_output_tokens: int
    # USD per 1M tokens (input, output); None when not verified from the provider's price list
    price_per_mtok: tuple[float, float] | None
    note: str = ""


MODELS: dict[str, ModelSpec] = {
    # Evaluation-only judge (never used in the workflow; not on the critic allow-list). Used when the
    # run under test already uses gpt-5.4-mini as its critic, so the judge stays independent.
    "gpt-5.4": ModelSpec(
        key="gpt-5.4",
        provider="openai",
        model_id="gpt-5.4-2026-03-05",
        pinned=True,
        effort="medium",
        max_output_tokens=16000,
        price_per_mtok=(2.50, 15.00),
        note="Dated OpenAI snapshot, evaluation judge only. Price from third-party aggregators citing OpenAI, "
        "consulted 2026-11-01.",
    ),
    "claude-haiku-5-5": ModelSpec(
        key="claude-haiku-5-5",
        provider="anthropic",
        model_id="claude-haiku-5-5",
        pinned=False,
        effort="medium",
        max_output_tokens=16000,
        price_per_mtok=(0.10, 0.50),
        note="Anthropic model ID without date suffix (provider's canonical ID); served model recorded per call. "
        "Price applies to prompts up to 100K tokens.",
    ),
    "gpt-5.4-mini": ModelSpec(
        key="gpt-5.4-mini",
        provider="openai",
        model_id="gpt-5.4-mini-2026-03-17",
        pinned=True,
        effort="medium",
        max_output_tokens=16000,
        price_per_mtok=(0.75, 4.50),
        note="Dated OpenAI snapshot. Price consulted 2026-11-01: input from developers.openai.com model "
        "comparison table; output from third-party aggregators (unconfirmed on the official page).",
    ),
    "gpt-5.4-nano": ModelSpec(
        key="gpt-5.4-nano",
        provider="openai",
        model_id="gpt-5.4-nano-2026-03-17",
        pinned=True,
        effort="medium",
        max_output_tokens=16000,
        price_per_mtok=(0.20, 1.25),
        note="Dated OpenAI snapshot. Price from developers.openai.com/api/docs/models/gpt-5.4-nano, "
        "consulted 2026-11-01.",
    ),
    # Elastic-native variant (Phase 6): Elastic-hosted models, owner decision D33. Cheapest chat models
    # provisioned on the trial deployment; prices from cloud.elastic.co/cloud-pricing-table (EIS), 2026-11-01.
    "glm-5.3@elastic": ModelSpec(
        key="glm-5.3@elastic",
        provider="elastic-zai",
        model_id=".zai-glm-5.3-chat_completion",
        pinned=False,
        effort="default",
        max_output_tokens=0,  # set by Agent Builder
        price_per_mtok=(2.10, 6.16),
        note="z.ai GLM 5.3 on the Elastic Inference Service; model_id is the EIS inference endpoint ID.",
    ),
    "claude-sonnet-5@elastic": ModelSpec(
        key="claude-sonnet-5@elastic",
        provider="elastic-anthropic",
        model_id=".anthropic-claude-5-sonnet-chat_completion",
        pinned=False,
        effort="default",
        max_output_tokens=0,
        price_per_mtok=(3.00, 14.00),
        note="Anthropic Claude Sonnet 5 on the Elastic Inference Service (Elastic-hosted; no personal key).",
    ),
    "qwen-3.8@elastic": ModelSpec(
        key="qwen-3.8@elastic",
        provider="elastic-qwen",
        model_id=".qwen-3.8-2.4t-a95b-chat_completion",
        pinned=False,
        effort="default",
        max_output_tokens=0,
        price_per_mtok=(3.00, 8.40),
        note="Qwen 3.8 2.4T A95B on the Elastic Inference Service; model_id is the EIS inference endpoint ID.",
    ),
    # Backup assessors for mode 3 (D43): each EIS model has its own trial quota, so the cloud workflow falls
    # back to these when the default assessor is refused. Prices not verified (the pricing table did not load).
    "claude-sonnet-4.5@elastic": ModelSpec(
        key="claude-sonnet-4.5@elastic",
        provider="elastic-anthropic",
        model_id=".anthropic-claude-4.5-sonnet-chat_completion",
        pinned=False,
        effort="default",
        max_output_tokens=0,
        price_per_mtok=None,
        note="Anthropic Claude Sonnet 4.5 on the Elastic Inference Service (Elastic-hosted; no personal key).",
    ),
    "glm-5.2@elastic": ModelSpec(
        key="glm-5.2@elastic",
        provider="elastic-zai",
        model_id=".zai-glm-5-2-chat_completion",
        pinned=False,
        effort="default",
        max_output_tokens=0,
        price_per_mtok=None,
        note="z.ai GLM 5.2 on the Elastic Inference Service; model_id is the EIS inference endpoint ID.",
    ),
    "kimi-k3@elastic": ModelSpec(
        key="kimi-k3@elastic",
        provider="elastic-moonshot",
        model_id=".moonshot-kimi-k3-chat_completion",
        pinned=False,
        effort="default",
        max_output_tokens=0,
        price_per_mtok=None,
        note="Moonshot Kimi K3 on the Elastic Inference Service; model_id is the EIS inference endpoint ID.",
    ),
}


class ModelCallError(RuntimeError):
    """Provider failure (outage, refusal, truncation). Distinct from insufficient evidence (§12)."""

    def __init__(self, kind: str, message: str):
        super().__init__(f"{kind}: {message}")
        self.kind = kind


@dataclass(frozen=True)
class CallResult[T: BaseModel]:
    output: T
    spec: ModelSpec
    served_model: str
    request_id: str | None
    input_tokens: int
    output_tokens: int
    latency_ms: int

    @property
    def cost_usd(self) -> float | None:
        if self.spec.price_per_mtok is None:
            return None
        pin, pout = self.spec.price_per_mtok
        return round(self.input_tokens / 1e6 * pin + self.output_tokens / 1e6 * pout, 6)

    def usage(self) -> dict:
        return {
            "model_key": self.spec.key,
            "provider": self.spec.provider,
            "model_id": self.spec.model_id,
            "served_model": self.served_model,
            "pinned": self.spec.pinned,
            "effort": self.spec.effort,
            "request_id": self.request_id,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "latency_ms": self.latency_ms,
            "cost_usd": self.cost_usd,
        }


def get_spec(key: str) -> ModelSpec:
    try:
        return MODELS[key]
    except KeyError as exc:
        raise ConfigError(f"unknown model {key!r}; choose one of {sorted(MODELS)}") from exc


def structured_call[T: BaseModel](
    spec: ModelSpec, system: str, user: str, output_model: type[T], settings: Settings | None = None
) -> CallResult[T]:
    settings = settings or get_settings()
    if spec.provider == "anthropic":
        return _anthropic(spec, system, user, output_model, settings)
    if spec.provider.startswith("elastic-"):
        raise ConfigError(f"{spec.key} runs inside the Elastic-native workflow, not through structured_call")
    return _openai(spec, system, user, output_model, settings)


def _anthropic[T: BaseModel](spec, system, user, output_model: type[T], settings) -> CallResult[T]:
    import anthropic

    if settings.anthropic_api_key is None:
        raise ConfigError("ANTHROPIC_API_KEY not configured")
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key.get_secret_value(), max_retries=2, timeout=300)
    t0 = time.monotonic()
    try:
        resp = client.messages.parse(
            model=spec.model_id,
            max_tokens=spec.max_output_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": spec.effort},
            output_format=output_model,
        )
    except (ValidationError, json.JSONDecodeError) as exc:
        raise ModelCallError("unparseable", f"structured output did not validate: {type(exc).__name__}") from exc
    except anthropic.RateLimitError as exc:
        raise ModelCallError("rate_limited", str(exc)) from exc
    except anthropic.APIConnectionError as exc:
        raise ModelCallError("provider_unreachable", str(exc)) from exc
    except anthropic.APIStatusError as exc:
        kind = "provider_error" if exc.status_code >= 500 else "bad_request"
        raise ModelCallError(kind, f"HTTP {exc.status_code}") from exc
    latency = int((time.monotonic() - t0) * 1000)
    if resp.stop_reason == "refusal":
        raise ModelCallError("refusal", str(getattr(resp, "stop_details", None)))
    if resp.stop_reason == "max_tokens":
        raise ModelCallError("truncated", f"hit max_tokens={spec.max_output_tokens}")
    if resp.parsed_output is None:
        raise ModelCallError("unparseable", "no parsed output")
    return CallResult(
        output=resp.parsed_output,
        spec=spec,
        served_model=resp.model,
        request_id=resp._request_id,
        input_tokens=resp.usage.input_tokens,
        output_tokens=resp.usage.output_tokens,
        latency_ms=latency,
    )


def _openai[T: BaseModel](spec, system, user, output_model: type[T], settings) -> CallResult[T]:
    import openai

    if settings.openai_api_key is None:
        raise ConfigError("OPENAI_API_KEY not configured")
    client = openai.OpenAI(api_key=settings.openai_api_key.get_secret_value(), max_retries=2, timeout=300)
    t0 = time.monotonic()
    try:
        resp = client.responses.parse(
            model=spec.model_id,
            instructions=system,
            input=[{"role": "user", "content": user}],
            text_format=output_model,
            reasoning={"effort": spec.effort},
            max_output_tokens=spec.max_output_tokens,
            store=False,
        )
    except (ValidationError, json.JSONDecodeError) as exc:
        raise ModelCallError("unparseable", f"structured output did not validate: {type(exc).__name__}") from exc
    except openai.RateLimitError as exc:
        raise ModelCallError("rate_limited", str(exc)) from exc
    except openai.APIConnectionError as exc:
        raise ModelCallError("provider_unreachable", str(exc)) from exc
    except openai.APIStatusError as exc:
        kind = "provider_error" if exc.status_code >= 500 else "bad_request"
        raise ModelCallError(kind, f"HTTP {exc.status_code}") from exc
    latency = int((time.monotonic() - t0) * 1000)
    if resp.status == "incomplete":
        raise ModelCallError("truncated", str(resp.incomplete_details))
    if resp.output_parsed is None:
        raise ModelCallError("unparseable", "no parsed output (possible refusal)")
    return CallResult(
        output=resp.output_parsed,
        spec=spec,
        served_model=resp.model,
        request_id=getattr(resp, "_request_id", None),
        input_tokens=resp.usage.input_tokens,
        output_tokens=resp.usage.output_tokens,
        latency_ms=latency,
    )

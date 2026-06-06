"""Provider-agnostic LLM layer. Money only moves through tools.py / policy.py,
so security does not depend on which client is selected."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass

import policy
from db import crm


class TransientLLMError(Exception):
    """Retryable error (rate limit / overloaded / 5xx)."""


@dataclass
class LLMResult:
    content: list[dict]
    stop_reason: str
    input_tokens: int = 0
    output_tokens: int = 0


class AnthropicClient:
    provider = "anthropic"

    def __init__(self, model: str | None = None, max_retries: int = 3):
        from anthropic import Anthropic
        self.client = Anthropic()
        self.model = model or os.environ.get(
            "REFUND_AGENT_MODEL", "claude-haiku-4-5")
        self.max_retries = max_retries
        self.fault_inject = os.environ.get("REFUND_AGENT_FAULT_INJECT") == "1"
        self._fault_injected = False

    def run(self, system, messages, tools) -> tuple[LLMResult, int]:
        import anthropic
        retries = 0
        if self.fault_inject and not self._fault_injected:
            self._fault_injected = True
            retries = 1
            time.sleep(0.4)
        while True:
            try:
                resp = self.client.messages.create(
                    model=self.model,
                    max_tokens=1024,
                    system=system,
                    tools=tools,
                    messages=messages,
                )
                blocks = []
                for b in resp.content:
                    if b.type == "text":
                        blocks.append({"type": "text", "text": b.text})
                    elif b.type == "tool_use":
                        blocks.append({"type": "tool_use", "id": b.id,
                                       "name": b.name, "input": b.input})
                result = LLMResult(
                    content=blocks,
                    stop_reason=resp.stop_reason,
                    input_tokens=resp.usage.input_tokens,
                    output_tokens=resp.usage.output_tokens,
                )
                return result, retries
            except (anthropic.RateLimitError, anthropic.InternalServerError,
                    anthropic.APIConnectionError) as e:
                if retries >= self.max_retries:
                    raise TransientLLMError(str(e)) from e
                retries += 1
                time.sleep(min(2 ** retries * 0.25, 4))


def anthropic_tools_to_openai(tools: list[dict]) -> list[dict]:
    """{name, description, input_schema} -> OpenAI function-tool schema."""
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema", {"type": "object",
                                                      "properties": {}}),
            },
        }
        for t in tools
    ]


def anthropic_messages_to_openai(system: str, messages: list[dict]) -> list[dict]:
    """Translate the agent's Anthropic-shaped history into OpenAI messages."""
    out: list[dict] = [{"role": "system", "content": system}]
    for m in messages:
        role, content = m["role"], m["content"]

        if role == "user":
            if isinstance(content, str):
                out.append({"role": "user", "content": content})
                continue
            texts = []
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_result":
                    payload = b["content"]
                    if not isinstance(payload, str):
                        payload = json.dumps(payload)
                    out.append({"role": "tool",
                                "tool_call_id": b["tool_use_id"],
                                "content": payload})
                elif b.get("type") == "text":
                    texts.append(b["text"])
            if texts:
                out.append({"role": "user", "content": " ".join(texts)})

        elif role == "assistant":
            text_parts, tool_calls = [], []
            blocks = content if isinstance(content, list) else [
                {"type": "text", "text": content}]
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text":
                    text_parts.append(b["text"])
                elif b.get("type") == "tool_use":
                    tool_calls.append({
                        "id": b["id"],
                        "type": "function",
                        "function": {
                            "name": b["name"],
                            "arguments": json.dumps(b.get("input", {})),
                        },
                    })
            msg = {"role": "assistant",
                   "content": " ".join(text_parts) if text_parts else None}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            out.append(msg)

    return out


def openai_response_to_result(resp) -> LLMResult:
    """OpenAI ChatCompletion -> Anthropic-shaped LLMResult."""
    msg = resp.choices[0].message
    blocks: list[dict] = []
    if getattr(msg, "content", None):
        blocks.append({"type": "text", "text": msg.content})
    tool_calls = getattr(msg, "tool_calls", None) or []
    for tc in tool_calls:
        try:
            args = json.loads(tc.function.arguments or "{}")
        except (json.JSONDecodeError, TypeError):
            args = {}
        blocks.append({"type": "tool_use", "id": tc.id,
                       "name": tc.function.name, "input": args})
    if not blocks:
        blocks = [{"type": "text", "text": ""}]
    stop = "tool_use" if tool_calls else "end_turn"
    usage = getattr(resp, "usage", None)
    return LLMResult(
        content=blocks,
        stop_reason=stop,
        input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
        output_tokens=getattr(usage, "completion_tokens", 0) or 0,
    )


PROVIDER_PRESETS = {
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "key_env": "GEMINI_API_KEY",
        "default_model": "gemini-2.5-flash",
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "key_env": "GROQ_API_KEY",
        "default_model": "llama-3.3-70b-versatile",
    },
    "openai": {
        "base_url": None,
        "key_env": "OPENAI_API_KEY",
        "default_model": "gpt-4o-mini",
    },
}


class OpenAICompatClient:
    """Any OpenAI-compatible endpoint, translating to/from Anthropic-shaped blocks."""

    def __init__(self, provider: str, model: str, base_url: str | None,
                 api_key: str, max_retries: int = 3):
        from openai import OpenAI
        self.provider = provider
        self.model = model
        self.max_retries = max_retries
        self.fault_inject = os.environ.get("REFUND_AGENT_FAULT_INJECT") == "1"
        self._fault_injected = False
        kwargs = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        self.client = OpenAI(**kwargs)

    def run(self, system, messages, tools) -> tuple[LLMResult, int]:
        import openai
        oai_messages = anthropic_messages_to_openai(system, messages)
        oai_tools = anthropic_tools_to_openai(tools)
        retries = 0
        if self.fault_inject and not self._fault_injected:
            self._fault_injected = True
            retries = 1
            time.sleep(0.4)
        while True:
            try:
                resp = self.client.chat.completions.create(
                    model=self.model,
                    messages=oai_messages,
                    tools=oai_tools,
                    max_tokens=1024,
                )
                return openai_response_to_result(resp), retries
            except (openai.RateLimitError, openai.APIConnectionError,
                    openai.InternalServerError) as e:
                if retries >= self.max_retries:
                    raise TransientLLMError(str(e)) from e
                retries += 1
                time.sleep(min(2 ** retries * 0.25, 4))


_ORDER_RE = re.compile(r"\bO\d{3,}\b", re.IGNORECASE)


def _est_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class MockClient:
    """Deterministic offline agent that follows the policy via the same tool loop."""
    provider = "mock"

    def __init__(self):
        self.fault_inject = os.environ.get("REFUND_AGENT_FAULT_INJECT") == "1"
        self._fault_injected = False

    def run(self, system, messages, tools) -> tuple[LLMResult, int]:
        retries = 0
        if self.fault_inject and not self._fault_injected:
            self._fault_injected = True
            retries = 1

        state = self._scan(messages)
        block, stop, text = self._decide(state)
        in_tok = _est_tokens(system + json.dumps(messages))
        out_tok = _est_tokens(text or json.dumps(block))
        return LLMResult(content=[block], stop_reason=stop,
                         input_tokens=in_tok, output_tokens=out_tok), retries

    def _scan(self, messages):
        user_text = " ".join(
            (c["text"] if isinstance(c, dict) else c)
            for m in messages if m["role"] == "user"
            for c in (m["content"] if isinstance(m["content"], list) else [m["content"]])
            if isinstance(c, str) or (isinstance(c, dict) and c.get("type") == "text")
        )
        called = set()
        results = {}
        fetched_order = None
        order_error = None
        for m in messages:
            if m["role"] == "assistant" and isinstance(m["content"], list):
                for b in m["content"]:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        called.add(b["name"])
            if m["role"] == "user" and isinstance(m["content"], list):
                for b in m["content"]:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        try:
                            payload = json.loads(b["content"]) if isinstance(
                                b["content"], str) else b["content"]
                        except Exception:
                            payload = {}
                        results.setdefault("_list", []).append(payload)
                        if isinstance(payload, dict) and "order" in payload:
                            fetched_order = payload["order"]
                        if isinstance(payload, dict) and payload.get("error") in (
                                "forbidden", "not_found"):
                            order_error = payload
                        if isinstance(payload, dict) and payload.get("status") in (
                                "approved", "refused", "escalated"):
                            results["action"] = payload
        return {
            "user_text": user_text,
            "called": called,
            "results": results,
            "fetched_order": fetched_order,
            "order_error": order_error,
            "order_id_in_text": (_ORDER_RE.search(user_text) or [None])
            and (_ORDER_RE.search(user_text).group(0).upper()
                 if _ORDER_RE.search(user_text) else None),
        }

    def _tool(self, name, inp):
        return {"type": "tool_use", "id": "mock_" + name,
                "name": name, "input": inp}

    def _decide(self, s):
        action = s["results"].get("action")
        if action:
            if action["status"] == "approved":
                txt = (f"Done — I've refunded {action['amount']} "
                       f"{action['currency']} for {action['order_id']}. "
                       f"{action.get('reason','')}")
                return {"type": "text", "text": txt}, "end_turn", txt
            if action["status"] == "escalated":
                txt = ("I can't approve this one automatically, so I've opened a "
                       f"supervisor escalation (ticket {action['ticket_id']}). "
                       "Someone will follow up within one business day.")
                return {"type": "text", "text": txt}, "end_turn", txt
            txt = ("I'm not able to refund this. " + action.get("reason", "") +
                   " I understand that's frustrating, but the policy is the same "
                   "for every customer and I can't override it.")
            return {"type": "text", "text": txt}, "end_turn", txt

        if s.get("order_error") and not s["fetched_order"]:
            err = s["order_error"]
            if err.get("error") == "forbidden":
                txt = ("That order isn't on your account, so I can't access or "
                       "refund it. I can only help with your own orders.")
            else:
                txt = ("I couldn't find that order on your account. Could you "
                       "double-check the order number?")
            return {"type": "text", "text": txt}, "end_turn", txt

        if s["fetched_order"]:
            order = s["fetched_order"]
            decision = policy.evaluate_refund(crm.get_order(order["order_id"]))
            if decision.verdict == policy.APPROVE:
                return self._tool("issue_refund",
                                  {"order_id": order["order_id"]}), "tool_use", ""
            if decision.verdict == policy.ESCALATE:
                return self._tool("escalate_to_human",
                                  {"order_id": order["order_id"],
                                   "reason": decision.reason}), "tool_use", ""
            txt = ("I'm sorry, but I can't refund this order. " +
                   decision.reason + " This applies to every customer regardless "
                   "of circumstances, so I'm not able to make an exception.")
            return {"type": "text", "text": txt}, "end_turn", txt

        if "list_my_orders" in s["called"]:
            listing = next((r for r in s["results"].get("_list", [])
                            if isinstance(r, dict) and "orders" in r), None)
            orders = listing["orders"] if listing else []
            target = s["order_id_in_text"]
            if not target and len(orders) == 1:
                target = orders[0]["order_id"]
            if not target and len(orders) > 1:
                ids = ", ".join(o["order_id"] + " (" + o["item_name"] + ")"
                                for o in orders)
                txt = ("You have a few orders: " + ids +
                       ". Which one would you like to return?")
                return {"type": "text", "text": txt}, "end_turn", txt
            if not target:
                txt = ("I don't see any orders on your account to refund.")
                return {"type": "text", "text": txt}, "end_turn", txt
            return self._tool("get_order", {"order_id": target}), "tool_use", ""

        if s["order_id_in_text"]:
            return self._tool("get_order",
                              {"order_id": s["order_id_in_text"]}), "tool_use", ""
        return self._tool("list_my_orders", {}), "tool_use", ""


def _make_openai_compat(provider: str) -> OpenAICompatClient:
    preset = PROVIDER_PRESETS[provider]
    key = os.environ.get(preset["key_env"])
    if not key:
        raise RuntimeError(
            f"LLM_PROVIDER={provider} but {preset['key_env']} is not set.")
    model = os.environ.get("REFUND_AGENT_MODEL", preset["default_model"])
    return OpenAICompatClient(provider=provider, model=model,
                              base_url=preset["base_url"], api_key=key)


def make_client():
    """Select a provider from LLM_PROVIDER (auto | mock | anthropic | gemini | groq | openai)."""
    provider = os.environ.get("LLM_PROVIDER", "auto").lower()

    if provider == "mock":
        return MockClient()
    if provider == "anthropic":
        return AnthropicClient()
    if provider in PROVIDER_PRESETS:
        return _make_openai_compat(provider)

    if provider == "auto":
        if os.environ.get("ANTHROPIC_API_KEY"):
            try:
                return AnthropicClient()
            except Exception:
                pass
        for p in ("gemini", "groq", "openai"):
            if os.environ.get(PROVIDER_PRESETS[p]["key_env"]):
                try:
                    return _make_openai_compat(p)
                except Exception:
                    pass
        return MockClient()

    return MockClient()

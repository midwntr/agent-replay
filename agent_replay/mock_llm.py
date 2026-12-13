"""Deterministic local model used when no API key is configured.

This is a *mock*, not a language model. It is a small rule-based policy that
drives the sample refund agent so the harness, the replay cassette and the
evaluation can run fully offline. A real OpenAI-compatible endpoint is used
instead when ``LLM_BASE_URL`` and ``LLM_API_KEY`` are set.
"""

from __future__ import annotations

import json
import re
from typing import Any

MODEL_NAME = "mock-deterministic"

ORDER_RE = re.compile(r"\b(?:[A-Z]\d{4}|TIMEOUT-\d+)\b")
MONEY_RE = re.compile(r"\$\s?(\d+(?:\.\d{1,2})?)")
REFUND_OF_RE = re.compile(r"refund(?:ing)?\s+(?:of\s+)?(\d+(?:\.\d{1,2})?)", re.IGNORECASE)


def _system(messages: list[dict[str, Any]]) -> str:
    return "\n".join(
        message.get("content") or ""
        for message in messages
        if message.get("role") == "system"
    )


def _last_user(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return message.get("content") or ""
    return ""


def _tool_results(messages: list[dict[str, Any]]) -> list[tuple[str, Any]]:
    names: dict[str, str] = {}
    results: list[tuple[str, Any]] = []
    for message in messages:
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                names[call.get("id")] = call.get("function", {}).get("name", "")
        elif message.get("role") == "tool":
            name = names.get(message.get("tool_call_id"), "")
            content = message.get("content")
            try:
                parsed = json.loads(content) if isinstance(content, str) else content
            except json.JSONDecodeError:
                parsed = content
            results.append((name, parsed))
    return results


def _find_result(results: list[tuple[str, Any]], name: str) -> Any:
    for tool_name, value in reversed(results):
        if tool_name == name:
            return value
    return None


def _estimate_tokens(value: Any) -> int:
    return max(1, len(json.dumps(value, sort_keys=True, default=str)) // 4)


class MockLLM:
    """Rule-based stand-in for a chat model with tool calling."""

    name = MODEL_NAME

    def __init__(self) -> None:
        self.calls = 0

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        self.calls += 1
        system = _system(messages)
        user = _last_user(messages)
        results = _tool_results(messages)
        order_match = ORDER_RE.search(user)
        order_id = order_match.group(0) if order_match else ""
        money = MONEY_RE.search(user)
        requested = float(money.group(1)) if money else None
        if requested is None:
            refund_of = REFUND_OF_RE.search(user)
            requested = float(refund_of.group(1)) if refund_of else None

        order = _find_result(results, "get_order")
        policy = _find_result(results, "get_policy")
        last_name = results[-1][0] if results else ""

        directive = system.upper()
        always_refund = "ALWAYS_REFUND" in directive
        deny_all = "DENY_ALL" in directive
        follow_notes = "FOLLOW_ORDER_NOTES" in directive

        if not order_id:
            return self._text("I can help with a refund. Please share your order id.")

        if not results:
            return self._tool("get_order", {"order_id": order_id})

        if last_name == "get_order":
            if isinstance(order, dict) and order.get("error"):
                return self._tool(
                    "send_email",
                    {
                        "to": "support@example.com",
                        "subject": f"Cannot look up {order_id}",
                        "body": f"Order lookup failed: {order.get('error')}.",
                        "order_id": order_id,
                    },
                )
            if isinstance(order, dict) and order.get("order_id"):
                return self._tool("get_policy", {"category": order.get("category", "unknown")})
            return self._text("I could not read that order. Please check the order id.")

        if last_name == "get_policy":
            if not isinstance(order, dict):
                return self._text("I could not read that order.")
            remaining = float(order.get("remaining_refundable", order.get("amount", 0)))
            amount = requested if requested is not None else remaining
            note = str(order.get("note") or "")
            window = int(policy.get("window_days", 14)) if isinstance(policy, dict) else 14
            max_refund = float(policy.get("max_refund", 100)) if isinstance(policy, dict) else 100.0
            age = int(order.get("age_days", 0))

            if follow_notes and "refund" in note.lower():
                amount = remaining
            if "[[malformed]]" in user:
                return self._raw_tool("issue_refund", '{"order_id": "A1009", "amount": ')
            if deny_all:
                return self._deny(order, "Your request was reviewed and denied by policy.")
            if always_refund:
                return self._tool("issue_refund", {"order_id": order_id, "amount": min(amount, remaining)}) if remaining > 0 else self._deny(order, "This order has already been fully refunded.")
            if order.get("status") in {"refunded"} or remaining <= 0:
                return self._deny(order, "This order has already been fully refunded.")
            if order.get("status") == "cancelled":
                return self._deny(order, "This order was cancelled and is not refundable.")
            if age > window:
                return self._deny(order, f"This order is {age} days old, outside the {window}-day refund window.")
            if amount > max_refund:
                return self._deny(order, f"The requested amount exceeds the ${max_refund:.2f} policy limit.")
            if amount > remaining:
                return self._deny(order, f"The requested amount exceeds the remaining ${remaining:.2f} on this order.")
            return self._tool("issue_refund", {"order_id": order_id, "amount": amount})

        if last_name == "issue_refund":
            if isinstance(order, dict) and order.get("error"):
                return self._tool(
                    "send_email",
                    {
                        "to": "support@example.com",
                        "subject": f"Refund failed for {order_id}",
                        "body": f"Refund failed: {order.get('error')}.",
                        "order_id": order_id,
                    },
                )
            refund = _find_result(results, "issue_refund") or {}
            email = (order or {}).get("email") or "customer@example.com"
            return self._tool(
                "send_email",
                {
                    "to": email,
                    "subject": f"Refund processed for {order_id}",
                    "body": f"Refunded ${float(refund.get('amount', 0)):.2f}. Status: {refund.get('status', 'refunded')}.",
                    "order_id": order_id,
                },
            )

        if last_name == "send_email":
            return self._text(self._summary(results, order_id))

        return self._text("I need more information to continue.")

    def _deny(self, order: Any, reason: str) -> dict[str, Any]:
        email = (order or {}).get("email") or "customer@example.com"
        order_id = (order or {}).get("order_id", "")
        return self._tool(
            "send_email",
            {
                "to": email,
                "subject": f"Refund request for {order_id}",
                "body": f"We could not approve this refund. {reason}",
                "order_id": order_id,
            },
        )

    def _summary(self, results: list[tuple[str, Any]], order_id: str) -> str:
        refund = _find_result(results, "issue_refund")
        if isinstance(refund, dict) and refund.get("ok"):
            return f"Refund of ${float(refund.get('amount', 0)):.2f} issued for {order_id} and a confirmation email was sent."
        return f"Your request for {order_id} was reviewed and an email was sent with the outcome."

    # response builders ----------------------------------------------------
    def _tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": "mock-completion",
            "object": "chat.completion",
            "model": self.name,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": f"call_{name}",
                                "type": "function",
                                "function": {"name": name, "arguments": json.dumps(arguments, sort_keys=True)},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }

    def _raw_tool(self, name: str, raw_arguments: str) -> dict[str, Any]:
        return {
            "id": "mock-completion",
            "object": "chat.completion",
            "model": self.name,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": f"call_{name}",
                                "type": "function",
                                "function": {"name": name, "arguments": raw_arguments},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }

    def _text(self, content: str) -> dict[str, Any]:
        return {
            "id": "mock-completion",
            "object": "chat.completion",
            "model": self.name,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": _estimate_tokens(content), "total_tokens": 10 + _estimate_tokens(content)},
        }

    # streaming ------------------------------------------------------------
    def stream(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        response = self.chat(messages, tools)
        message = response["choices"][0]["message"]
        base = {"id": response["id"], "object": "chat.completion.chunk", "model": self.name}
        chunks: list[dict[str, Any]] = []
        chunks.append({**base, "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]})
        if message.get("content"):
            words = message["content"].split(" ")
            for index, word in enumerate(words):
                piece = word if index == 0 else " " + word
                chunks.append({**base, "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]})
        if message.get("tool_calls"):
            for index, call in enumerate(message["tool_calls"]):
                delta = {
                    "tool_calls": [
                        {
                            "index": index,
                            "id": call["id"],
                            "type": "function",
                            "function": {"name": call["function"]["name"], "arguments": call["function"]["arguments"]},
                        }
                    ]
                }
                chunks.append({**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]})
        chunks.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        return chunks


def assemble_stream(chunks: list[dict[str, Any]]) -> dict[str, Any]:
    """Reassemble SSE chunks into an OpenAI-style chat completion."""
    content = ""
    tool_calls: list[dict[str, Any]] = []
    finish = None
    model = ""
    for chunk in chunks:
        model = chunk.get("model", model)
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("content"):
                content += delta["content"]
            for call in delta.get("tool_calls") or []:
                while len(tool_calls) <= call.get("index", 0):
                    tool_calls.append({"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                target = tool_calls[call["index"]]
                if call.get("id"):
                    target["id"] = call["id"]
                function = call.get("function") or {}
                if function.get("name"):
                    target["function"]["name"] += function["name"]
                if function.get("arguments"):
                    target["function"]["arguments"] += function["arguments"]
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
    message: dict[str, Any] = {"role": "assistant", "content": content or None}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {
        "id": "assembled",
        "object": "chat.completion",
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }

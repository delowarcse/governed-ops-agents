"""Model clients. The runtime only sees plain dicts, so runs can be stored and resumed."""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ModelTurn:
    stop_reason: str
    content: list[dict[str, Any]]
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    stop_details: dict[str, Any] | None = None

    @property
    def tool_uses(self) -> list[dict[str, Any]]:
        return [b for b in self.content if b.get("type") == "tool_use"]

    @property
    def text(self) -> str:
        return "\n".join(b["text"] for b in self.content if b.get("type") == "text").strip()


class ModelClient(Protocol):
    def create(
        self,
        *,
        model: str,
        effort: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelTurn: ...


class ClaudeModel:
    """Claude through the Messages API, with the loop owned by the runtime.

    The runtime runs its own loop, rather than the SDK tool runner or Managed Agents,
    because each tool call has to pass a permission check and may stop for a person's
    approval, which can take hours; the run is stored and resumed when they decide.
    """

    def __init__(self, client: Any | None = None) -> None:
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self._client = client

    def create(
        self,
        *,
        model: str,
        effort: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelTurn:
        response = self._client.beta.messages.create(
            model=model,
            max_tokens=16000,
            system=system,
            messages=messages,
            tools=tools,
            output_config={"effort": effort},
            # If the model declines for policy reasons, the API retries on its default
            # fallback model within the same call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        details = response.stop_details.to_dict() if response.stop_details else None
        return ModelTurn(
            stop_reason=response.stop_reason or "end_turn",
            # Blocks are echoed back exactly as returned (thinking blocks included).
            content=[block.to_dict(mode="json") for block in response.content],
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            model=response.model,
            stop_details=details,
        )


Script = Callable[[list[dict[str, Any]]], ModelTurn]


@dataclass
class ScriptedModel:
    """A deterministic stand-in for tests: returns pre-written turns in order."""

    turns: list[ModelTurn | Script]
    calls: list[dict[str, Any]] = field(default_factory=list)

    def create(self, **request: Any) -> ModelTurn:
        # Snapshot: the runtime keeps appending to the same message list.
        self.calls.append(copy.deepcopy(request))
        if not self.turns:
            raise AssertionError("ScriptedModel ran out of turns")
        turn = self.turns.pop(0)
        return turn(request["messages"]) if callable(turn) else turn


def tool_turn(*calls: tuple[str, dict[str, Any]], text: str = "") -> ModelTurn:
    """Build an assistant turn that calls tools. Ids are stable for assertions."""
    content: list[dict[str, Any]] = [{"type": "text", "text": text}] if text else []
    for i, (name, args) in enumerate(calls):
        content.append({"type": "tool_use", "id": f"toolu_{name}_{i}", "name": name, "input": args})
    return ModelTurn("tool_use", content)


def final_turn(text: str) -> ModelTurn:
    return ModelTurn("end_turn", [{"type": "text", "text": text}])


def scripted(turns: Iterable[ModelTurn | Script]) -> ScriptedModel:
    return ScriptedModel(list(turns))

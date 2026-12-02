"""Plain chat client for Jigyasa and the smoke script (no forced tool calls; the reply is text)."""
from __future__ import annotations

import os


class AnthropicChat:
    def __init__(self, model: str | None = None):
        import anthropic
        self.client = anthropic.Anthropic()
        self.model = model or os.environ.get("TUTOR_JIGYASA_MODEL", "claude-sonnet-5-5")

    def chat(self, system: str, messages: list[dict], max_tokens: int = 700) -> str:
        msg = self.client.messages.create(model=self.model, max_tokens=max_tokens,
                                          system=system, messages=messages)
        return "".join(getattr(b, "text", "") for b in msg.content).strip()

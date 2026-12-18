"""What a tool is.

A tool is a small Python function the model can ask us to run, for example
"read_file(path='notes.md')". Each tool says which permission level it needs;
the Guard (see safety.py) checks that before the tool touches any file.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from ..config import AgentConfig
from ..safety import Guard


@dataclass
class ToolContext:
    """Everything a tool may use: the agent's settings and its Guard."""

    config: AgentConfig
    guard: Guard


@dataclass
class Tool:
    name: str
    description: str  # the model reads this to decide when to use the tool
    permission: str  # "read", "write" or "modify"
    func: Callable[..., str]  # func(ctx, **arguments) -> text for the model
    parameters: dict[str, str] = field(default_factory=dict)  # name -> description

    def schema(self) -> dict:
        """The tool description in the format Ollama expects."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": {
                        name: {"type": "string", "description": text}
                        for name, text in self.parameters.items()
                    },
                    "required": list(self.parameters),
                },
            },
        }

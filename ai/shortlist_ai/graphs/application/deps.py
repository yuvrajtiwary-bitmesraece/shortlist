"""What the agent's nodes need, kept free of LangGraph imports so the app can import
it at start-up without loading LangGraph (spec 3.17: heavy modules load lazily)."""

from dataclasses import dataclass

from ...db import Database
from ...embed.embedder import Embedder
from ...llm import LLMClient


@dataclass
class Deps:
    db: Database
    llm: LLMClient
    embedder: Embedder


class RunFailure(Exception):
    """A run can't go on, for a reason the user can act on. `message` is shown."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

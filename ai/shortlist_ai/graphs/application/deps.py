"""What the agent's nodes need, kept free of LangGraph imports so the app can import
it at start-up without loading LangGraph (spec 3.17: heavy modules load lazily)."""

from dataclasses import dataclass, field

from ...db import Database
from ...embed.embedder import Embedder
from ...llm import LLMClient
from ...settings import Settings
from ...storage import MissingStorage, Storage

LOCAL_WEB_ORIGIN = "http://localhost:8000"


@dataclass
class Deps:
    db: Database
    llm: LLMClient
    embedder: Embedder
    storage: Storage = field(default_factory=MissingStorage)
    settings: Settings | None = None  # None (tests): tailoring is admins-only, no phone

    @property
    def tailoring_admins_only(self) -> bool:
        return True if self.settings is None else self.settings.tailoring_admins_only

    @property
    def web_origin(self) -> str:
        """Where share links point (web serves /r/<token>)."""
        return LOCAL_WEB_ORIGIN if self.settings is None else self.settings.web_origin


class RunFailure(Exception):
    """A run can't go on, for a reason the user can act on. `message` is shown."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

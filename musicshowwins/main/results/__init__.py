"""Evidence collected for one Korean show date, independent of public wins."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, kw_only=True)
class Claim:
    publisher: str
    kind: str
    url: str
    origin: str = ""
    artist: str = ""
    song: str = ""
    outcome: str = "winner"
    published_at: datetime | None = None
    revision: str = ""
    online_only: bool = False

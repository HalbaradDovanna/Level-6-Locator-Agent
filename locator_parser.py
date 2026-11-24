"""Parse EVE Online locator-agent mails that have been pasted into Discord."""
import re
from dataclasses import dataclass
from datetime import datetime, timezone

# Matches the in-game locator mail:
#   I found <target> for you.
#   From: <agent>
#   Sent: 2026.11.03 18:58
#   ...
#   He is in the <system> system, <constellation> constellation of the <region> region.
# or, when docked:
#   She is at <station> station in the <system> system, <constellation> constellation of <region> region.
_PATTERN = re.compile(
    r"I found (?P<target>[^\n]+?) for you\."
    r"\s*From:\s*(?P<agent>[^\n]+?)\s+"
    r"Sent:\s*(?P<sent>\d{4}\.\d{2}\.\d{2}\s+\d{2}:\d{2})"
    r".{0,400}?"
    r"\b(?:He|She|It|They)\s+(?:is|are)\s+"
    r"(?:at\s+(?P<station>[^\n]+?)\s+station\s+)?"
    r"in\s+(?:the\s+)?(?P<system>[^\n]+?)\s+system,\s+"
    r"(?P<constellation>[^\n]+?)\s+constellation\s+of\s+(?:the\s+)?(?P<region>[^\n]+?)\s+region",
    re.DOTALL,
)


@dataclass(frozen=True)
class Sighting:
    target: str
    system: str
    constellation: str
    region: str
    sent_at: str  # ISO 8601, UTC (EVE time)
    agent: str
    station: str = ""  # empty when the target is in space


def parse_locator_messages(text: str) -> list[Sighting]:
    """Return every locator result found in a Discord message (usually 0 or 1)."""
    results = []
    for m in _PATTERN.finditer(text or ""):
        sent = datetime.strptime(
            re.sub(r"\s+", " ", m.group("sent")), "%Y.%m.%d %H:%M"
        ).replace(tzinfo=timezone.utc)
        results.append(
            Sighting(
                target=m.group("target").strip(),
                system=m.group("system").strip(),
                constellation=m.group("constellation").strip(),
                region=m.group("region").strip(),
                sent_at=sent.isoformat(),
                agent=m.group("agent").strip(),
                station=(m.group("station") or "").strip(),
            )
        )
    return results

"""The data that moves between steps, and small helpers for links and files."""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from typing_extensions import Annotated

Kind = Literal["News", "Read", "Watch"]
TRACKING = {"ref", "fbclid", "gclid", "si", "source"}


def https_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or len(value) > 1500:
        raise ValueError(f"Not a plain public https link: {value[:80]}")
    return value


def canonical_url(value: str) -> str:
    """One spelling per page, so the same story is recognized twice."""
    parts = urlsplit(value)
    host = (parts.hostname or "").lower().removeprefix("www.")
    video = host in {"youtube.com", "youtu.be"}
    query = [(k, v) for k, v in parse_qsl(parts.query)
             if not k.lower().startswith("utm_") and k not in TRACKING and not (video and k in {"t", "start"})]
    if host == "youtu.be":
        return "https://youtube.com/watch?" + urlencode([("v", parts.path.strip("/"))])
    path = parts.path.rstrip("/") or "/"
    if host == "arxiv.org":
        path = re.sub(r"^/(?:pdf|html)/", "/abs/", path)
        path = re.sub(r"(?:v\d+)?(?:\.pdf)?$", "", path)
    return urlunsplit(("https", host, path, urlencode(sorted(query)), ""))


def title_key(value: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", value.casefold()).split())


def clip(value: str, limit: int) -> str:
    """Shorten at a word boundary. An overlong sentence should not cost the day's edition."""
    value = " ".join(value.split())
    if len(value) <= limit:
        return value
    return value[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"


Url = Annotated[str, AfterValidator(https_url)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Candidate(Record):
    id: str = ""
    source: str
    publisher: str = Field(min_length=1, max_length=60)
    title: str = Field(min_length=1, max_length=300)
    url: Url
    published: date
    date_is_exact: bool = True  # False: the page had no date, so this is when it was linked
    excerpt: str = Field(min_length=1, max_length=4000)
    video: bool = False


class SourceStatus(Record):
    source: str
    url: str
    ok: bool
    found: int = 0
    note: str = ""


class Batch(Record):
    """Everything collected for one day. Saved, so the same day can be re-ranked later."""
    date: date
    candidates: list[Candidate]
    statuses: list[SourceStatus] = []


class Story(Record):
    source: str
    publisher: str
    type: Kind
    title: str
    detail: str
    url: Url
    meta: str = ""
    topics: list[str] = Field(min_length=1)


class Evidence(Record):
    label: str
    url: Url


class Trend(Record):
    title: str
    detail: str
    watch: str
    evidence: list[Evidence] = Field(min_length=2, max_length=3)


class Issue(Record):
    date: date
    brief: list[Story] = Field(min_length=1, max_length=7)
    weekly_trends: list[Trend] = []
    written_by: dict[str, str] = {}
    unreachable: list[str] = []


# What each model step must return. Kept loose on lengths: the program clips long text.

class Score(Record):
    id: str
    relevance: int = Field(ge=0, le=10)
    usefulness: int = Field(ge=0, le=10)
    novelty: int = Field(ge=0, le=10)
    significance: int = Field(ge=0, le=10)
    story: str
    eligible: bool
    reason: str


class RankAnswer(Record):
    scores: list[Score]


class Draft(Record):
    id: str
    title: str = Field(min_length=1)
    detail: str = Field(min_length=1)
    type: Kind
    topics: list[str]


class WriteAnswer(Record):
    items: list[Draft]


class TrendDraft(Record):
    title: str = Field(min_length=1)
    detail: str = Field(min_length=1)
    watch: str = Field(min_length=1)
    evidence_ids: list[str]


class TrendsAnswer(Record):
    trends: list[TrendDraft]


def save_json(path: Path, value: Any) -> None:
    """Write to a temporary file first, so a crash never leaves half a file."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))

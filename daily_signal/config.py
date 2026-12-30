"""Paths and settings. Everything a person edits lives in config/ and prompts/."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"
PROMPTS = ROOT / "prompts"
WEB = ROOT / "web"
DATA = Path(os.environ.get("DAILY_SIGNAL_DATA", ROOT / "data"))
BUILD = Path(os.environ.get("DAILY_SIGNAL_BUILD", ROOT / "build"))

STEPS = ("rank", "write", "trends")
CRITERIA = ("relevance", "usefulness", "novelty", "significance")


class Settings(BaseModel):
    """Unknown keys are errors, so a typo in a settings file is reported, not ignored."""
    model_config = ConfigDict(extra="forbid")


class Preferences(Settings):
    timezone: str
    publish_to: Literal["github-pages", "none"]
    publish_hour: int = Field(ge=0, le=23)
    edition_size: int = Field(ge=1, le=7)
    minimum_score: float = Field(ge=0, le=10)
    candidate_limit: int = Field(ge=1, le=200)
    lookback_days: int = Field(ge=1, le=14)
    source_item_limit: int = Field(ge=1, le=100)
    ranking_weights: dict[str, float]
    topics: dict[str, str] = Field(min_length=1)
    editorial_profile: str

    @model_validator(mode="after")
    def check(self):
        if set(self.ranking_weights) != set(CRITERIA) or abs(sum(self.ranking_weights.values()) - 1) > 1e-6:
            raise ValueError(f"ranking_weights needs exactly {', '.join(CRITERIA)}, adding up to 1")
        ZoneInfo(self.timezone)
        return self

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def now(self) -> datetime:
        return datetime.now(self.zone)


class ModelChoice(Settings):
    engine: Literal["claude", "chatgpt"]
    model: str = Field(min_length=1)
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None

    def __str__(self):
        return f"{self.engine}/{self.model}"


class Endpoint(Settings):
    kind: Literal["feed", "listing", "youtube", "hn", "tldr"]
    url: str
    pattern: str = ""
    exclude: str = ""
    keep: str = ""


class Source(Settings):
    id: str = Field(pattern=r"^[a-z0-9-]+$")
    name: str = Field(min_length=1, max_length=60)
    homepage: str
    endpoints: list[Endpoint] = Field(min_length=1)


def _read(name: str) -> dict:
    return yaml.safe_load((CONFIG / name).read_text(encoding="utf-8")) or {}


def load_preferences() -> Preferences:
    values = _read("preferences.yaml")
    if (CONFIG / "preferences.local.yaml").exists():
        values |= _read("preferences.local.yaml")
    return Preferences.model_validate(values)


def load_models(engine: str | None = None) -> dict[str, list[ModelChoice]]:
    """The model choices per step, optionally limited to one engine."""
    name = "models.local.yaml" if (CONFIG / "models.local.yaml").exists() else "models.yaml"
    steps = _read(name).get("steps") or {}
    if set(steps) != set(STEPS):
        raise ValueError(f"config/{name} must define exactly these steps: {', '.join(STEPS)}")
    out = {}
    for step in STEPS:
        choices = [ModelChoice.model_validate(row) for row in steps[step] or []]
        out[step] = [c for c in choices if engine in (None, c.engine)]
        if not out[step]:
            raise ValueError(f"config/{name}: step '{step}' has no entry" + (f" for engine {engine}" if engine else ""))
    return out


def load_sources() -> list[Source]:
    sources = [Source.model_validate(row) for row in _read("sources.yaml")["sources"]]
    if len({s.id for s in sources}) != len(sources):
        raise ValueError("config/sources.yaml: each source id may appear only once")
    return sources


def load_prompt(step: str) -> str:
    return (PROMPTS / f"{step}.md").read_text(encoding="utf-8")

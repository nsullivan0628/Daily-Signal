"""Put the site on GitHub Pages by pushing it to the repository's gh-pages branch.

Only the finished pages and editions are pushed. Profiles, prompts sent and scores stay in data/.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from .config import ROOT
from .models import Issue

BRANCH = "gh-pages"


class PublishError(RuntimeError):
    pass


def git(*args: str, cwd: Path = ROOT, check=True) -> str:
    env = os.environ | {"GIT_TERMINAL_PROMPT": "0"}  # a scheduled run cannot answer a password question
    try:
        done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=120, env=env)
    except subprocess.TimeoutExpired:
        raise PublishError(f"git {args[0]} did not finish") from None
    if check and done.returncode:
        raise PublishError(f"git {args[0]} failed: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


def remote() -> str:
    return git("remote", "get-url", "origin")


def address(url: str) -> str:
    """The public address of the site, for a GitHub repository."""
    found = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if not found:
        return ""
    owner, name = found[1].lower(), found[2]
    return f"https://{owner}.github.io/" + ("" if name.lower() == f"{owner}.github.io" else f"{name}/")


def check_access() -> None:
    """Raise if this computer cannot push to the repository. Changes nothing."""
    git("push", "--dry-run", "origin", f"HEAD:refs/heads/{BRANCH}-access-check")


def publish(issues: Path, build: Callable[[], Path], url: str | None = None) -> str:
    """Push the site. Editions that exist only online are brought back first, so none can be lost."""
    url = url or remote()
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder, "site")
        if git("ls-remote", "--heads", url, BRANCH):
            git("clone", "--quiet", "--depth", "1", "--branch", BRANCH, url, str(work))
        else:
            work.mkdir()
            git("init", "--quiet", "--initial-branch", BRANCH, cwd=work)
            git("remote", "add", "origin", url, cwd=work)
        saved = work / "editions"
        saved.mkdir(exist_ok=True)
        issues.mkdir(parents=True, exist_ok=True)
        for path in saved.glob("20??-??-??.json"):
            if not (issues / path.name).exists():
                Issue.model_validate_json(path.read_text(encoding="utf-8"))
                shutil.copy(path, issues / path.name)
        home = build()
        for path in issues.glob("20??-??-??.json"):
            shutil.copy(path, saved / path.name)
        for name in ("index.html", "archive.html"):
            shutil.copy(home.parent / name, work / name)
        shutil.copytree(home.parent / "issues", work / "issues", dirs_exist_ok=True)
        (work / ".nojekyll").touch()
        git("add", "--all", cwd=work)
        if git("status", "--porcelain", cwd=work):
            # A neutral author, so a personal email address is not repeated in public every day.
            git("config", "user.name", "Daily Signal", cwd=work)
            git("config", "user.email", "daily-signal@localhost", cwd=work)
            git("commit", "--quiet", "-m", "Update the site", cwd=work)
            git("push", "--quiet", "origin", BRANCH, cwd=work)
    return address(url)

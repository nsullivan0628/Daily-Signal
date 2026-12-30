"""Ask a model for structured JSON through a subscription you already have.

Two engines, one interface. `claude` runs the Claude Code command signed in to your Claude plan,
`chatgpt` runs the Codex command signed in to your ChatGPT plan. No API keys: any that are set in
the environment are hidden from the command, because either tool could otherwise bill them.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable, TypeVar

from pydantic import BaseModel, ValidationError

from .config import ModelChoice
from .models import save_json, write_text

Answer = TypeVar("Answer", bound=BaseModel)
Log = Callable[[str], None]

TIMEOUT = 900
COMMANDS = {"claude": "claude", "chatgpt": "codex"}
API_KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY")
# Both services accept a subset of JSON Schema. The full rules are checked here afterwards.
UNSUPPORTED = {"title", "default", "description", "minLength", "maxLength", "minimum", "maximum"}


class EngineError(RuntimeError):
    """The command failed: not installed, signed out, out of usage, or timed out."""


def answer_schema(answer: type[BaseModel]) -> dict:
    def clean(node, names=False):
        if isinstance(node, list):
            return [clean(x) for x in node]
        if not isinstance(node, dict):
            return node
        # Inside "properties" and "$defs" the keys are field names, not schema keywords.
        out = {k: clean(v, k in {"properties", "$defs"}) for k, v in node.items() if names or k not in UNSUPPORTED}
        if not names and out.get("type") == "object":
            out["required"] = list(out.get("properties", {}))
            out["additionalProperties"] = False
        return out
    return clean(answer.model_json_schema())


def _run(command: list[str], stdin: str, folder: str) -> str:
    name = command[0]
    path = shutil.which(name)
    if not path:
        raise EngineError(f"the `{name}` command is not installed or not on PATH")
    env = {k: v for k, v in os.environ.items() if k not in API_KEYS}
    try:
        done = subprocess.run([path, *command[1:]], input=stdin, capture_output=True, text=True,
                              encoding="utf-8", timeout=TIMEOUT, cwd=folder, env=env)
    except subprocess.TimeoutExpired:
        raise EngineError(f"`{name}` gave no answer within {TIMEOUT // 60} minutes") from None
    if done.returncode:
        # Claude reports some failures, such as being signed out, on standard output.
        text = done.stderr.strip() or done.stdout.strip()
        try:
            text = json.loads(done.stdout)["result"] or text
        except (ValueError, KeyError, TypeError):
            pass
        raise EngineError(f"`{name}` failed: {text[-400:] or f'exit code {done.returncode}'}")
    return done.stdout


def ask_claude(choice: ModelChoice, system: str, user: str, schema: dict) -> tuple[object, dict]:
    command = ["claude", "-p", "--model", choice.model, "--system-prompt", system,
               "--json-schema", json.dumps(schema), "--output-format", "json",
               # Text in, JSON out: no tools, no personal settings, no saved session.
               "--tools", "", "--safe-mode", "--strict-mcp-config", "--no-session-persistence"]
    if choice.effort:
        command += ["--effort", choice.effort]
    with tempfile.TemporaryDirectory() as folder:
        result = json.loads(_run(command, user, folder))
    if result.get("is_error"):
        raise EngineError(f"`claude` failed: {str(result.get('result'))[-400:]}")
    if result.get("structured_output") is None:
        raise ValueError("no structured answer was returned")
    return result["structured_output"], result.get("usage") or {}


def ask_chatgpt(choice: ModelChoice, system: str, user: str, schema: dict) -> tuple[object, dict]:
    with tempfile.TemporaryDirectory() as folder:
        schema_file, answer_file = Path(folder, "schema.json"), Path(folder, "answer.json")
        schema_file.write_text(json.dumps(schema), encoding="utf-8")
        command = ["codex", "exec", "--model", choice.model,
                   "--sandbox", "read-only", "--web-search", "disabled",
                   "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check",
                   "--output-schema", str(schema_file), "--output-last-message", str(answer_file), "--json"]
        if choice.effort:
            command += ["--effort", choice.effort]
        # Codex has no separate system prompt option, so the instructions lead the message.
        events = _run([*command, "-"], f"{system}\n\nAnswer directly. Do not run commands.\n\n{user}", folder)
        if not answer_file.exists():
            raise EngineError("`codex` finished without an answer")
        answer = json.loads(answer_file.read_text(encoding="utf-8"))
    usage = {}
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "turn.completed":
            usage = event.get("usage") or {}
    return answer, usage


ENGINES = {"claude": ask_claude, "chatgpt": ask_chatgpt}


def ask(step: str, choices: list[ModelChoice], system: str, data: dict, answer: type[Answer],
        trace: Path, check: Callable[[Answer], None] = lambda _: None, log: Log = print) -> tuple[Answer, str]:
    """Return a checked answer and the model that gave it.

    Each model gets a second try with the exact problem pointed out. Then the next model in
    config/models.yaml takes over. What was sent and received is saved in `trace`.
    """
    schema = answer_schema(answer)
    user = json.dumps(data, ensure_ascii=False, indent=1, default=str)
    write_text(trace / f"{step}.instructions.md", system)
    write_text(trace / f"{step}.input.json", user)
    attempts, problems = [], []
    for choice in choices:
        message = user
        for attempt in (1, 2):
            started = time.monotonic()
            record = {"model": str(choice), "attempt": attempt}
            attempts.append(record)
            raw = None
            try:
                raw, record["usage"] = ENGINES[choice.engine](choice, system, message, schema)
                result = answer.model_validate(raw)
                check(result)
                record["ok"] = True
                return result, str(choice)
            except EngineError as error:
                record["problem"] = str(error)
                problems.append(f"{choice}: {error}")
                break  # asking the same command again would fail the same way
            except (ValidationError, ValueError) as error:
                record["problem"] = str(error)[:1500]
                if attempt == 2:
                    problems.append(f"{choice}: unusable answer ({str(error)[:200]})")
                message = (f"{user}\n\nYour previous answer was rejected:\n{record['problem']}\n"
                           "Return the complete corrected answer.")
            finally:
                record["seconds"] = round(time.monotonic() - started, 1)
                record["answer"] = raw
                save_json(trace / f"{step}.attempts.json", attempts)
        log(f"  {step}: {problems[-1]}")
    raise EngineError(f"The {step} step failed. " + " | ".join(problems))


def login_status(engine: str) -> tuple[bool, str]:
    """Whether the command is installed and signed in with a subscription."""
    command = {"claude": ["claude", "auth", "status", "--json"], "chatgpt": ["codex", "login", "status"]}[engine]
    path = shutil.which(command[0])
    if not path:
        return False, f"`{command[0]}` is not installed"
    env = {k: v for k, v in os.environ.items() if k not in API_KEYS}
    try:
        done = subprocess.run([path, *command[1:]], capture_output=True, text=True, timeout=30, env=env)
    except subprocess.TimeoutExpired:
        return False, f"`{command[0]}` did not respond"
    if engine == "claude":
        try:
            info = json.loads(done.stdout)
        except ValueError:
            info = {}
        if not info.get("loggedIn"):
            return False, "not signed in; run `claude auth login`"
        return True, f"signed in ({info.get('subscriptionType') or info.get('authMethod') or 'account'})"
    text = " ".join((done.stdout + done.stderr).split())
    if done.returncode or "chatgpt" not in text.lower():
        return False, f"not signed in with ChatGPT; run `codex login` ({text[:80]})"
    return True, text[:80]

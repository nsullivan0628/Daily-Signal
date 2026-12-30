#!/bin/bash
# Schedule the daily run on this Mac. Safe to run again after moving the folder or changing the hour.
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"
label="com.dailysignal.daily"
plist="$HOME/Library/LaunchAgents/$label.plist"

if [ "${1:-}" = "--remove" ]; then
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  rm -f "$plist"
  echo "The daily schedule is removed. Your editions are untouched."
  exit 0
fi

case "$root/" in
  "$HOME/Desktop/"*|"$HOME/Documents/"*|"$HOME/Downloads/"*|"$HOME/Library/Mobile Documents/"*)
    echo "macOS blocks scheduled jobs from reading Desktop, Documents, Downloads and iCloud."
    echo "Move this folder somewhere like $HOME/daily-signal, then run this again."
    exit 1;;
esac
command -v uv >/dev/null || { echo "Install uv first: https://docs.astral.sh/uv/getting-started/installation/"; exit 1; }

uv sync --quiet
uv run daily-signal doctor || { echo; echo "Fix the lines marked FIX, then run this again."; exit 1; }

mkdir -p "$HOME/Library/LaunchAgents" data
# Later hours are second chances: a run does nothing once the day's edition exists.
uv run python - "$root" "$label" "$plist" <<'PY'
import os, plistlib, sys
from daily_signal.config import load_preferences
root, label, plist = sys.argv[1:]
hour = load_preferences().publish_hour
with open(plist, "wb") as f:
    plistlib.dump({
        "Label": label,
        "ProgramArguments": [f"{root}/.venv/bin/daily-signal", "run", "--if-due"],
        "WorkingDirectory": root,
        "EnvironmentVariables": {"PATH": os.environ["PATH"]},
        "RunAtLoad": True,
        "StartCalendarInterval": [{"Hour": h, "Minute": 0} for h in sorted({min(hour + x, 23) for x in (0, 1, 2, 4, 6, 9)})],
        "StandardOutPath": f"{root}/data/daily.log",
        "StandardErrorPath": f"{root}/data/daily.log",
    }, f)
PY
launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$plist"

echo
echo "Scheduled. If today's edition is due, it is being made now; follow it with: tail -f data/daily.log"
echo "Bookmark this address in Chrome:"
uv run python -c "from daily_signal import cli, publish; from daily_signal.config import load_preferences; print(publish.address(publish.remote()) if load_preferences().publish_to != 'none' else cli.rebuild().as_uri())"

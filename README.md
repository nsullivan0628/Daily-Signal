# Daily Signal

A daily briefing on AI engineering. Each morning it reads 20 sources, picks the five stories that
matter most to you, writes one sentence on each, and connects the week into a few trends. Your
Mac writes it with the Claude or ChatGPT subscription you already have, and publishes it to a free GitHub Pages site.

The finished editions are public. Your profile, sign-ins and run records stay on your computer, and git ignores them.

## See it first

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which also installs Python.

    git clone https://github.com/nsullivan0628/Daily-Signal.git ~/daily-signal
    cd ~/daily-signal
    uv run daily-signal demo --open

That opens a sample site with made-up stories. It uses no model and no network.

## Set it up

1. Install and sign in to at least one of these. With both, one takes over when the other fails.

   | Subscription | Install | Sign in |
   | --- | --- | --- |
   | Claude | [Claude Code](https://code.claude.com/docs/en/setup) | `claude auth login` |
   | ChatGPT | [Codex CLI](https://learn.chatgpt.com/docs/codex/cli) | `codex login` |

2. Check it: `uv run daily-signal doctor --live`
3. Make and publish today's edition: `uv run daily-signal run`. The first run creates the `gh-pages` branch.
4. Once only: on GitHub, open Settings, then Pages. Choose "Deploy from a branch", `gh-pages` and `/ (root)`.
5. Schedule it: `scripts/install-mac.sh`. This also prints the address to bookmark.

To keep the site on your computer instead, set `publish_to: none` in `config/preferences.yaml` and skip step 4.

The schedule starts at 6:00. If the Mac is asleep, the run happens when it wakes. If a run fails, it
tries again later in the day, and the page says that today's edition is late. Details are in `data/daily.log`. To stop: `scripts/install-mac.sh --remove`.

Keep the folder out of Desktop, Documents and Downloads. macOS blocks scheduled jobs from reading those.

## Make it yours

| To change | Edit |
| --- | --- |
| Which model does each step | [config/models.yaml](config/models.yaml) |
| Who it is written for, number of stories, weights, topics | [config/preferences.yaml](config/preferences.yaml) |
| Sources | [config/sources.yaml](config/sources.yaml) |
| How stories are judged and written | [prompts/](prompts) |
| How it looks | [web/style.css](web/style.css), then `uv run daily-signal publish` |

This repository is public. Put anything personal in `config/preferences.local.yaml`, which git ignores:

    editorial_profile: >
      Your role, what you work on, and what you want to hear about.

## Commands

    uv run daily-signal run                     make and publish today's edition
    uv run daily-signal run --engine chatgpt    the same, with one subscription only
    uv run daily-signal replay                  try new prompts or models on a saved day; publishes nothing
    uv run daily-signal sources                 test every source
    uv run daily-signal collect                 list today's stories without using a model
    uv run daily-signal open                    open the copy on this computer
    uv run python -m unittest discover -s tests

[How it works](docs/how-it-works.md) explains the prompting in plain words.

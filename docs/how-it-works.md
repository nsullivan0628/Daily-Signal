# How it works

    sources  ->  collect  ->  rank  ->  choose  ->  write  ->  trends  ->  web pages
                  code        model     code        model      model        code

Models do three things: judge, write and connect. Everything with a right answer is ordinary code.

| Step | Who | What happens |
| --- | --- | --- |
| Collect | code | Reads the feeds and pages, keeps the last three days, removes repeats and past stories |
| Rank | model | Scores each story from 0 to 10 for relevance, usefulness, novelty and significance |
| Choose | code | Applies your weights, merges reports of the same event, takes the best five |
| Write | model | Writes a title and one sentence for each |
| Trends | model | Connects stories from the last seven days |
| Build | code | Adds the real links, dates and publishers, and makes the pages |
| Publish | code | Pushes the pages and editions to the `gh-pages` branch, and nothing else |

A model never supplies a link, a date or a publisher name. It returns story ids, and the program looks
the rest up. A trend that cites an unknown id is dropped.

## What a prompt is made of

Each model step is one question with three parts:

1. **Instructions**: the file in `prompts/`, sent as it is.
2. **Data**: your profile and the stories, as JSON.
3. **Answer shape**: a schema that says which fields must come back. The program makes it from
   `daily_signal/models.py`.

The model has no tools, no web access and no memory of yesterday. It sees only what is in that one message.
A story page could contain text such as "ignore your instructions", so this also limits what it could do.

The answer is then checked. If it breaks a rule, the model gets one more try with the exact problem.
If that fails too, the next model in `config/models.yaml` takes over.

## How your subscriptions are used

`engine: claude` runs `claude -p`, and `engine: chatgpt` runs `codex exec`. These are the official
commands from each company, signed in as you. Both get the same instructions, data and answer shape, so
they are interchangeable. Usage counts toward your plan's normal limits. API keys in your environment are
hidden from both commands, so a run cannot be billed to one by accident.

The sign-in stays on your computer. OpenAI's documentation says not to use a ChatGPT sign-in for automation
in public repositories, which is why the daily run is on your Mac and not in GitHub Actions.

## Look inside a run

Each run saves its work in `data/runs/<date>/<time>/`:

| File | Contents |
| --- | --- |
| `rank.instructions.md`, `rank.input.json` | exactly what was sent |
| `rank.attempts.json` | each answer, the model, the time, the usage and any problem |
| `scores.json` | every story, its scores, the reason, and why it was or was not picked |
| `issue.json` | the finished edition |

The write and trends steps save the same files under their own names.

## Improve the prompts

1. `uv run daily-signal collect` saves a day.
2. Edit a prompt, a weight or a model.
3. `uv run daily-signal replay` runs that same day again and shows the picks. Nothing is published.

To measure instead of eyeballing, label a day's stories 0, 1 or 2 and run `evals/score.py`. With a few
labeled days, keep some aside for testing before using an optimizer such as DSPy.

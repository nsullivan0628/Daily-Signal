# Notes for coding agents

Read [docs/how-it-works.md](docs/how-it-works.md) first.

- This repository is public. The published site is public too. Never commit anything from `data/` or `build/`, a `*.local.yaml` file, a
  sign-in, or personal details in examples. Fixtures use made-up stories on example.com.
- Models judge, write and connect. Links, dates, publishers, ordering and limits belong to code.
- Both engines must keep working with the same prompt and schema.
- One failed source, a failed trends step, or one unusable model must not cost the day's edition.
  Say what failed instead of hiding it.
- `publish.py` may push only pages and editions, only to `gh-pages`, and never with force.
- Pages open from a file, with no server and no outside requests.
- Design: 20 sources in the left rail, brief about 70% wide, trends about 30% with details closed,
  forest green and paper colors.
- Test with `uv run python -m unittest discover -s tests`. Tests use no network and no model.

# LFC News Bot

## Working in this repo

- Start each new task with “AGENTS.md loaded.” Keep updates and the final summary brief.
- Start with `git status`, the relevant diff, or a targeted `rg` search. Read only the sections and callers needed for the change. Exclude dependencies, generated files, lockfiles, build output, runtime data, and logs from broad searches. Filter large output before reading it.
- Start in `main.py` for Telegram commands and callbacks, `sources/` for fetching, and `db.py` and `news_policy.py` for queues and retries. Use [NEWS_PIPELINE.md](docs/NEWS_PIPELINE.md) for pipeline behavior. For Persian translation, check `translate.py`, `translation_quality.py`, and `glossary.json`. For Telegram post formatting, check `formatter.py` and [TEMPLATE_GUIDE.md](docs/TEMPLATE_GUIDE.md).

## Local testing and publishing

- Run relevant `python -m pytest` tests first. Reuse the fake Telegram client and temporary SQLite fixtures in `tests/conftest.py`. Run the full suite when pipeline stages share the changed behavior or targeted tests leave a material gap.
- For live command testing, run `python main.py --commands-only` with a test bot, a test `ADMIN_CHAT_ID`, and a separate `DB_PATH` such as `data/news-local.db`. Keep `UPDATE_ENABLED=false` for routine tests. Start with `/id`, `/help`, and `/status`. `/check`, pasted news links, and publish buttons can still trigger processing or sends on demand.
- For a sample preview, use `python main.py --sample --dry-run` with a separate database. It can call configured providers and write SQLite state. `python main.py --once --dry-run` currently runs pending-send retries that can call Telegram. Use mocked Telegram for send-free cycle tests.
- For preview-only runs, set both `CHANNEL_ID=` and `CHANNEL_USERNAME=` explicitly. An unset username defaults to the production channel, and the publish button can use it even in manual mode. Use a test channel for live publishing checks. Follow [RELEASE_POLICY.md](docs/RELEASE_POLICY.md) for changes to production publishing or approval behavior.
- Keep `.env` values, credentials, and Telethon `.session` files out of commits and shared output. Update `.env.example` with placeholders when adding settings.

## Skills

- Use the normal workflow and Ponytail for small, scoped changes. Use `bmad-build` when a multi-file change benefits from structured implementation and verification.
- For architecture and cross-module tracing, start with the local Graphify graph and confirm findings in the source. Use targeted source searches if the graph is unavailable.
- Use `antislop-copywriting` for user-facing Persian copy where it helps. Follow the project's [message design system](docs/DESIGN_SYSTEM.md) and [template guide](docs/TEMPLATE_GUIDE.md).
- In the final summary, report the change, relevant verification and gaps, and the skills actually applied.

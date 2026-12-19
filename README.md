> **IN PROGRESS. USE AT YOUR OWN RISK.**
> This project is unfinished and changes without notice.

# SITREP

Personal breaking-news situational-awareness portal. Aggregates 500+ RSS/Atom feeds, alert APIs (USGS, NWS, GDACS, CISA, etc.), X/Twitter timelines, and GDELT into clustered, severity-scored stories with LLM classification.

## Quick start

```bash
uv sync
uv run python -m sitrep          # starts on 0.0.0.0:18447
```

Runs as a systemd user service on .200:

```bash
systemctl --user restart sitrep.service
journalctl --user -u sitrep.service -f
```

Environment lives in `~/.config/sitrep/env` (mode 600, sourced by the unit). Variables: see
`src/sitrep/config.py` for the full list. Key ones:

| Variable | Default | Purpose |
|---|---|---|
| `SITREP_PORT` | 18447 | HTTP port |
| `SITREP_DATA_DIR` | `./data` | SQLite DB + sources.json |
| `SITREP_LLM_BASE_URL` | `https://api.z.ai/api/anthropic` | Anthropic-compatible Messages API |
| `SITREP_LLM_API_KEY` | (falls back to `ZAI_API_KEY`) | API key for the LLM |
| `SITREP_X_BEARER_TOKEN` | (falls back to `X_BEARER_TOKEN`) | X API v2 bearer token |
| `SITREP_X_DAILY_POST_CAP` | 600 | Max X posts ingested per day |

## Adding your city (Google News local feed)

SITREP ships with ~24 US city feeds from Google News. To add your own:

1. Open `research/feeds_us.json`
2. Add an entry like this (use your city name, URL-encode spaces as `%20`):

```json
{
  "name": "Google News - Your City",
  "url": "https://news.google.com/rss/headlines/section/geo/Your%20City?hl=en-US&gl=US&ceid=US:en",
  "region": "north_america",
  "country": "US",
  "tier": 3,
  "state_media": false
}
```

3. Re-run the seed builder:

```bash
uv run python -c "
from sitrep.sources_seed import build_sources, save_sources_json
from pathlib import Path
sources = build_sources(Path('research'))
save_sources_json(sources, Path('data/sources.json'))
print(f'{len(sources)} sources written')
"
```

4. Restart SITREP. The new feed will be loaded on startup.

**Notes**: Google News enforces rate limits. SITREP automatically spaces Google News requests at least 10 minutes apart and backs off the entire host on 429 responses. Ambiguous city names (e.g., "Portland") resolve to Google's default match -- check the feed's `<title>` element to verify you got the right city.

## Tests

```bash
uv run pytest --cov=sitrep -q
```

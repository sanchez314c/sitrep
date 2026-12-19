# SITREP — IMPLEMENT.md

Personal breaking-news situational-awareness portal. Single user, LAN, port 18447.
Base design: `research/ARCHITECTURE.md` (adopted). This file records decisions made in conversation (2026-11-16) and the amendments that override ARCHITECTURE.md where they conflict.

## Decisions from conversation
1. User request: aggregate major + non-major local/regional/international breaking news, LLM (User's GLM coding endpoint) checks and updates in a perpetual loop.
2. User addition: ingest X.com (most up to date) but cross-check for fake news -> X posts are a source class subject to corroboration; never self-confirming.
3. Research by Sonnet agents -> `research/feeds_international.json` (200), `research/feeds_us.json`, `research/feeds_alerts.json` (46), `research/x_ingestion.md`, `research/zai_coding_plan.md`, `research/ARCHITECTURE.md`.

## Verified facts (live-tested 2026-11-16)
- GLM: `POST https://api.z.ai/api/anthropic/v1/messages`, headers `x-api-key`, `anthropic-version: 2023-06-01`. Models `glm-5.3`, `glm-5.3-flash`. Response has `usage.input_tokens/output_tokens`.
- `glm-5.3-flash` thinks by default (285 out tokens, 7.2s). Send `"thinking":{"type":"disabled"}` -> 12 tokens, 1.2s. Send it on ALL calls.
- Assistant prefill is NOT continued (model re-emits full object). Do not prefill. Parse by extracting outermost `{...}`; strip ```json fences.
- Response `content` may contain `thinking` blocks; use only `type=="text"` blocks.
- X API v2 with `X_BEARER_TOKEN`: pay-per-use, ~$0.005/post read [third-party pricing, unverified]. Timelines endpoint `GET https://api.x.com/2/users/:id/tweets?since_id=..&max_results=..&tweet.fields=created_at,public_metrics,author_id&exclude=retweets,replies`. Exact formats in `research/x_ingestion.md`.

## Amendments to ARCHITECTURE.md
A1. **LLM key**: env `SITREP_LLM_API_KEY`, fallback `ZAI_API_KEY`. Base URL env `SITREP_LLM_BASE_URL` default `https://api.z.ai/api/anthropic`. Models env-configurable. Z.AI Coding Plan ToS may restrict non-coding-tool use (see zai_coding_plan.md) — User informed; swapping key is a config change.
A2. **LLM budget** default `daily_token_budget = 1_500_000`, brief every 15 min, flash batch cadence 60s. Peak-hour (Mon–Fri 06:00–10:00 UTC = 14–18 UTC+8) multiplier awareness: during peak, brief interval x2 and only immediate-priority classify.
A3. **X source class** `class='x'`. Each X handle = its own source row: `id='x:<handle>'`, `owner_group='x:<handle>'` EXCEPT official accounts of an outlet map to that outlet's owner_group (e.g. `x:Reuters` -> `reuters`, `x:AP` -> `ap`, `x:BBCBreaking` -> `bbc`) so they don't double count. Tiers from x_ingestion.md reliability tags: wire/official = tier per outlet (1-2) and class `x_official`; aggregator = tier 4; OSINT-unverified = tier 4.
   - Corroboration rule: a cluster whose non-state origins are ALL X (class x / x_official aggregator types) cannot exceed `DEVELOPING`; label `X_ONLY` when every member is from X with independent_count >= 1 and no x_official member. UI text: "X only — unverified".
   - Official agency X accounts (USGS, NWS, CISA, WhiteHouse) count as `official` class -> OFFICIAL label allowed.
   - Heuristic severity for X-only clusters capped at 3 (with unverified_high badge if >=3 keywords).
A4. **X spend guard**: env `SITREP_X_DAILY_POST_CAP` default 600 (~$3/day). Count posts returned (not requests). When cap hit, X lane pauses until UTC midnight; UI status shows it. Poll each handle every 120s default, `max_results=10`, always `since_id`. Batch user-id resolution once at startup via `/2/users/by?usernames=` and cache in kv. Grok `x_search` fallback: implemented behind `SITREP_XAI_ENABLED=0` default OFF.
A5. **No http2 dep**, no freezegun — injected `Clock` protocol.
A6. **Sources build**: `sitrep/sources_seed.py` merges `research/feeds_*.json` + X handle list into a generated `data/sources.json` (committed) with tier/owner_group/state flags; `scripts/probe_feeds.py` re-probes and marks dead feeds disabled. Local region: default top-25 US metros from feeds_us.json; User may add city via Google News geo template.
A7. **Data dir** `data/` (sqlite `data/sitrep.db`). Env file `~/.config/sitrep/env` mode 600 sourced by systemd user unit (keys copied from shell env at install; never committed, never logged).
A8. Bind `0.0.0.0:18447`.

## API contract (frontend <-> backend) — JSON shapes
ClusterCard:
```json
{"id":1,"title":"str","summary":"str|null","severity":1,"severity_src":"heuristic|llm","severity_reason":"str|null",
 "label":"OFFICIAL|CONFIRMED|DEVELOPING|SINGLE_SOURCE|STATE_MEDIA_ONLY|X_ONLY","unverified_high":false,
 "independent_count":0,"state_count":0,"member_count":0,"x_count":0,"regions":["NA"],"region":"NA|null","country":"US|null",
 "category":"str|null","claims_status":"str|null","claims_note":"str|null","first_seen_at":0,"last_update_at":0,"rank":0.0,"is_alert":false}
```
ClusterDetail = ClusterCard + `"members":[{"id":1,"source":"str","source_id":"str","tier":1,"state_affiliated":false,"class":"news|x|x_official|official|primary_alert|gdelt","title":"str","url":"str","published_at":0,"origin_key":"str"}]`, `"entities":["str"]`.
Alert: `{"id":"str","type":"quake|nws|gdacs|cyber|tsunami|volcano|space|health|infra|aviation|gov","title":"str","severity":1,"url":"str|null","at":0,"cluster_id":1,"fields":{}}`
Brief: `{"id":1,"created_at":0,"model":"str","headline":"str","bullets":[{"cid":1,"text":"str","status":"new|escalating|stable|resolving"}],"watch":["str"],"caveats":"str|null"}` or `null`.
Status: `{"llm_state":"ok|degraded|budget|off|auth_failed","budget_used":0.0,"tokens_today":0,"queue_depth":0,"feeds_ok":0,"feeds_total":0,"x_state":"ok|capped|off|error","x_posts_today":0,"x_post_cap":600,"uptime_s":0,"version":"0.1.0"}`
Endpoints per ARCHITECTURE §8. List responses `{"items":[...],"next_cursor":"str|null"}`. SSE events per §8 (+ `status`).

## Build status
- [x] Backend core (built by opus-worker A, finished 2026-11-16 22:00; two stubs defect-fixed 2026-11-16 23:00)
- [x] Frontend (opus-worker B; 57 node helper tests green)
- [x] Review pass (backend reviewer + frontend/backend contract reviewer, 2026-11-16 23:00)
- [x] systemd user service + live validation (`sitrep.service`, 0.0.0.0:18447, ufw LAN-scoped)

## Completion fixes (2026-11-16 22:40-23:20, session after the Claude 5-hour limit killed the builder)

Runtime defects found by running it live, each fixed at the layer that produced it:

1. **SQLite misuse (blocker).** `db.py` used one connection (`check_same_thread=False`) from
   many `asyncio.to_thread` workers; guarded by an `asyncio.Lock`, which cannot serialize
   worker threads. Live log: `bad parameter or other API misuse` on ~40 feeds per poll.
   Rewritten: one dedicated owner thread owns the connection; every op is a job on its queue,
   coroutines await `asyncio.wrap_future`. Sync helpers block on the same queue for tests.
2. **Stale `lastrowid` (blocker).** `INSERT OR IGNORE` conflict returned the previous insert's
   rowid, so a duplicate article could be attached to an unrelated cluster. New
   `insert_ignoring()` returns `None` on skip (rowcount-based).
3. **Alert dedupe key mismatch.** Dedupe SELECTed raw `alert_id` bytes while storing sha1 —
   never matched, so every poll re-attempted the insert (and hit #2). Now keyed on sha1.
4. **LLM worker dead on arrival.** Read `result.cluster_id` / `result.title`, which do not
   exist on `ClassifyItem`; every batch raised and was swallowed. Rewritten: `cid` keying,
   per-batch attempt bounding, and a server-side severity clamp (max 5 for CONFIRMED/OFFICIAL,
   else 3; model may raise, never lower).
5. **Repair stub.** `_repair_classify` returned `[]`. Now a real one-shot repair call,
   logged as `classify_repair`, cid-filtered, budget/circuit aware.
6. **X-only cap stub.** `keyword_count = sum(1 for _ in [])`. Now `severity.count_risk_keywords()`.
7. **Scheduler starvation (blocker).** An overdue feed spawned a new task every 1s tick;
   the alert lane never got a slot (20 of 21 alert feeds never polled, 0 alert articles).
   Added an in-flight feed set. After the fix: 20/21 alert feeds polling, 832 alert articles.
8. **GDELT `{}` treated as a parse error.** Empty/`{}`/`[]` bodies are now zero records; a
   plain-text body from GDELT is backpressure under HTTP 200, not a feed failure.
9. **Missing loops.** `generate_brief` existed but was never called, and nothing pruned,
   merged, or checkpointed — the Situation Brief panel and retention were dead code.
   Added `brief_loop` (first brief after 60s, then every 900s) and `maintenance_loop`
   (`maintenance.py`: 14-day retention / 180-day for sev>=4, cluster merge pass mirroring
   `ClusterEngine.do_merge` into SQLite, WAL checkpoint, queue hygiene).
10. **Queue policy.** Classify gate admitted most clusters (queue 1541 and climbing at 5/min).
    Now enqueues sev>=3 or OFFICIAL only, caps at 400 sev>=3 rows, and maintenance drops
    stale low-severity rows. Result: queue 1541 -> 16.
11. **Alert type vocabulary.** EONET emitted `hazard`/`other`, off-contract, invisible to the
    UI tabs. Mapped to the contract values; an AST test now guards the whole parser module.
12. **`last_error` never cleared on success** (health page showed dead errors) and EONET
    alert types. Both fixed.

Tests: 227 -> 249 passing (db serialization/insert_ignoring/atomicity, LLM repair, alert
idempotency, keyword counts, scheduler in-flight dedupe + empty alert bodies, maintenance
prune/merge, alert-type contract).

Verified live (not just tests): service active on 0.0.0.0:18447, 495/496 feeds ok,
10.6k articles, 832 alert articles across quake/nws/cyber/tsunami/volcano/space/health,
GLM classify + repair + 2 briefs produced, X lane 117 posts under the 600/day cap,
no warnings in the journal after the fixes.

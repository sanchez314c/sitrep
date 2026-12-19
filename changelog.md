# SITREP changelog

## 2026-11-16 — completion pass (after the Claude 5-hour limit killed the builder)

### Added
- `maintenance.py`: retention prune (14 days, 180 for severity >= 4), cluster merge pass that
  mirrors `ClusterEngine.do_merge` into SQLite (articles moved, `merged_into`/`hidden` set,
  origins rebuilt, corroboration recomputed), WAL checkpoint, bookkeeping cleanup.
- `brief_loop` in the lifespan: Situation Brief every 15 min (first one 60 s after start),
  persisted to `briefs` and pushed over SSE as `brief`. `generate_brief` existed but had no
  caller, so the brief panel could never fill.
- `maintenance_loop` in the lifespan (first tick 120 s, then 10 min).
- `Database.run()` / `run_sync()`: atomic read-modify-write on the owner thread.
- `Database.insert_ignoring()`: returns the new rowid or `None` when a conflict skipped it.
- `Severity.count_risk_keywords()` for the X-only cap.

### Fixed
- `db.py` rewritten around a single owner thread. The previous single connection was used
  from multiple `asyncio.to_thread` workers; an `asyncio.Lock` cannot serialize threads, so
  live polling produced `bad parameter or other API misuse` on dozens of feeds per cycle.
- `INSERT OR IGNORE` returned the previous insert's `lastrowid` on conflict, which could point
  a duplicate article at another article's cluster.
- Alert dedupe compared raw `alert_id` bytes against stored sha1, so alerts were re-ingested
  every poll.
- `llm_worker` read non-existent attributes (`result.cluster_id`, `result.title`); every
  batch raised and was swallowed. Rewritten with `cid` keys, attempt bounding and a
  server-side severity clamp (never lowers; 4-5 only for CONFIRMED/OFFICIAL).
- `classify_batch` got `articles` from the worker but reads `members`, so the model was
  classifying empty headline lists (the constant "classify parse failed" repairs).
- `_repair_classify` was a stub returning `[]`; now a real one-shot repair.
- X-only severity cap was a stub (`sum(1 for _ in [])`).
- Scheduler spawned a new task for an in-flight overdue feed every second, starving the alert
  lane (20 of 21 alert feeds never polled). In-flight set added.
- GDELT `{}`/empty bodies and plain-text backpressure were recorded as feed failures.
- `last_error` was never cleared on a later success.
- EONET emitted `hazard`/`other`, outside the API's alert-type vocabulary, so those alerts
  never appeared in a UI tab.

### Tests
227 -> 249. New: `test_db_serialization.py` (concurrent reads/writes, insert_ignoring,
atomic run), `test_llm_repair.py` (repair retry, unknown cid dropped, alert idempotency),
`test_severity_keywords.py`, `test_maintenance.py` (prune, merge mirroring, checkpoint,
queue hygiene), `test_alert_types.py` (AST guard over the parser module), plus scheduler
in-flight dedupe and empty-body cases in `test_scheduler.py`.

### Deployed
`sitrep.service` (systemd --user, enabled, linger on), `0.0.0.0:18447`, env in
`~/.config/sitrep/env` (mode 600), ufw LAN-scoped allow.

# X.com breaking-news ingestion: live test results (2026-11-17 ~02:40 UTC)

No secrets in this file. Keys read from login-shell env (`bash -lic`), never printed.

## Recommendation

**Primary: X API v2 user timelines (list-based), polled with `since_id`.** Fallback: **xAI `x_search` on `/v1/responses`** for discovery of unlisted/emerging stories, run on a slow cadence (every 10-15 min), model `grok-4.3`.

Why: the X API returns exact posts, exact timestamps, zero hallucination, and bills only per post returned ($0.005). xAI x_search costs 10-40x more per useful post, takes 20-65s per call, and its results for a generic "breaking" query were mostly engagement-bait/shill accounts.

### Expected cost/day
| Route | Assumption | Cost/day |
|---|---|---|
| X API timelines, ~25 handles, poll every 2 min, `since_id` | only new posts billed; ~300-800 new posts/day across handles (my estimate, not measured) | ~$1.50-$4 |
| X API search/recent `(breaking OR "just in")`, every 2 min | ~10 new posts/poll worst case (7,200/day), mostly noise | up to ~$36 (not recommended) |
| xAI x_search grok-4.3, 2 turns, every 5 min | measured $0.049/call (8 posts fetched) x 288 | ~$14 |
| xAI x_search grok-4.3, every 3 min | x 480 | ~$23 |
| xAI x_search grok-4.7, 3-5 tool turns, every 5 min | measured $0.202/call (26 posts, 5 searches) x 288 | ~$58 |
| xAI x_search grok-4.7, every 3 min | x 480 | ~$97 |
Recommended mix: timelines every 2 min (~$2-4/day) + grok-4.3 x_search every 15 min (96 calls, ~$4.70/day) = about $7-9/day.

## 1. X API v2 (X_BEARER_TOKEN)

All 200 OK. Header `x-access-level: read`.

| Endpoint | Status | x-rate-limit-limit (per 15 min) |
|---|---|---|
| GET /2/tweets/search/recent | 200 | 450 |
| GET /2/users/by/username/:u | 200 | 300 |
| GET /2/users/by?usernames=a,b,... (batch, 15 names) | 200 | 2000 |
| GET /2/users/:id/tweets | 200 | 10000 |
| GET /2/tweets?ids=... | 200 | (not recorded) |
| GET /2/usage/tweets | 200 | 50 |

- Search returned live posts at the second (newest created_at within ~1 min of wall clock). Query as specified worked as-is, but results are noisy (random users saying "breaking", replies).
- **Tier: pay-per-use**, not Free/Basic/Pro. Evidence: `/2/usage/tweets` returns `project_cap: "3000000"`, `cap_reset_day: 22`, and `project_usage` went 0 -> 15 after I fetched exactly 10 search posts + 5 timeline posts (user lookups did not count). Web sources (third-party blogs, not x.com pricing page; X's own docs reportedly say 3M cap): $0.005 per post read, $0.010 per user read, Basic ($200) retired 2026-06-01, Enterprise above cap. Cap of 3M reads/month ~= $15k, irrelevant for personal use.
- Rate-limit headroom is huge vs need: 25 handles polled every 2 min = 25 calls x 7.5 polls = ~188 calls per 15 min, far under the 10000 limit. Use the batch `GET /2/users/by` once to resolve IDs and cache them.
- `DeptofDefense` not found (the other 14 handles resolved). Probably renamed (guess, unverified); look it up manually.
- Credits/billing balance is not exposed in headers; track `project_usage` via /2/usage/tweets.

Working request formats (key redacted):
```
GET https://api.x.com/2/tweets/search/recent
  ?query=(breaking OR "just in") -is:retweet lang:en&max_results=10
  &tweet.fields=created_at,public_metrics,author_id&expansions=author_id
  &user.fields=username,verified,verified_type,public_metrics
Authorization: Bearer <X_BEARER_TOKEN>

GET https://api.x.com/2/users/by?usernames=Reuters,AP,BNONews,...   (resolve IDs once)
GET https://api.x.com/2/users/{id}/tweets?max_results=5&tweet.fields=created_at&exclude=retweets,replies
    (add &since_id=<last_seen_id> on every later poll so only new posts are billed)
GET https://api.x.com/2/tweets?ids=1,2,3&tweet.fields=created_at,author_id&expansions=author_id   (verification)
```
Resolved: Reuters (id 1652541, 26.4M followers, verified_type business) etc. Reuters timeline had posts 4-5 minutes old at test time.

## 2. xAI API (XAI_API_KEY)

- `GET /v1/models` 200: grok-4.20-0309-{non-reasoning,reasoning,multi-agent}, grok-4.3, grok-4.5, grok-4.6, grok-4.7, grok-build-0.1, plus imagine models.
- `GET /v1/language-models` token prices ($/M = value/10000): grok-4.3 in 1.25 / out 2.50 / cached 0.20; grok-4.5 in 2.00 / out 6.00; grok-4.6 and 4.7 in 2.00 / out 6.00 / cached 0.50.
- **Current mechanism: `x_search` server-side tool on `POST /v1/responses`** (docs.x.ai/developers/tools/x-search). I did not test legacy `search_parameters` on chat completions; I could not find confirmation of its status in the fetched docs (unverified).
- Tool params: `allowed_x_handles` / `excluded_x_handles` (max 20, mutually exclusive, no @), `from_date`/`to_date` (YYYY-MM-DD only, day granularity, so "last 30 minutes" must be enforced via prompt text + client-side timestamp filter), `enable_image_understanding`, `enable_video_understanding`, request-level `max_turns`.
- **Billing (per docs, switched 2026-09-21): $5 / 1k posts fetched + $10 / 1k user profiles fetched, on top of tokens.** Counts are in `usage.server_side_tool_usage_details.x_posts_fetched` and not de-duplicated across the tool calls in one request. Total cost reported exactly in `usage.cost_in_usd_ticks` (1e10 ticks = $1). Older third-party pages still say $5/1k calls (outdated).

Working request (key redacted):
```
POST https://api.x.ai/v1/responses
Authorization: Bearer <XAI_API_KEY>
{"model":"grok-4.7",
 "input":[{"role":"user","content":"Use X search to find the latest breaking news posts on X from the last 30 minutes (current time is <UTC ISO>). Return ONLY strict JSON: {\"posts\":[{\"url\":\"https://x.com/<handle>/status/<id>\",\"author_handle\":\"\",\"text\":\"\",\"timestamp_iso\":\"\"}]} with up to 8 posts. Only include posts you actually retrieved; never invent URLs."}],
 "tools":[{"type":"x_search","from_date":"2026-11-16"}],
 "max_turns":3}
```
Response: output items `custom_tool_call` named `x_keyword_search` (and semantic/user/thread variants), then a `message` whose `content[].text` holds the JSON (strict JSON obeyed, no fencing) and `content[].annotations[].url` holds citations.

### Measured
| Run | Model | max_turns | Latency | Search calls | Posts fetched | Cost |
|---|---|---|---|---|---|---|
| A | grok-4.7 | 3 | 65.1 s | 5 | 26 | $0.2017 |
| B | grok-4.3 + allowed_x_handles (10 wire/OSINT handles) + from_date | 1 | 30.7 s | 1 | 0 | $0.0073 (returned `{"posts":[]}`) |
| C | grok-4.3 + allowed_x_handles, no date | 2 | 22.2 s | 1 | 8 | $0.0487 |

### Hallucination check (run A, 7 posts returned)
- 7/7 URLs exist (publish.twitter.com/oembed, needs `follow_redirects` since it 301s; author matches handle in all 7).
- Independent check via X API `GET /2/tweets?ids=`: 7/7 found, real author == claimed handle, created_at identical to Grok's timestamp_iso to the second. 7/7 IDs also appear in the response citations.
- Citations are real post links but in `https://x.com/i/status/<id>` form (no handle); handle comes from the model's JSON, which was correct here.
- So fabrication risk on URLs/timestamps looked low in this sample (n=7, one run; small sample, treat as indicative).

### Problems seen
1. **Signal quality is poor for a generic "breaking" prompt.** Run A returned crypto-shill, "JMD news live", and political-outrage aggregator accounts; run C returned parody/satire accounts ("BREAKING: Jerry Jones unveils new defensive scheme...") presented as breaking news. Grok does not judge reliability. Anything it returns needs a source-reliability gate.
2. **`allowed_x_handles` was not reliably honored.** Run C returned posts by handles not in the allow-list (CricketSatire, IUFBguy, etc.), and run B (same filter + from_date) returned nothing. Possible causes: filter not enforced when prompt asks for generic breaking news, or date/handle interaction. Not root-caused. Do not rely on Grok for per-account monitoring; use the X API for that.
3. Latency 22-65 s per call: fine for a 5-15 min poll, useless for sub-minute alerts.
4. Cost scales with posts fetched x turns and is not capped by `max_turns=1` alone; reasoning model tokens add a few cents.

## 3. Nitter / RSS bridges (dead)
Quick curl of RSS endpoints, no deployment: nitter.net/Reuters/rss -> 410 Gone; xcancel.com -> 451; nitter.poast.org -> no connection (000); rsshub.app/twitter -> 302 redirect (not served anonymously). Treat all as dead/unreliable. Do not build on them.

## Handles worth following (all 14 resolved except DeptofDefense)
Tag meaning: WIRE/OFFICIAL = primary source, trust; AGG = aggregator re-reporting, usually fast and mostly correct but rewrites others; OSINT = unverified, needs corroboration before alerting.

| Handle | Tag | Notes |
|---|---|---|
| Reuters | WIRE | verified business, 26.4M followers; live-tested timeline |
| AP | WIRE | |
| AFP | WIRE | |
| BBCBreaking | WIRE | |
| WhiteHouse | OFFICIAL | |
| CISAgov | OFFICIAL | cyber advisories |
| USGS_Quakes | OFFICIAL | earthquakes (automated) |
| NWS | OFFICIAL | weather; also consider regional NWS handles/@NWSNHC |
| DeptofDefense | OFFICIAL | NOT FOUND by that username; find current handle |
| BNONews | AGG | fast, long record, good first alert |
| spectatorindex | AGG | headlines/statistics, occasional errors |
| sentdefender | OSINT | military/conflict, unverified |
| Faytuks | OSINT | Middle East/conflict, unverified |
| OSINTdefender | OSINT | conflict feed, unverified |
| IntelCrab | OSINT | geopolitics/military, unverified |
Suggested rule: alert immediately on WIRE/OFFICIAL; require a WIRE/OFFICIAL or 2+ independent OSINT/AGG handles within ~10 min before alerting on OSINT-only claims.

## Build notes
- Cache user IDs; poll `/2/users/:id/tweets` per handle with `since_id`, `exclude=retweets,replies`, `max_results=5-10`. Persist last since_id per handle. 
- Sample timeline posts did not include reply/quote context; add `tweet.fields=referenced_tweets` if needed.
- Monitor spend via `GET /2/usage/tweets` (`project_usage` vs `project_cap`) and xAI `usage.cost_in_usd_ticks`.
- Weakest premises: (1) the $0.005/post price is from third-party blogs plus consistent counter behavior, not X's billing page, so confirm the dashboard balance after a day; (2) Grok result quality and handle-filter behavior based on 3 calls at one moment (a quiet-ish hour); (3) posts/day estimate for the cost table is a guess.

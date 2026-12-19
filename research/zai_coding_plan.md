# Z.AI GLM Coding Plan: limits and terms (researched 2026-11-16)

Sources (all docs.z.ai, fetched directly):
- Overview: https://docs.z.ai/devpack/overview
- Usage revision notice (2026-07-30): https://docs.z.ai/devpack/notice/usage-revision
- Usage policy: https://docs.z.ai/devpack/usage-policy
- FAQ: https://docs.z.ai/devpack/faq
- API key management: https://docs.z.ai/devpack/notice/api-key-management

## Limits (current plans)
Credit-based now, not prompt-based. Each plan has BOTH a 5-hour limit and a weekly limit.

| Plan | 5-hour credits | Weekly credits |
|------|---------------:|---------------:|
| Lite | 2,000 | 10,000 |
| Pro | 12,000 | 60,000 |
| Max | 28,000 | 140,000 |

- 5-hour quota resets 5 hours after consumption; weekly resets every 7 days.
- Models: GLM-5.3 and GLM-5.3-Flash. GLM-5.2/5.1 requests auto-route to 5.3; GLM-4.7 routes to 5.3-Flash.
- Multipliers per call: GLM-5.3 = 1x off-peak, 3x peak; GLM-5.3-Flash = 0.4x off-peak, 1.2x peak.
- Peak = Mon-Fri 14:00-18:00 Singapore time (UTC+8) = 06:00-10:00 UTC. Weekends are off-peak all day. Overview page also says off-peak usage is charged at 50% of standard credit rate (the two pages phrase this differently; treat as unreconciled).
- Legacy "Plan V2" (no longer sold to new users) was prompt-based: Lite 80/5h and 400/week, Pro 400/5h and 2,000/week, Max 1,600/5h and 8,000/week, "each prompt estimated to invoke the model 15-20 times". Team seats are token-based (Standard 60M/5h GLM-5.3, Premium 160M/5h).
- Concurrency limits are tied to plan tier (Max > Pro > Lite), dynamically adjusted, higher off-peak. No numbers published.
- The docs do NOT give a credits-per-token or credits-per-call conversion, so the number of SITREP calls per window cannot be computed from docs alone. Overview gives token estimates (e.g. Lite ~48-97M tokens/week GLM-5.3 at 95% cache hit).

## Terms: coding tools only?
YES, restricted. Direct quotes:
- FAQ: "The GLM Coding Plan is strictly limited to use within officially supported tools and products." and "The subscriber shall not use the subscription benefits in any unsupported tools or scenarios."
- Usage policy: "GLM Coding Plan may only be used within officially supported tools and products"; use in unsupported tools "may result in restricted benefits"; violations may trigger rate limiting, account freezing; more than three violations may be banned. Account sharing prohibited.
- FAQ: "API calls outside the plan are not available." Plan quota is only consumed by calls from supported tools.
- Counterpoint: Overview says the plan covers "both coding and office scenarios" and lists agent tools (Claude Code, Codex, OpenCode, Cline, OpenClaw, ZCode, "20+ Agent Tools"). No explicit text mentions custom apps/SDK use either way. A secondhand GitHub issue quotes the policy as forbidding "SDK-based access or other third-party integrations"; I could NOT verify that wording on the policy page (unverified).

## Endpoint and billing, relevant to https://api.z.ai/api/anthropic
- FAQ names https://api.z.ai/api/anthropic as the endpoint for Claude Code and Goose; https://api.z.ai/api/coding/paas/v4 for other supported tools.
- API key management page: general endpoints (api/paas/v4, api/anthropic) vs coding endpoint billing is key-dependent. "If the account has ever had a Coding Plan, calls use plan quota. Calls stop when the plan expires." For never-subscribed accounts, calls use balance/usage bundles. "Changing the endpoint does not change the key's billing type" (new keys).

## Conclusion for SITREP
- A custom news-aggregator app calling api.z.ai/api/anthropic with a Coding Plan key is NOT clearly covered by the plan terms; it is an "unsupported tool/scenario" under a literal reading of the FAQ and usage policy. Risk: throttling, key freezing, benefits restrictions. Not verifiable whether Z.AI enforces this per client (no UA/client check documented).
- Safe path: use a pay-as-you-go API key/balance for the app (general API, billed per token) and keep the Coding Plan key for Claude Code / ccx-glm. Per-token pricing was not retrieved here.
- Unverified: exact per-call credit cost, whether the model IDs glm-5.3/glm-5.3-flash are accepted on a balance-billed key identically (docs list both as plan models).

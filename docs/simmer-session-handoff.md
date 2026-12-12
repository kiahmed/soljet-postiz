# Simmer — session handoff (rebuilt 2026-12-11)

The original session (`simmer-integration-update`, earlier `product-integrations-updates`, id `1e6164bf`,
active 2026-09-07 → 2026-11-05) was removed by Claude Code's 30-day transcript cleanup. This file was
rebuilt from the user's saved prompts, git history and the repo docs. State below is as of the docs and
commits; nothing was re-checked live on GCP on 2026-12-11.

## READ FIRST — do not redo anything
Everything under "Already done" is finished, committed and deployed. Do NOT re-run, re-build, re-deploy,
re-provision or re-migrate any of it. On load: read this file, confirm in one or two lines, then wait for
the user's instruction. No commands, no edits, no posts until asked.

Scope: the Simmer product in repo `soljet-postiz` (work on local `main`, no worktrees). That session also
did some cross-product work, listed below for context only.

## What Simmer is
- Facades · Simmer is an event-driven product. It does not use the daily scheduler. The Simmer engine
  (EdgeLane repo) publishes ticker state-change events to Pub/Sub topic `facades.ticker-events`; Cloud Run
  service `simmer-poster` composes and posts them to LinkedIn and X through Postiz (via the Postiz tunnel
  URL). Cloud Run service `simmer-snap` renders the board image.
- Post moments: `watch_entered` and `ready` (`POST_ON_STATES` in the tier config). Text is deterministic
  (`src/lib/recipes.py::compose_simmer`), no LLM rewrite.
- Code: `bin/simmer_poster.py`, `src/lib/sources/simmer_source.py`, `src/lib/sources/simmer_ledger.py`,
  `src/lib/market_hours.py`, `src/lib/poster_dedupe.py`, `ops/simmer/` (deploy.sh, preflight.sh,
  preflight_tier.py, poster/, snap/, dev/, README.md), `products/facades/simmer_tier.config`,
  `products/facades/simmer_context.md`, `docs/simmer_integration.md`.
- GCP (project `marketresearch-agents`, region `us-central1`): Cloud Run `simmer-poster` and `simmer-snap`;
  topic `facades.ticker-events` with a push subscription and a dead-letter queue; runtime service account
  `facades-poster-sa` (shared by Simmer, Matrix and Reflex on purpose — do not create per-product accounts);
  deployer `market-agent-sa`.
- `.env` keys (names only): `POSTIZ_INTEGRATION_ID_{LINKEDIN,X}_SIMMER`, `POSTIZ_CUSTOMER_ID_SIMMER`,
  `SIMMER_API_BASE`, `SIMMER_API_TOKEN`, `SIMMER_SNAP_URL`, `SIMMER_PUBSUB_SUBSCRIPTION`,
  `SIMMER_DEDUPE_BACKEND`, `SIMMER_POSTER_DEDUPE_DB_URL`.

## Already done (do not repeat)
Simmer:
- 2026-09-08/10 — Onboarded Simmer end to end: tier config, poster, snap service, deploy script, Pub/Sub
  subscription on the real topic, `make simmer-preflight`, X channel (@facades_simmer) and LinkedIn channel
  linked in Postiz, gunicorn logging, double-cashtag fix (`cd9176b` … `dd60aa6`).
- 2026-09-13 — Snap fixed: uses EdgeLane's bearer-authed render endpoint, token newline bug fixed, never
  posts a screenshot of an upstream error page (the bad "no readiness for AMD" post) (`192d2fa`, `8ac56af`,
  `86980cd`). User rule from that incident: use the first ticker on the tracking list, else NVDA — never a
  ticker that is not tracked.
- 2026-09-14 — Market-hours gate (regular US session only). One exception: events carrying
  `off_hours_catalyst=true` post with an automatic disclaimer; that flag is EdgeLane's call (`d8f3c98`).
- 2026-09-17 — Delivered events are never retried; dead-letter queue as backstop. User rule: a failed
  delivery is logged, not retried (`817fd82`).
- 2026-09-19 — Threads are split per channel (`2e5a9cb`).
- 2026-09-30 — Posts are built from EdgeLane's frozen event ledger instead of calling back at fetch time;
  needs `SIMMER_LEDGER_TOKEN` (GCP secret `simmer-ledger-token`, readable by `facades-poster-sa`) (`da639df`).
- 2026-11-03 — Dedupe/gating state moved from Firestore to Supabase schema `poster_dedupe` (role
  `poster_dedupe_rw`), per-product connection secret `poster-dedupe-db-url-simmer`; 26 rows copied
  (`cb5632e`, `f5f76f0`).
- 2026-11-05 — The user told the session to delete the retired Firestore dedupe collections (data already
  in Supabase, no backup wanted) and to discard the one-off script; completion is not recorded, so check
  before assuming. The rule "Firestore is arboryx.ai only" is in `CLAUDE.md` and memory.

Cross-product work that session also did (context only):
- Postiz LinkedIn app re-authorisation with an export of the old tokens (2026-09-07); handle resolver
  pointed at the private Cloud Run resolver; scheduler made flag-driven (local vs GCP) from one config.
- Matrix: integration spec and onboarding (2026-09-13), same gate / no-retry / ledger pattern as Simmer.
  Matrix has its own session (`matrix-integration-updates`).
- Robotics: Phase 1 content-quality build and the graph-insights consumer (2026-09-19/21). Robotics has
  its own session (`robotics porduct integration`).

## Open items
1. Watch the first Simmer posts on the Supabase dedupe store (`docs/open_items.md`, Simmer section).
2. Old Matrix/Simmer dedupe rows still sit in the news-reactor database — harmless; deleting needs the
   owner login.
3. `EdgeLane/docs/simmer_off_hours_catalyst.md` describes an engine-side contract that was not built yet.
4. Answered 2026-12-11 (nothing to do): the Firestore `search-config` collection is used only by
   `catalyst-knowledge-graph` (`src/db.py`, `src/handle_sweep.py`, the handle resolver) — the
   robotics/Arboryx side, not Simmer or Reflex. Nothing in `soljet-postiz` references it.
5. Market-hours gate has no holiday calendar yet.

## Commands
```
make simmer-preflight
make simmer-deploy PART=--poster-only      # also: --sa-only | --snap-only | --pubsub-only | --sub-local
make simmer-event EVENT='{"product":"simmer","symbol":"NVDA","state":"ready","expiry":"YYYY-MM-DD"}' DRY=1
make simmer-poster MODE=draft              # local Pub/Sub pull drain
python bin/social-status.py --tier simmer
```

## How we work (the user's standing rules)
- Very short answers; terse status updates.
- Work on `main`, no new worktrees. After changes, get them reviewed by the `ci-sec-bld-postiz` session and
  fix until it passes.
- Firestore is arboryx.ai only; poster dedupe lives in Supabase `poster_dedupe`. Never give a Cloud Run
  poster an owner database login.
- Never edit other repos (EdgeLane, news-reactor, CKG); only file a ticket in their ticket log, and ask first.
- Do not create new service accounts; reuse `facades-poster-sa` / `market-agent-sa`.
- Creating/deleting GCP secrets and changing database grants are user-run commands — give the exact command.
- Never print secrets.

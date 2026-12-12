# Reflex — session handoff (written 2026-11-03/04 from the Arboryx session; updated 2026-12-11)

The Reflex sessions (`reflex-integration-updates`, ids `2276dde2` 2026-09-30 → 10-01 and `2a938035`
2026-11-03) were removed by Claude Code's 30-day transcript cleanup. The 2026-12-11 additions were rebuilt
from the user's saved prompts and git history; nothing was re-checked live on GCP that day.

## READ FIRST — do not redo anything
Everything under "Already done" and "State at handoff" is finished, committed and deployed. Do NOT re-run,
re-build, re-deploy, re-provision or re-migrate any of it. On load: read this file, confirm in one or two
lines, then wait for the user's instruction. No commands, no edits, no posts until asked.

Scope: ONLY the Reflex product. Repo: `soljet-postiz` (work directly on local `main`; no worktrees).
Not in scope here: Arboryx digest/recap/graph posting, CKG, Matrix, Simmer (they only matter where noted).

## What Reflex is
- A poster that publishes finished "best signal" posts (image + caption + hashtags) written by
  facades-news-reactor, to LinkedIn and X through Postiz. Tier id `reflex`, channels LinkedIn + X.
- Code: `bin/reflex_poster.py`, `src/lib/sources/reflex_posts.py`, `src/lib/poster_dedupe.py`,
  `ops/reflex/` (deploy.sh, preflight.sh, preflight_tier.py, poster/), `docs/reflex_integration.md`.
- GCP (project `marketresearch-agents`, region `us-central1`): Cloud Run service `reflex-poster`;
  Pub/Sub topic `facades.reflex-signal-posts`, push subscription `...postiz` with a dead-letter queue
  `...postiz-dlq`; Cloud Scheduler job `reflex-weekly-recap` (Fridays 16:30 ET); runtime service
  account `facades-poster-sa` (shared by Reflex, Matrix and Simmer — accepted, don't split it).
- `.env` keys: `POSTIZ_INTEGRATION_ID_{LINKEDIN,X}_REFLEX`, `POSTIZ_CUSTOMER_ID_REFLEX`,
  `REFLEX_POSTER_DEDUPE_DB_URL`.

## Data and access (news-reactor Supabase)
- Posts live in `public.best_signal_posts`. The poster reads a row at publish time
  (`select ... for update skip locked`) and flips `posted = true` — the only column it writes.
- Dedupe/gating state lives in the same database, schema `poster_dedupe` (tables `posted`, `markers`,
  `counters`). Reflex rows: 6 posted, 7 counters.
- ONE least-privilege login does both jobs: role `poster_dedupe_rw`. On `poster_dedupe` it can
  select/insert/update (no delete, no DDL). On `best_signal_posts` it can select and update `posted` only,
  with row-level policies. Granted by `ops/dedupe/schema.sql` + `ops/dedupe/reflex_posts_grants.sql`
  (both applied and verified: reads 5 posts, locks a row, flips `posted`, other columns denied).
- The poster NEVER uses the owner login. `REFLEX_SUPABASE_DB_URL` was removed from `.env` and the GCP
  secret `reflex-db-url` is deleted. Owner login is admin-only (applying SQL, migrations); copy
  `SUPABASE_DB_URL` from `facades-news-reactor/.env` if needed again. The migration script
  `ops/dedupe/migrate_from_firestore.py` takes `--product` and `--dsn-env`.
- Cloud Run reads the role's connection string from secret `poster-dedupe-db-url-reflex`
  (env var `REFLEX_POSTER_DEDUPE_DB_URL`). The old shared `poster-dedupe-db-url` is deleted.

## Already done (do not repeat)
- 2026-09-30 — Built Reflex as the third Facades poster: publishes Reflex's finished posts from
  news-reactor's database; Cloud Run `reflex-poster`, Pub/Sub push subscription, `make reflex-*` targets
  (`b1abdae`).
- 2026-09-30 — Promo gating: quality gate on Reflex's recorded `premium.gain_pct`, 1/day + 3/week caps,
  subscribe CTA, weekly scorecard, drought rule (after 3 quiet days the bar drops to 10%) (`810ad4d`,
  `703bab0`, `77070d5`).
- 2026-09-30 — TLS forced on the news-reactor DB connection; fixed "SELECT FOR UPDATE in a read-only
  transaction" (`7de2cd8`, `93b0b65`).
- 2026-09-30 — X only: the first tweet ends with "Sign up link below ↓" when the link is in the reply
  (`ae27abb`).
- 2026-10-01 — Wording rules (the user's, keep them on the poster side): catch-up posts are past tense
  ("On <day>, Reflex read …"); never quote the headline again (it is on the card); never state a seconds or
  minutes count — say "as soon as it hit"; add the hook line and promo tags; when the premium is empty
  (pre-market), show entry and peak prices only. Reflex supplies raw fields, the poster writes the wording
  (`95c4ab8`, `a6df3b0`).
- 2026-11-03 — Dedupe moved from Firestore to Supabase `poster_dedupe`; per-product secret; posts read and
  flipped only through the least-privilege role (`cb5632e`, `f5f76f0`, `caabed5`).

## State at handoff (verified 2026-11-04)
- `reflex-poster-00013-wzl` is ready and serving; `make reflex-preflight` passes (reads 5 posts, 1 unposted).
- Local commits (not pushed — the user pushes): `cb5632e` (dedupe moved Firestore -> Supabase),
  `f5f76f0` (per-product DSN and secrets), `caabed5` (Reflex reads/flips posts only via the role).
  All reviewed by the security reviewer session `ci-sec-bld-postiz`.
- Reflex's LinkedIn channel in Postiz was refreshed in place on 2026-11-03 (the whole LinkedIn app had
  needed a reconnect). Reflex has not posted since, so its next real post is the live test of both
  LinkedIn and the new dedupe store. Watch `reflex-poster` Cloud Run logs and Postiz.

## Open items for this session
1. Confirm the first real Reflex post goes through end to end (Pub/Sub -> poster -> dedupe row -> LinkedIn/X).
2. Friday 16:30 ET weekly recap (`make reflex-recap MODE=draft` to preview) — first run on the new store.
3. Tidy: `products/facades/reflex_tier.config` still has `DATA_SOURCE_1_DB_URL_ENV="REFLEX_SUPABASE_DB_URL"`
   (no code consumes it) and comments mentioning the removed `reflex-db-url`.
4. Before the user pushes: the docs name the EdgeLane project ref / pooler host / role name and the repo
   is public — consider moving those identifiers out of the docs (that's Matrix/Simmer's, but it's the
   same push).

## Commands
```
make reflex-preflight
make reflex-deploy PART=--poster-only        # also: --sa-only | --pubsub-only | --recap-only
make reflex-recap MODE=draft                  # preview the weekly scorecard
```

## How we work (the user's standing rules)
- Short answers; terse status updates.
- Work on `main`, no new worktrees; the user pushes. Before committing code, ask the security reviewer
  session `ci-sec-bld-postiz` (SendMessage, bare name, check it reaches the local session) to review and commit.
- The permission classifier blocks me from creating/deleting GCP secrets and from changing database
  grants/roles — give the user the exact commands to run with `!`.
- Never print secrets. Per-product dedupe URLs only; no shared or owner URLs.

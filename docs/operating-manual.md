# Operating manual — set up, post, and automate a SolutionJet product

**Living document.** This is the canonical guide for adding a product to the
publisher and operating it — by hand from a laptop and on autopilot in the
cloud. Keep it current: when a step changes, edit it here in the same PR.

Related docs (don't duplicate — cross-reference):
- **[daily-posting.md](daily-posting.md)** — the day-to-day human routine, where
  hand-post images/text live, troubleshooting.
- **[simmer_integration.md](simmer_integration.md)** — the first **event-driven** product (Facades ·
  Simmer): no scheduler, Pub/Sub → Cloud Run poster. §5.3 here is the pointer.
- **[matrix_integration.md](matrix_integration.md)** — the second **event-driven**
  product (Facades · Matrix, strategy-grid trading — SPX/NDX only), live as
  of 2026-09-13. Reuses Simmer's two service accounts; its own Pub/Sub topic
  and its own poster/snap containers. §5.3 covers it too.
- **[linkedin-mentions.md](linkedin-mentions.md)** — how @mentions become real
  LinkedIn tags (slug → org URN) and the collision guard.
- **catalyst-knowledge-graph `docs/handle-resolution-spec.md`** — the upstream
  contract that supplies verified handles.

---

## 1. Mental model (read once)

- **One repo, many products.** All the logic — composition, entity selection,
  handles/URN mentions, imagery, scheduling — is **shared code** in `src/lib/`.
  A product adds **config, not code**.
- **Tiers.** A product is a *tier*. Tiers form a parent → branch tree:
  - **Parent tier** (`arboryx`) — the product itself; owns the channels.
  - **Branch tiers** (`arboryx.robotics`) — sub-modules that go deep on one
    sector; inherit the parent's channels and can add their own data source.
  - IDs are dotted: `<product>` and `<product>.<branch>`.
- **Selection is automatic and global.** `composer.primary_entities()` ranks a
  card's entities by relationship `confidence × impact_magnitude` (actor side
  ×1.25) to choose which entities get hashtags/@mentions. It's the same for every
  product — you don't configure it per product; the KG supplies the relationships.
- **Secrets & Postiz IDs never live in configs.** `tier.config` references them
  as `${VAR}`; the real values sit in `.env` (gitignored).

---

## 2. Register a new product tier for SolutionJet

Adding a sibling product to `arboryx` (e.g. a product called `acme`). Five steps.

### 2.1 Create the Postiz side (UI, once)
1. Connect the product's social channels in Postiz (X, LinkedIn, …).
2. Create a **Customer** in Postiz for the product (segmentation is by Customer,
   not Sets).
3. Note the **integration IDs** (one per channel) and the **Customer ID** — you
   need them for `.env` in 2.4.

### 2.2 Create the tier config
```
products/acme.ai/
  tier.config          # the parent tier
  context.md           # voice/brand context the composer reads
  branches/            # optional sub-modules
    <branch>/tier.config
    <branch>/context.md
```
Copy `products/arboryx.ai/tier.config` as a starting point and edit (field
reference in §3). At minimum set: `TIER_ID`, `TIER_NAME`, a `DATA_SOURCE_1_*`,
the channel IDs, `POSTIZ_CUSTOMER_ID`, and `POSTING_PURPOSE`.

> **File-per-product layout** (Facades products — Simmer/Matrix/Torque): instead
> of a directory per tier, several products share `products/facades/` with one
> `<name>_tier.config` + `<name>_context.md` each. The loader supports both; pick
> whichever fits. See `products/facades/simmer_tier.config`.

### 2.3 Register the tier id (the ONE code touch)
`src/lib/config_loader.py` → add to **`_TIER_DIR_BY_ID`** (dir-per-tier) **or**
**`_TIER_FILE_BY_ID`** (file-per-product):
```python
_TIER_DIR_BY_ID = {
    "arboryx": PRODUCTS_ROOT / "arboryx.ai",
    "arboryx.robotics": PRODUCTS_ROOT / "arboryx.ai" / "branches" / "robotics",
    "acme": PRODUCTS_ROOT / "acme.ai",                                  # ← new
    "acme.<branch>": PRODUCTS_ROOT / "acme.ai" / "branches" / "<branch>",  # if any
}
_TIER_FILE_BY_ID = {                                    # file-per-product
    "simmer": (_FACADES_DIR / "simmer_tier.config", _FACADES_DIR),
}
```
`known_tiers()` returns every id from both maps — it's what `make check` and the
status tools enumerate.

### 2.4 Add the secrets/IDs to `.env`
Configs expect these `${VAR}` names (mirror the arboryx pattern):
```
POSTIZ_INTEGRATION_ID_X_ACME=<x integration id>
POSTIZ_INTEGRATION_ID_LINKEDIN_ACME=<linkedin integration id>
POSTIZ_CUSTOMER_ID_ACME=<postiz customer id>
# shared, already present: HANDLE_ENDPOINT_URL (private Cloud Run handle-
#   resolver), GOOGLE_APPLICATION_CREDENTIALS, LINKEDIN_CLIENT_ID/SECRET
```
Then reference them in `tier.config` as `${POSTIZ_INTEGRATION_ID_X_ACME}` etc.

### 2.5 Verify it loads
```bash
make check                                  # shows every registered tier + its channels
make post-preview TIER=acme                 # compose without publishing
```
`make check` listing `acme` with its channels = registered correctly. If a tier
has no live channels it's treated as disabled (skipped, not an error).

> **Branch vs. parent:** a branch inherits channels via
> `CHANNELS_INHERIT_FROM="<parent>"` and can point `DATA_SOURCE_1` at its own KG
> collection. A card id that resolves in both parent and branch posts from the
> **branch only** (richer card + image).

---

## 3. tier.config field reference

Grouped; see a live file for exact syntax. Blank/absent = inherit parent (for
branches) or use the default.

**Identity**
| Field | Meaning |
|---|---|
| `TIER_ID` | the id key in `_TIER_DIR_BY_ID` / `_TIER_FILE_BY_ID` (dotted for a branch) |
| `TIER_NAME` | human label |
| `TIER_PARENT` | parent id (`""` for a product, `<product>` for a branch) |
| `CONTEXT_FILE` | voice/brand file the composer reads (`context.md`) |
| `POSTING_PURPOSE` | free text steering tone/audience |

**Data source(s)** — `DATA_SOURCE_<n>_*`, source `1` is the primary feed
| Type | Use |
|---|---|
| `firestore` | parent findings collection (e.g. `findings`) |
| `firestore_cards` | KG per-card collection (`CKG-<Sector>/catalysts/items`) — the live cards the site serves |
| `cards_json` | a local `cards.json` KG artifact (`_PATH`) |
| `duckdb` | local KG DuckDB (`_PATH`) |
| `firestore_inherited` | reuse the parent's Firestore, filtered (`_INHERIT_FROM`, `_FILTER_CATEGORY`) |
| `simmer_api` | EdgeLane read-only API — event-driven products (Simmer); `_BASE_URL`, `_TOKEN_ENV`. See `docs/simmer_integration.md`. |

Common keys: `_GCP_PROJECT`, `_COLLECTION`, `_AUTH="gcloud_adc"`, `_PATH`.

**Channels**
| Field | Meaning |
|---|---|
| `CHANNEL_X_PRIMARY` / `CHANNEL_LINKEDIN` | `${integration-id}` per channel (parent) |
| `CHANNELS_INHERIT_FROM` | branch: inherit the parent's channels |
| `POSTIZ_CUSTOMER_ID` | `${customer-id}` — Postiz segmentation |

**Links & imagery**
| Field | Meaning |
|---|---|
| `KG_CARD_URL_TEMPLATE` | `https://<sub>/card/{card_id}` — deep link + og:image source |
| `PARENT_URL_TEMPLATE` | parent entry link (`?sector=&entry=&date=`) |
| `PUBLISH_SUBDOMAIN` | the product's site host |
| `IMAGERY_POLICY_X` | `link_card` (platform renders the card) |
| `IMAGERY_POLICY_LINKEDIN` | `attach` (download og image + attach) |
| `LET_PLATFORM_RENDER_LINK_CARD` | parent: let X render the link card |
| `RENDER_GCS_PREFIX` | GCS prefix for rendered card PNGs (default `cards`) — `card_images.has_render()` |
| `RENDER_GCS_GRAPH_PREFIX` | GCS prefix for the entity-subgraph PNG rendered alongside each card (default `graphs`) — `card_images.has_graph()`, same bucket, same freshness guarantee as the card render. See `docs/graph-posters.md`. |
| `KG_GRAPH_URL_TEMPLATE` | `https://<sub>/graph-img/{card_id}.png` — image source for the standalone graph post (`bin/daily.py --kind graph`) |
| `GRAPH_POST_LINKEDIN_ENABLED` / `GRAPH_POST_X_ENABLED` | per-channel kill switch for the graph post ONLY (default `true`; card-post schedule for that channel is untouched). Set to `"false"` to pull a channel without touching the live scheduler job — `bin/daily.py --kind graph` reads this and no-ops that channel. |

**Tagging** (see linkedin-mentions.md)
| Field | Meaning |
|---|---|
| `HANDLE_INJECTION` | `true` = @-mention subject entities |
| `HANDLE_ENDPOINT_URL` | `${…}` private Cloud Run handle-resolver, OIDC-authed via `GOOGLE_APPLICATION_CREDENTIALS`; read from `.env`. Empty = card-embedded handles + `products/_shared/handles.json` only |
| `ENTITY_TAG_MODE` | `prefer_handle` \| `handle_only` \| `cashtag_only` \| `both` |
| `MAX_ENTITY_TAGS` | cap (default 2) |
| `CASHTAGS_ENABLED` | `$TICKER` cashtags (needs a US-listed marker; off by default) |
| `POST_TEXT_SOURCE` | `share` (KG's authored copy) \| `headline` |

**Branch toggles** (parent) — `BRANCH_<NAME>_ENABLED="true|false"`.

---

## 4. Post manually from a local machine

All posting runs through `bin/daily.py` (queue) or `bin/post.py` (one card),
wrapped by make targets. **Preview is the default; nothing publishes without
`--push` / `make post`.**

**`TIER=<id>` is REQUIRED** for `post` / `post-preview` / `regenerate` — a run
always targets one named tier; there is no "all tiers" sweep (`make post` with no
tier is refused). `make check` is the tier-less overview.

**Other knobs (combine freely):** `OLDEST=1` oldest-unposted instead of newest ·
`CHANNEL=linkedin|x` one channel · `KIND=card|graph` the catalyst-card post
(default) or the standalone catalyst-graph post (`docs/graph-posters.md`) —
a DIFFERENT post, own image, own posted-log/content-cache tracking, so
running both kinds for the same tier never double-counts or skips one
because the other already posted.

```bash
# what would post next, one tier
make post-preview TIER=acme
make post-preview TIER=acme OLDEST=1 CHANNEL=linkedin

# actually publish (same knobs)
make post TIER=acme.robotics
make post TIER=acme.robotics OLDEST=1 CHANNEL=linkedin

# the standalone catalyst-graph post instead of the card
make post-preview TIER=acme.robotics KIND=graph
make post TIER=acme.robotics KIND=graph CHANNEL=linkedin

# re-compose from scratch (discard the staged content_cache) then preview
make regenerate TIER=acme
```

**One specific card** (auto-detects the owning tier from the id; branch wins):
```bash
python3 bin/post.py --recipe single --source-id ROB-031226-008
python3 bin/post.py --recipe single --source-id ROB-031226-008 --channel linkedin
python3 bin/post.py --recipe single --source-id ROB-031226-008 --push
```

**Handle → URN cache** (LinkedIn real mentions) — after the KG fixes a slug,
clear the stale row so it re-resolves:
```bash
make social-cache-list  linkedin                 # inspect
make social-cache-clean  linkedin galaxea ai     # drop → re-resolves next post
make social-cache-update linkedin spirit ai      # drop + re-fetch now
```

**When X errors** (no API credit), the run catches it and routes the post to the
manual queue — it never crashes the job:
```bash
make manual-queue        # shows text + image to post by hand
```
See daily-posting.md §"Posting one by hand" for the `--copy`/`--show` helpers.

---

## 5. Run on autopilot (local cron or GCP prod)

The daily poster runs on one of two backends, chosen by `GCP_PROD_SCHEDULER` in
`.env`. One set of `make scheduler-*` targets drives both —
`ops/scheduler/scheduler-ctl.sh` reads the flag and dispatches. Only one backend
runs at a time.

| | **local** — `GCP_PROD_SCHEDULER=disabled` (default) | **prod / GCP** — `GCP_PROD_SCHEDULER=enabled` |
|---|---|---|
| Schedule lives in | generated crontab `ops/scheduler/crontab`, run by supercronic **inside the container** | **GCP Cloud Scheduler** jobs (`postiz-daily-<channel>`) — the timer is in Google's cloud |
| Container | `postiz-scheduler` (supercronic daemon) | `postiz-scheduler-trigger` (HTTP listener, `ops/scheduler/trigger.py`) |
| Compose profile | `scheduler` | `scheduler-gcp` |
| A run is triggered by | supercronic firing `run-daily.sh` off the in-container crontab | Cloud Scheduler POSTing the trigger through the **Cloudflare tunnel** → `run-daily.sh` |
| Also needs | nothing external | `gcloud` auth on the make host; a Cloudflare tunnel ingress route to `http://postiz-scheduler-trigger:8090`; `SCHEDULER_TRIGGER_*` in `.env` |
| Posting logic runs | on this machine | on this machine (Cloud Scheduler is **only** the timer) |

Either way the posting logic — `make post`, docker-exec confirmation, the sqlite
posted-log, KG card PNGs — stays on the machine running the stack. Switching
backends: flip the flag, `make scheduler-down` in the old mode, `make scheduler-up`
in the new one.

```bash
make scheduler-up          # local: gen crontab + `compose --profile scheduler up -d --build scheduler`
                           # GCP:   `compose --profile scheduler-gcp up -d --build scheduler-trigger`
                           #        + ensure Cloudflare route + upsert Cloud Scheduler jobs
make scheduler-run         # fire ONE run now — local: exec run-daily.sh · GCP: gcp-scheduler.sh run
make scheduler-logs        # follow  — local: container logs · GCP: gcp-scheduler.sh logs
make scheduler-restart     # re-apply after editing channels.conf (§5.1)
                           # local: regen crontab + `compose restart scheduler` (container keeps its env —
                           #        a compose/.env change needs `scheduler-down` + `-up`)
                           # GCP:   RECREATES the trigger container (`up -d --build`) + re-ensure route
                           #        + re-upsert jobs — picks up compose/.env changes
make scheduler-down        # local: remove the container
                           # GCP:   ⚠ DELETE the Cloud Scheduler jobs + Cloudflare route, remove the trigger
```

### 5.1 Frequency & volume — `ops/scheduler/channels.conf`

Cadence is **config, not setup arguments**. One file holds it all — one row per
channel (`channel | count | delay | tier | kind | cron`):

```
linkedin | 5 | 60m | arboryx.robotics | card  | 0 6 * * *
x        | 5 | 70m | arboryx.robotics | card  | 30 8 * * *
linkedin | 1 | 90   | arboryx.robotics | graph | 0 12 * * *
x        | 1 | 90   | arboryx.robotics | graph | 30 13 * * *
```

- `count` — cards posted per daily fire (X bills ~$0.20/post: cost dial).
- `delay` — spacing between cards within a run (`90` secs, or `60m`/`2h`).
- `tier`  — **required**; the one tier this row posts. A fire always targets
  exactly one tier — `make post` has no "all tiers" mode and refuses without a
  `TIER=`.
- `kind`  — `card` (default; blank = card, kept for older rows) or `graph`
  (the standalone catalyst-graph post, `docs/graph-posters.md`). A channel can
  have BOTH a card row and a graph row — give the graph row its own cron time,
  never reuse a card row's fire time.
- `cron`  — when the run fires (5-field; TZ = `SCHEDULER_TZ` locally,
  `GCP_SCHEDULER_TZ` on GCP).

To pull a channel from the graph schedule without touching the live scheduler
job, set `GRAPH_POST_<CHANNEL>_ENABLED="false"` in that tier's `tier.config`
(§3) instead of deleting/editing the row here — the row keeps firing, the run
just no-ops for that channel.

The values are *baked into the backend at apply time*, so **edits only take
effect after re-applying**:
- **local** → `make scheduler-restart` regenerates the supercronic crontab
  (`ops/scheduler/crontab` is a generated, gitignored artifact — never edit it).
- **GCP** → `make scheduler-up` (or `-restart`) re-upserts the Cloud Scheduler
  jobs: the row's cron becomes the job's schedule, and count/delay/tier ride in
  the job's JSON payload to the trigger.

A row for a disabled channel is harmless (daily.py finds no integration and
no-ops), so you can pre-list a channel and flip its `*_ENABLED` flag later.

### 5.2 Prod setup on GCP (once)

Cloud Scheduler is only the **timer** — the posting logic stays on the machine
running the stack (it needs docker-exec confirmation, the sqlite posted-log, KG
card PNGs). Each job POSTs the trigger sidecar through the Cloudflare tunnel.

1. In `.env` set `GCP_PROD_SCHEDULER=enabled`, plus `GCP_SCHEDULER_REGION`,
   `GCP_SCHEDULER_TZ`, `SCHEDULER_TRIGGER_URL`, `SCHEDULER_TRIGGER_TOKEN`
   (long random string), `SCHEDULER_TRIGGER_PORT` (see `.env.example`).
2. `gcloud auth login` + `gcloud config set project <project>` on the machine
   you run make from (jobs are created via gcloud; the trigger itself needs no
   gcloud).
3. Cloudflare dashboard → the tunnel → add an ingress rule routing the
   `SCHEDULER_TRIGGER_URL` hostname (e.g. `trigger.arboryx.ai`) →
   `http://postiz-scheduler-trigger:8090`.
4. `make scheduler-up` — starts the trigger sidecar and creates one Cloud
   Scheduler job per channels.conf row (`postiz-daily-linkedin`, `postiz-daily-x`;
   a non-card `kind` row gets a `-<kind>` suffix, e.g. `postiz-daily-linkedin-graph`,
   so existing card jobs are never renamed by adding a graph row).
5. Verify: `make scheduler-run` fires every job now; `make scheduler-logs`
   shows Cloud Scheduler's view; the run itself logs to `data/daily.log`.

Dry-run without spending: `DRY=1 ./gcp-scheduler.sh create` prints the exact
gcloud calls; `SCHEDULER_DRY_RUN=1` makes a fired run echo its resolved
`make post` line instead of posting. Full design: `docs/scheduler.md`.

**What a run needs** (host runs and both scheduler containers alike — already
wired in `docker-compose.yaml`, confirm per environment):
- `GOOGLE_APPLICATION_CREDENTIALS` — a service-account key with Datastore read
  **and `roles/run.invoker`** on the handle-resolver Cloud Run service.
  Identity-mounted into the scheduler containers at its host path (user ADC
  can't run headless).
- `HANDLE_ENDPOINT_URL` — the private Cloud Run handle-resolver
  (`https://handle-resolver-…-uc.a.run.app`). `src/lib/handles.py` mints a
  Google OIDC token from `GOOGLE_APPLICATION_CREDENTIALS` for it; on any
  failure it falls back to card-embedded handles and never blocks a post.
  **Not** set in `docker-compose.yaml` — `load_dotenv()` reads it from the
  mounted `/app/.env`, so host and containers share the one value. (Point it
  at a local `http://…:8084` resolver instead and no token is sent — `http://`
  is treated as trusted/local.)
- Container egress to `*.run.app` and Google's token endpoints.
- The KG repo mounted read-only if a tier reads `duckdb`/`cards` from it.

**A cloud fire does exactly what `make post TIER=<row>` does locally** — for the
one tier named in that `channels.conf` row, a post on the row's channel,
published + confirmed; X failures → manual queue; LinkedIn attaches the card
image and resolves real @mentions.

> **Notifications:** there's no external notifier by design. Postiz's own UI
> surfaces failures, and the manual queue captures anything X couldn't publish.
> You don't need a laptop running.

### 5.3 Event-driven products (no scheduler)

Some products don't drain a daily backlog — they post on an upstream event, so
they have **no `channels.conf` row and no scheduler target**. **Simmer**
(Facades) is the first: its engine publishes ticker state-change events to a
GCP Pub/Sub topic and a dedicated Cloud Run service (`simmer-poster`,
`bin/simmer_poster.py --serve`, a **push** subscriber) consumes them and posts
via the Postiz API — it terminates on Cloud Run, nothing runs on this box.
`POSTING_CADENCE_DAILY="false"` in the tier.config marks such a product;
`make post`/`--check`/`social-status` still see it (`make post TIER=simmer`
works for a manual one-off).

**The end-to-end flow (Simmer, and the mold every Facades product follows):**

```
EdgeLane engine                 GCP                                    Postiz
────────────────                ─────────────────────────              ──────
ticker crosses a gate    ──►  Pub/Sub topic                       
(watch_entered | ready)        facades.ticker-events
                                attrs: product, symbol, state,          
                                expiry, event_id                        
                                       │
                                       │ push, filtered
                                       │ attributes.product="simmer"
                                       ▼
                                simmer-poster (Cloud Run)
                                bin/simmer_poster.py --serve
                                 1. dedupe on event_id (Supabase poster_dedupe; per-product <PRODUCT>_POSTER_DEDUPE_DB_URL, secret poster-dedupe-db-url-<product>)
                                 2. GET /simmer/state/<SYM> (EdgeLane
                                    read-only API) → full card, or a
                                    minimal text-only card if it 404s
                                 3. compose_simmer() → deterministic text
                                       │
                                       │ POST {symbol,expiry,state}
                                       ▼
                                simmer-snap (Cloud Run, headless Chromium)
                                screenshots the live board's
                                [data-snap="card"] crop → PNG
                                       │
                                       │ text + image
                                       ▼
                                simmer-poster ──► Postiz public API   ──►  X
                                (the "tunnel": POST /api/public/v1/         @facades_simmer
                                 upload then /posts, bearer = postiz-        + Simmer LinkedIn
                                 api-key secret)                             page, PUBLISHED
```

Nothing here runs on this box — the whole chain lives on Cloud Run. A
transition fires, and within seconds both channels have the post with the
board snapshot and a deep link back to `simmer.facades.trade/?symbol=<SYM>`.

Locally you validate with a **pull** subscription instead: `make simmer-sub-local`
then `make simmer-poster MODE=draft SUB=simmer-poster-sub-local`. The poster
enriches each event from the read-only API when it can and otherwise posts a
minimal text-only version from the event attributes — it never drops a
state-change. Full picture, GCP provisioning (`ops/simmer/deploy.sh`), and the
local e2e: **`docs/simmer_integration.md`**.

**Matrix (Facades)** follows the identical mold — its own topic
(`facades.matrix-events`), its own `matrix-poster`/`matrix-snap` containers
(`ops/matrix/deploy.sh`, forked from Simmer's, not a `--product` flag on it)
— with three differences: 7 states instead of 2 (all live —
`docs/matrix_integration.md` §Post moments), 5 named snap views instead of 1
fixed crop, and a per-state min-gap floor (`MATRIX_MIN_GAP_HOURS_<STATE>` in
`matrix_tier.config`) as a safety net on top of the engine's own significance
gating. Matrix currently covers **SPX and NDX only**, not arbitrary tickers.

#### Day-2 ops — Simmer (same pattern for Matrix/Torque, swap the name)

```bash
# health check — GCP + .env wiring, green OK / red FAIL per dependency
make simmer-preflight

# what's deployed: the two Cloud Run services + the two subscriptions
gcloud run services list --project marketresearch-agents --region us-central1 \
  --filter="metadata.name~simmer" --format="table(metadata.name,status.url,status.latestReadyRevisionName)"
gcloud pubsub subscriptions list --project marketresearch-agents \
  --filter="name~simmer" --format="table(name,pushConfig.pushEndpoint)"
# (no Cloud Functions, no Scheduler jobs for an event-driven product — it's
# push-only, so both those lists come back empty for `simmer`)

# tail the poster's app logs (structured JSON: serve_start, processed, posted,
# enrich_minimal) — needs PYTHONUNBUFFERED=1 + gunicorn --capture-output,
# both already set in ops/simmer/poster/Dockerfile
gcloud logging read 'resource.type=cloud_run_revision AND
  resource.labels.service_name=simmer-poster' --project marketresearch-agents \
  --limit 50 --format=json

# check a specific post's outcome straight from the Postiz DB (state should be
# PUBLISHED with an empty error column; ERROR + the error text tells you why
# a channel rejected it — e.g. X's one-cashtag-per-post rule)
docker exec postiz-postgres psql -U postiz-user -d postiz-db-local -c \
  "select id, \"integrationId\", state, error, left(content,120) from \"Post\" where id='<post_id>';"

# redeploy just the poster after a tier.config / code change (fast — no need
# to touch simmer-snap or the subscription)
make simmer-deploy PART=--poster-only

# fire one real event end-to-end from EdgeLane and watch it land
docker exec edgelane-backend python /srv/tools/simmer_fire_event.py --state ready --symbol <SYM>

# local pull-test subscription: create it, drain it, or tear it down
make simmer-deploy PART=--sub-local          # create simmer-poster-sub-local
make simmer-poster MODE=draft SUB=simmer-poster-sub-local
gcloud pubsub subscriptions delete simmer-poster-sub-local --project marketresearch-agents
```

**Why `facades-poster-sa` needs no project-wide Pub/Sub role:** the live
subscription is a **push** subscription (`pushConfig.oidcToken.serviceAccountEmail
= facades-poster-sa`) — Pub/Sub's own service agent mints the OIDC token and
calls the Cloud Run URL directly, gated only by `run.invoker` on the target
service. `pubsub.subscriber` only matters for a **pull** subscriber, which is
what the local `*-poster-sub-local` path uses, run with your own gcloud
credentials, not the runtime SA.

---

## 6. Verify & heal

```bash
make check         # poller health + each tier's channels (the poster's own view)
make heal-check    # Temporal↔worker health only, exit 1 if unhealthy
make heal          # re-register broken pollers (fixes "stuck in QUEUE" posts)
make status        # docker + app/DB/Temporal health
```
If posts publish to Postiz but never leave `QUEUE`, the Temporal worker pollers
died — `make heal`. This is the historical #1 failure mode.

---

## 7. New-product checklist (copy per product)

- [ ] Postiz: channels connected, Customer created, IDs noted
- [ ] `products/<name>.ai/tier.config` **or** `products/facades/<name>_tier.config` (+ context, optional `branches/`)
- [ ] `_TIER_DIR_BY_ID` **or** `_TIER_FILE_BY_ID` entry in `src/lib/config_loader.py`
- [ ] `.env`: integration IDs + customer ID
- [ ] `make check` lists the tier with its channels
- [ ] `make post-preview TIER=<name>` composes cleanly (text, image, tags)
- [ ] one real `make post TIER=<name>` verified in Postiz
- [ ] **daily-cadence product:** add a `channels.conf` row (with the `tier`
      column) and `make scheduler-run` picks it up
- [ ] **event-driven product** (§5.3): `POSTING_CADENCE_DAILY="false"`, deploy
      its poster/subscription — no `channels.conf` row

---

## Living document — keep this current
Update this file in the same PR whenever you: add a tier field, change a make
target, alter the scheduler wiring, or onboard a product with a new wrinkle. If
a step here is wrong, fixing the doc IS part of the task.

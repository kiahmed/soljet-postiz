# Platform — how soljet-postiz itself works

The poster's own operation and development: operating manual, daily posting, scheduler, LinkedIn mentions, Reddit, machine migration and account auth. Product-specific material is in `robotics.md`, `reflex_integration.md`, `matrix_integration.md`, `simmer_integration.md`; open items in `open_items.md`.

Merged 2026-12-02 from separate docs (history is in git). Sections:

- Operating manual — set up, post, and automate a SolutionJet product  (`operating-manual.md`)
- Daily posting — operator's manual  (`daily-posting.md`)
- Daily posting scheduler  (`scheduler.md`)
- LinkedIn @mentions — how a real tag gets made  (`linkedin-mentions.md`)
- Reddit posting strategy  (`reddit_posting_strategy.md`)
- Moving the stack to another machine (migration.txt)  (`migration.txt`)
- Account auth via the shared LinkedIn app (accounts_app_auth.txt)  (`accounts_app_auth.txt`)

---

## Operating manual — set up, post, and automate a SolutionJet product

_Source: `docs/operating-manual.md`_
**Living document.** This is the canonical guide for adding a product to the
publisher and operating it — by hand from a laptop and on autopilot in the
cloud. Keep it current: when a step changes, edit it here in the same PR.

Related docs (don't duplicate — cross-reference):
- **[platform.md](platform.md)** — the day-to-day human routine, where
  hand-post images/text live, troubleshooting.
- **[simmer_integration.md](simmer_integration.md)** — the first **event-driven** product (Facades ·
  Simmer): no scheduler, Pub/Sub → Cloud Run poster. §5.3 here is the pointer.
- **[matrix_integration.md](matrix_integration.md)** — the second **event-driven**
  product (Facades · Matrix, strategy-grid trading — SPX/NDX only), live as
  of 2026-09-13. Reuses Simmer's two service accounts; its own Pub/Sub topic
  and its own poster/snap containers. §5.3 covers it too.
- **[platform.md](platform.md)** — how @mentions become real
  LinkedIn tags (slug → org URN) and the collision guard.
- **catalyst-knowledge-graph `docs/handle-resolution-spec.md`** — the upstream
  contract that supplies verified handles.

---

### 1. Mental model (read once)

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

### 2. Register a new product tier for SolutionJet

Adding a sibling product to `arboryx` (e.g. a product called `acme`). Five steps.

#### 2.1 Create the Postiz side (UI, once)
1. Connect the product's social channels in Postiz (X, LinkedIn, …).
2. Create a **Customer** in Postiz for the product (segmentation is by Customer,
   not Sets).
3. Note the **integration IDs** (one per channel) and the **Customer ID** — you
   need them for `.env` in 2.4.

#### 2.2 Create the tier config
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

#### 2.3 Register the tier id (the ONE code touch)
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

#### 2.4 Add the secrets/IDs to `.env`
Configs expect these `${VAR}` names (mirror the arboryx pattern):
```
POSTIZ_INTEGRATION_ID_X_ACME=<x integration id>
POSTIZ_INTEGRATION_ID_LINKEDIN_ACME=<linkedin integration id>
POSTIZ_CUSTOMER_ID_ACME=<postiz customer id>
# shared, already present: HANDLE_ENDPOINT_URL (private Cloud Run handle-
#   resolver), GOOGLE_APPLICATION_CREDENTIALS, LINKEDIN_CLIENT_ID/SECRET
```
Then reference them in `tier.config` as `${POSTIZ_INTEGRATION_ID_X_ACME}` etc.

#### 2.5 Verify it loads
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

### 3. tier.config field reference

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
| `RENDER_GCS_GRAPH_PREFIX` | GCS prefix for the entity-subgraph PNG rendered alongside each card (default `graphs`) — `card_images.has_graph()`, same bucket, same freshness guarantee as the card render. See `docs/robotics.md`. |
| `KG_GRAPH_URL_TEMPLATE` | `https://<sub>/graph-img/{card_id}.png` — image source for the standalone graph post (`bin/daily.py --kind graph`) |
| `GRAPH_POST_LINKEDIN_ENABLED` / `GRAPH_POST_X_ENABLED` | per-channel kill switch for the graph post ONLY (default `true`; card-post schedule for that channel is untouched). Set to `"false"` to pull a channel without touching the live scheduler job — `bin/daily.py --kind graph` reads this and no-ops that channel. |

**Tagging** (see platform.md)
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

### 4. Post manually from a local machine

All posting runs through `bin/daily.py` (queue) or `bin/post.py` (one card),
wrapped by make targets. **Preview is the default; nothing publishes without
`--push` / `make post`.**

**`TIER=<id>` is REQUIRED** for `post` / `post-preview` / `regenerate` — a run
always targets one named tier; there is no "all tiers" sweep (`make post` with no
tier is refused). `make check` is the tier-less overview.

**Other knobs (combine freely):** `OLDEST=1` oldest-unposted instead of newest ·
`CHANNEL=linkedin|x` one channel · `KIND=card|graph` the catalyst-card post
(default) or the standalone catalyst-graph post (`docs/robotics.md`) —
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
See platform.md §"Posting one by hand" for the `--copy`/`--show` helpers.

---

### 5. Run on autopilot (local cron or GCP prod)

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

#### 5.1 Frequency & volume — `ops/scheduler/channels.conf`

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
  (the standalone catalyst-graph post, `docs/robotics.md`). A channel can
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

#### 5.2 Prod setup on GCP (once)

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
`make post` line instead of posting. Full design: `docs/platform.md`.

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

#### 5.3 Event-driven products (no scheduler)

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

##### Day-2 ops — Simmer (same pattern for Matrix/Torque, swap the name)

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

### 6. Verify & heal

```bash
make check         # poller health + each tier's channels (the poster's own view)
make heal-check    # Temporal↔worker health only, exit 1 if unhealthy
make heal          # re-register broken pollers (fixes "stuck in QUEUE" posts)
make status        # docker + app/DB/Temporal health
```
If posts publish to Postiz but never leave `QUEUE`, the Temporal worker pollers
died — `make heal`. This is the historical #1 failure mode.

---

### 7. New-product checklist (copy per product)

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

### Living document — keep this current
Update this file in the same PR whenever you: add a tier field, change a make
target, alter the scheduler wiring, or onboard a product with a new wrinkle. If
a step here is wrong, fixing the doc IS part of the task.

---

## Daily posting — operator's manual

_Source: `docs/daily-posting.md`_
How the daily social posts happen, how to check them, and what to do when a
post needs posting by hand. Written so someone new can run this cold.

---

### What runs

One script, on a timer: **`bin/daily.py --push`** (via `make post`). No Claude,
no always-on agent — just a cron job firing once a day. Recommended host is a
small Docker container in this same stack (see [Scheduling it](#scheduling-it));
Windows Task Scheduler / WSL cron also work.

Each run, for every **enabled tier** (a product or an enabled branch):

1. Picks the **newest unposted** item from that tier's primary feed
   (arboryx → Firestore findings; arboryx.robotics → robotics cards).
2. Composes the post text + image (same pipeline as `bin/post.py`).
3. Publishes to **each channel separately** (X and LinkedIn).
4. **Waits and confirms** each post reached `PUBLISHED` — never fire-and-forget.

A tier with nothing new is skipped. An item already posted is never reposted
(tracked in `data/posted_log.sqlite`).

> "Enabled" = the tier's channels resolve to at least one integration id.
> LinkedIn is gated by `LINKEDIN_ENABLED` in `.env`; branches are gated by
> `BRANCH_<NAME>_ENABLED` in the parent's `tier.config`.

---

### What's automatic vs. what needs you

- **LinkedIn** publishes automatically. Nothing to do.
- **X** currently fails (dev-app API credits are depleted). When that happens
  the job **catches it, keeps going, and never crashes** — the post is queued
  for you to post by hand, and that ONE card+channel won't be auto-retried
  again (see "Delivery & error handling" below). **When you top up X credits,
  new cards just work again — no code change, no toggle.**

So day to day you do nothing. You only step in for the X (or any failed) posts.

---

### Where to find posts you must post by hand

Two places, both passive — check whenever you drop in, not on a daily leash:

1. **Postiz UI** — a failed post shows on its day, flagged as errored.
   `https://dev.arboryx.ai` (or `http://localhost:4007`).
2. **`data/manual-post-queue.md`** — the job appends a block per failed post:

   ```
   ## 2026-07-03 15:52 UTC — arboryx — X
   Reason: Publish failed: ... — for X this is usually depleted API credits.
   Image: `assets/banner-x.jpg`      ← the picture to attach (or "(none)")
   Text:  ```<the exact post text>```
   ```

   Copy the **Text**, attach the **Image** if one is listed, post it on the
   platform, then delete that block from the file.

---

### Delivery & error handling — one attempt per (card, channel), then it stops

A channel that REJECTS (Postiz's API call itself failed) or ERRORs (queued
but Postiz couldn't publish it — for X this is almost always depleted API
credits) is logged to the manual queue **once** and then never auto-retried
for that specific card again — the picker won't reselect it on a later fire.
Same rationale, and the same fix, as the simmer/matrix posters
(`docs/matrix_integration.md` / `docs/simmer_integration.md` §"Delivery &
error handling"): retrying a provider-side rejection like depleted credits
doesn't fix it, it just re-fails on a schedule. Before this, a card could
fail the SAME way on every single fire all day (this happened to
`ROB-082226-004` on X: four fires, four identical "Unknown Error"s, same
card each time).

- Tracked in `data/posted_log.sqlite`'s `failed` table — separate from the
  `posted` table, so `bin/post-status.py` / `bin/posted-log.py` still show
  the card as unpublished (it is), just no longer eligible for automatic
  retry on that channel.
- **Other channels for the same card are unaffected** — an X failure doesn't
  stop LinkedIn from being tried (or vice versa); each channel gets its own
  one attempt.
- **A 429 / rate-limit response is NOT treated as a card failure** — that's
  Postiz's own throughput cap, not something wrong with this card, so it
  stays eligible and the whole batch backs off instead (existing throttle
  handling, unchanged).
- **Manual recovery**, once the underlying issue is fixed (e.g. X credits
  topped up): `python3 bin/post.py --recipe single --tier <tier> --source-id
  <ID> --push --force` posts it directly, bypassing the picker entirely. To
  make the picker consider it again automatically instead, clear the mark
  from a Python shell: `from src.lib.posted_log import clear_failed;
  clear_failed("<tier>", "<ID>", "X")` (drop the channel arg to clear every
  channel for that card).

---

### The daily routine (for a human)

Normally you do **nothing** — it runs itself. When you feel like checking in:

1. `python3 bin/daily.py --check` — confirms workers are polling and shows each
   tier's channels. If it says workers are NOT polling, see Troubleshooting.
2. Open `data/manual-post-queue.md`. For each block: paste the text + attach the
   image on the platform (X, etc.), then delete the block.
3. Glance at the Postiz UI calendar for any red/errored posts (same items).

That's it.

#### Posting one by hand, the easy way

For any manual post, this renders it and helps you paste:

```bash
python3 bin/post.py --recipe single --tier arboryx --source-id <ID> --copy --show
# --copy → text on your clipboard   --show → image opens in the viewer
```

Then paste into the platform and attach.

---

### Staged content — preview equals post

The poster **generates once and reuses**. The first time it builds a post (a
`make post-preview`, or the first `make post`), it stages the exact text + image
to `data/content_cache/<tier>/<source_id>.json`. Every later run for that item
**reuses** the staged file instead of re-composing — so what you preview is
exactly what publishes, and the LLM never quietly rewrites it on the real run.

- **Review / edit before it goes out:** open the JSON and edit `parts` (the post
  text) or `media_paths`. The push publishes what's in the file, verbatim.
- **Force a fresh compose:** `bin/daily.py --regenerate` (or delete the file).
- **Images:** already cached separately in `data/imagery_cache/` (hashed, with an
  exists-check), so they're never regenerated either. Note: robotics/parent posts
  that carry a deep link attach **no** image on purpose — X/LinkedIn render the
  destination's link card.

Workflow: `make post-preview` → eyeball (or tweak the JSON) → `make post` posts
the identical content.

### Troubleshooting

**Posts stuck / nothing publishing.** Almost always the Temporal workers have
silently stopped polling (the app looks "up" but publishes nothing — this is
what blocked LinkedIn historically). One command diagnoses and fixes it:

```bash
make heal          # checks Temporal + workers; restarts only what's broken
make heal-check    # report only, no restart (exit 1 if unhealthy)
```

`make heal` restarts temporal and/or postiz to re-register the workers and waits
until they poll again. The docker scheduler runs it automatically before every
daily run, so this is mostly a manual escape hatch.

`daily.py` also detects this itself: a post stuck in `QUEUE` past the timeout is left
**unposted** (so the next run retries it) and written to the manual queue with a
"restart postiz" note. Definitive failures (like X out of credits) are *not*
retried — retrying wouldn't help — they just go to the manual queue.

**X posts always fail.** Expected until the dev app has credits. Top up at
`developer.x.com`; no config change needed afterward.

**Where the real ids/keys live.** `.env` (gitignored). Never commit it.

---

### Scheduling it

Preview first (never publishes): `make post-preview`. Go live: `make post`.

#### Option 1 — Docker scheduler (recommended)

A small container (`postiz-scheduler`) runs the daily job on a cron **inside the
same Docker stack** you already keep up for Postiz. It heals connectivity, then
publishes — no host cron, no open terminal needed.

```bash
make scheduler-up        # build + start it (opt-in `scheduler` compose profile)
make scheduler-logs      # watch it
make scheduler-run       # fire one run right now (test)
make scheduler-down      # stop it
```

- **Schedule:** edit `ops/scheduler/crontab` (default `0 6 * * *` = 06:00), then
  `make scheduler-restart`. Times use `SCHEDULER_TZ` (default `Etc/GMT+5` =
  fixed EST/UTC-5, no DST); override in `.env` for another zone.
- **What each run does:** `ops/scheduler/run-daily.sh` → `make heal` then
  `make post`, logged to `data/daily.log`.
- **How it reaches the stack:** the container mounts the repo (`.:/app`), the
  docker socket (to exec the other containers), your gcloud ADC read-only, and
  the sibling `catalyst-knowledge-graph` repo (robotics branch's `cards.json`).
  It needs no secrets of its own — it reads the same `.env`.
- **Survives reboots** *if Docker itself auto-starts* — set Docker Desktop to
  "Start on login." Then after a reboot the whole stack + scheduler come back
  (`restart: unless-stopped`). If Docker isn't running, nothing runs.

**Firestore credentials — required for the parent (arboryx) tier.** The parent
tier reads findings from Firestore, which needs a **service-account** key for
headless use. (A user ADC from `gcloud auth application-default login` does NOT
work unattended — Google forces periodic reauth: `503 Reauthentication is
needed`. Fine when you run `make post` yourself on the host, not in the container.)

**If `GOOGLE_APPLICATION_CREDENTIALS` is already set in your shell** to an SA key
with Firestore read (`roles/datastore.viewer`) — it is on this box — **nothing
to configure.** The scheduler reads that variable and identity-mounts the key at
the same path inside the container automatically. Verified: the parent tier
composes from Firestore headless.

If you ever need to set one up fresh: create an SA with `roles/datastore.viewer`
in the `GCP_PROJECT` project, download its JSON key anywhere on the host, and
`export GOOGLE_APPLICATION_CREDENTIALS=/path/to/key.json` before
`make scheduler-up`.

#### Option 2 — Windows Task Scheduler (host-side, no extra container)

Survives reboots, runs headless. Basic Task, daily, action:

```
wsl.exe -e bash -lc "cd /mnt/c/soljet_dev/ai_stack_development/soljet-postiz && make heal && make post >> data/daily.log 2>&1"
```

#### Option 3 — WSL cron (only fires while WSL is running)

```cron
30 14 * * *  cd /mnt/c/soljet_dev/ai_stack_development/soljet-postiz && make heal && make post >> data/daily.log 2>&1
```

All three append to `data/daily.log`. The job exits non-zero only when something
is stuck (needs a human), so that's the line to grep in the log.

---

### Make targets

Everything runs through `make` (run `make` alone for the full list):

| Target | What it does |
| --- | --- |
| **Stack** | |
| `make deploy` / `make update` | Start / update the whole Postiz stack |
| `make status` / `make ps` | Health checks / container list |
| `make down` | Stop containers (volumes preserved) |
| `make clean` \| `clean-stopped` \| `clean-deep` | Reclaim docker disk |
| **Connectivity** | |
| `make heal` | Check Temporal + workers, restart only what's broken |
| `make heal-check` | Report health only (no restart) |
| **Posting** | |
| `make check` | Worker pollers + each tier's channels |
| `make post-preview` | Compose today's posts, **no publish** |
| `make post` | Publish today's posts (the daily run) |
| `make manual-queue` | Show posts awaiting a hand-post |
| **Scheduler** | |
| `make scheduler-up` \| `-down` \| `-restart` \| `-logs` | Manage the cron container |
| `make scheduler-run` | Fire one daily run now (test) |

`bin/daily.py` flags (what `make post*` wraps): `--push` publish · `--tier <id>`
**required** for any post/preview/regenerate — there is no "all tiers" mode;
`--check` is the tier-less overview · `--since 30d` narrow the lookback (default
is ~all history; the posted-log prevents repeats, so a backlog drips one/day) ·
`--regenerate` re-compose even if staged content exists.

---

## Daily posting scheduler

_Source: `docs/scheduler.md`_
The daily poster runs on a schedule via one of two interchangeable backends,
chosen by `GCP_PROD_SCHEDULER` in `.env`:

| flag | backend | what runs the timer | what runs the posting |
|------|---------|---------------------|-----------------------|
| `disabled` (default) | **local** | supercronic in the `postiz-scheduler` container | same container |
| `enabled` | **GCP** | GCP Cloud Scheduler (one job per channel) | the `postiz-scheduler-trigger` sidecar, on the host where the stack lives |

Both backends read the **same** schedule: `ops/scheduler/channels.conf`. Both call
the **same** `ops/scheduler/run-daily.sh <channel> <count> <delay> <tier>`, which
runs `make heal` then `make post READY=1 OLDEST=1 …`. Nothing about the posting
logic differs between local and prod.

The same make targets drive either backend:

```
make scheduler-up       # start (local container, or GCP jobs + trigger sidecar)
make scheduler-down      # stop / remove
make scheduler-restart   # reload schedule from channels.conf
make scheduler-logs      # follow logs
make scheduler-run       # fire one run now (test)
```

### The schedule — `ops/scheduler/channels.conf`

One row per channel = one scheduler entry (`channel | count | delay | tier | cron`).
This is the cron translation of the two manual commands, and the only file to
edit to change cadence:

```
linkedin | 5 | 60m | arboryx.robotics | 0 6 * * *
x        | 5 | 70m | arboryx.robotics | 30 8 * * *
```

`delay` accepts `90` (seconds) or `60m` / `2h`. A row for a *disabled* channel is
harmless — `daily.py --channel <c>` finds no integration and no-ops — so you can
pre-list a channel and just flip its `*_ENABLED` flag later. Edit the file, then
`make scheduler-restart` (local) regenerates the crontab; `make scheduler-up`
(GCP) re-upserts the Cloud Scheduler jobs.

### Why GCP mode needs a trigger sidecar (not "inline")

GCP Cloud Scheduler can only make an HTTP call — it has no runtime for what
`daily.py` actually needs: `docker exec` into `postiz-postgres`/`temporal-admin-tools`
to confirm each post, the local `posted_log.sqlite` dedup DB, the KG card PNGs,
and Firestore ADC. So Cloud Scheduler is **only the timer**. Each job POSTs the
`postiz-scheduler-trigger` sidecar (through the Cloudflare tunnel); the sidecar
runs `run-daily.sh` on the host where the stack + data live. A real run can take
hours (60m between cards), so the trigger returns `202` immediately and runs the
job detached — never blocking the HTTP call past Cloud Scheduler's deadline.

```
GCP Cloud Scheduler  ──HTTPS POST /run──▶  CF tunnel  ──▶  scheduler-trigger  ──▶  run-daily.sh
  (one job per channel,                    (dashboard        (validates token +      (make heal;
   fires on cron)                           ingress rule)     channel whitelist)       make post …)
```

### Enabling GCP mode (manual prod steps)

These require live credentials and are not run by CI. Add to `.env`:

```
GCP_PROD_SCHEDULER=enabled
GCP_PROJECT=your-gcp-project-id        # already set (Firestore)
GCP_SCHEDULER_REGION=us-central1
GCP_SCHEDULER_TZ=Etc/UTC
SCHEDULER_TRIGGER_URL=https://trigger.arboryx.ai/run
SCHEDULER_TRIGGER_TOKEN=<a long random string>
SCHEDULER_TRIGGER_PORT=8090
```

Then, once:
1. `gcloud auth login` (and set the project) so `gcp-scheduler.sh` can create jobs.
2. `make scheduler-up` — in gcp mode this now, in order:
   a. builds/starts the trigger sidecar,
   b. **auto-provisions the Cloudflare route** (`ops/scheduler/cf-provision.sh ensure`):
      creates the DNS `CNAME trigger.arboryx.ai → <tunnel>.cfargotunnel.com` (proxied)
      and the tunnel ingress rule → `http://postiz-scheduler-trigger:8090`, via the
      Cloudflare API token in `auth/cloudflare.yaml`. Idempotent; preserves other
      ingress rules. Skip with `SKIP_CF_PROVISION=1` to manage the hostname by hand.
   c. upserts one Cloud Scheduler job per channel.
   `make scheduler-down` reverses (b) and removes the sidecar + jobs.

The old manual Cloudflare-dashboard ingress step is no longer needed — step (b)
does it. The tunnel is token-managed (no repo ingress file), so provisioning goes
through the CF API; the sidecar is on `postiz-network`, reachable by `cloudflared`.

Verify without spending / mutating:
- `make scheduler-up DRY=1` prints the whole sequence, runs nothing.
- `DRY=1 ./ops/scheduler/cf-provision.sh ensure` reads current CF state and prints
  the writes it *would* make; `./ops/scheduler/cf-provision.sh verify` is read-only
  (token active? DNS + ingress present?).
- `DRY=1 ./gcp-scheduler.sh create` prints the exact `gcloud` calls;
  `SCHEDULER_DRY_RUN=1` makes the trigger echo the resolved `make post` line.

### Security

- The trigger rejects any `/run` without the exact bearer `SCHEDULER_TRIGGER_TOKEN`
  (constant-time compare) and only executes a channel present in `channels.conf`
  (no arbitrary channel string reaches the shell). `count`/`delay`/`tier` are
  format-validated.
- The trigger port is `expose`d to the compose network only — not published to
  the host. Public reach is solely via the authenticated CF tunnel ingress rule.

---

## LinkedIn @mentions — how a real tag gets made

_Source: `docs/linkedin-mentions.md`_
**Problem.** LinkedIn's post API renders a *real* mention (links the account,
notifies it, counts as a tag) only when the post text carries the exact token

```
@[Display Name](urn:li:organization:<numeric-id>)
```

A bare `@spiritai-robotics` is **dead text** — LinkedIn shows it literally and
tags nobody. (Postiz's LinkedIn provider `fixText()` matches exactly that token
and escapes everything else.) X is unaffected: its `@handle` works as-is.

**Division of labour.**

| Step | Who | Why |
|---|---|---|
| entity → verified vanity **slug** (e.g. `@spiritai-robotics`, *not* `@spirit-ai`) | **KG** (catalyst-knowledge-graph) | needs graph/sector context to pick the right company among same-named orgs — impossible at post time |
| slug → **organization URN** (`urn:li:organization:111476012`) + official name | **here** (`src/lib/linkedin_urn.py`) | authenticated LinkedIn API call, deterministic, cacheable — nothing to reason about |

The KG stores only the slug; the LinkedIn URL is derivable
(`linkedin.com/company/<slug>`), so it is not stored separately.

### What our side does

`channel_dispatch.entity_tags`, for the **LinkedIn** channel only, passes the
resolved slug through `linkedin_urn.to_mention()`:

1. `to_mention("@spiritai-robotics")` strips the `@`, calls LinkedIn's
   vanityName finder
   `GET /rest/organizations?q=vanityName&vanityName=<slug>`
   → `{id, localizedName}`.
2. Emits `@[Spirit AI](urn:li:organization:111476012)` (display name = the org's
   official `localizedName`, not our slug).
3. **Fail closed:** any miss (wrong/stale slug, throttle, no token) → returns
   `None` → the tag is dropped. Never a broken or dead mention.

Results cache to `data/linkedin_urn_cache.json` (positive forever — org ids are
stable; negative for 3 days so a corrected slug re-resolves). X keeps the plain
`@handle` — the two channels' text already diverges via `channel_parts`.

### Collision guard (wrong same-named org)

The fail-closed miss above can't catch a slug that resolves to the **wrong**
same-named org — KG once stored `foundation-group-inc` (a 501(c)(3) tax-services
firm) for a humanoid-robotics "Foundation." It resolved fine; it was just the
wrong company. So for **collision-prone** entity names we verify the resolved org
against the card before tagging:

- **Trigger (`_collision_prone`)** — only single bare **common-word** names
  (`Foundation`, `Figure`, `Bolt`, `Tesla`, `Siemens`). Multi-word names
  (`Boston Dynamics`), acronyms/all-caps (`NVIDIA`, `UBTECH`), and names with
  digits are distinctive enough to trust and skip the check entirely.
- **Check (`_context_confidence`)** — deterministic, no LLM, no extra API (reuses
  the `description` the finder already returns). Counts distinctive domain terms
  shared between the org's name+description and the card context (headline +
  entities + relationship verbs), **excluding the entity's own name** (a common
  word matches itself). ≥1 shared term → confident (0.9).
- **Zero overlap is not enough to drop.** A legit brand's About-text often uses
  different words than a specific card (Tesla's EV blurb vs an "Optimus humanoid"
  headline). With zero overlap we drop **only** if the org blurb carries an
  off-domain marker (`_OFF_DOMAIN`: nonprofit / 501(c)(3) / tax / legal / realty /
  staffing / restaurant / …) → 0.30. Otherwise keep at 0.75.
- **Threshold 0.7.** Below → drop the tag (logged to stderr with the reason);
  the rest of the post is unaffected. Better a missing tag than a wrong one.

Net effect: `Foundation → foundation-group-inc` (nonprofit) is dropped; `Tesla`,
`Siemens`, `Boston Dynamics`, `D-Robotics` are all kept. The guard only fires on
the clear-cut off-domain mismatch — the class KG's context re-audit can't always
catch, since a wrong slug still "resolves."

### The token

The finder needs the LinkedIn app token. We read the **live** token from Postiz's
own Postgres each run (Postiz owns the OAuth refresh, so it's always current):

```
select token from "Integration" where "providerIdentifier"='linkedin-page'
```

Override for headless/other setups via env (checked first):
`LINKEDIN_ACCESS_TOKEN`, or point the DB read elsewhere with
`POSTIZ_PG_CONTAINER` / `POSTIZ_PG_USER` / `POSTIZ_PG_DB` / `LINKEDIN_PROVIDER_ID`.

**Scope check (done):** the app token carries `rw_organization_admin`, and that
scope's vanityName finder resolves *arbitrary* third-party orgs (not just ones we
administer) — verified live against `spiritai-robotics` / `yfcapital`. No
`r_organization_lookup` / Community-Management product access is required.

### Config

Same gates as before, per tier.config: `HANDLE_INJECTION="true"` turns the whole
thing on; `MAX_ENTITY_TAGS`, `ENTITY_TAG_MODE` unchanged. The URN step is
automatic for the LinkedIn channel whenever handle injection is on — no new flag.

---

## Reddit posting strategy

_Source: `docs/reddit_posting_strategy.md`_
**Date:** 2026-10-07. **Status:** proposal — nothing posts to Reddit yet. The
Devvit app is live on r/arboryx_ai and r/facades_trade_tools (`make
reddit-deploy`); the `reddit-poster` below is not built.

### Why Reddit is different

X and LinkedIn reward a steady broadcast. Reddit punishes it: a feed of
announcements reads as ads, gets downvoted, and pulls no one into the comments.
What works is explanation ("how does this work?"), honest results (wins **and**
losses), and posts that end in a real question. So Reddit gets a **small,
curated subset** of what each product already emits — not every event.

Rules for every post:

- **Volume:** at most ~1 post/day per subreddit, across all products sharing it.
- **Title:** a plain statement or question that makes a point. No hashtags, no
  emoji runs, no "🚀".
- **Body:** explain the *why* and the numbers; product link once, at the end.
- **Honesty:** include misses and losses. Cherry-picked wins kill trust fast.
- **Not advice:** Facades posts carry the line "Not financial advice."
- **Ask something:** end with one specific question to start the thread.
- Posts appear as the app account (u/soljet-postiz-intg), not u/solutionjet.

### What goes to Reddit, per product

Source column = what that product already publishes today (no new publisher).

| Product → sub | Source today | Post to Reddit | Skip on Reddit |
|---|---|---|---|
| **Robotics** → r/arboryx_ai | Firestore catalyst cards + KG stats (scheduled, no Pub/Sub) | **Weekly "state of the robotics graph"** (graph_stats: top chokepoint, fastest-accelerating relationship). **1–2 deep-dive cards/week** — highest confidence (≥0.85), explaining the card's `mechanism` ("why X depends on Y"), ending with a question | Routine cards (5/day elsewhere), daily graph posts, "Back in…" backlog items |
| **Arboryx parent** → r/arboryx_ai | Firestore `findings` (manual recipes) | **Weekly sector digest** (one sector, rotating) | Single findings |
| **Simmer** → r/facades_trade_tools | Pub/Sub `facades.ticker-events` (`product=simmer`) | **`ready` only**, written as a setup breakdown: score, short strike vs GEX wall, 1-SD expected move, what would invalidate it | `watch_entered`, `score_crossed`, `dropped`, `expiry_near` |
| **Matrix** → r/facades_trade_tools | Pub/Sub `facades.matrix-events` (`product=matrix`) | **`daily_recap`** (best/worst setup in plain English) and **`grid_digest`** (8 strategies compared — teaches the "why"). **Weekly results post: wins and losses** | `pick_selected`, `bias_aligned/diverged`, `session_open`, wins-only `pick_result` |
| **Reflex** → r/facades_trade_tools | Pub/Sub `facades.reflex-signal-posts` (`product=reflex`) | **Friday weekly scorecard**, misses included | Individual signal posts (they read as ads) |
| **Every sub** | `products/*/narratives/` | **One pinned "How it works / methodology" post** per subreddit, posted first | — |

r/facades_trade_tools is shared by three products, so the ~1/day cap is
shared: Matrix recap and Simmer `ready` compete for the slot; weekly posts
(Matrix results, Reflex scorecard) get their own days.

### Action plan

1. **Per-product Reddit rules in each `tier.config`** — which kinds/states go to
   Reddit and the cap, eg `REDDIT_POST_KINDS="ready"`, `REDDIT_MAX_PER_DAY=1`.
   Empty `REDDIT_POST_KINDS` = no Reddit for that product.
2. **One Cloud Run `reddit-poster`** (Python, same shape as the
   simmer/matrix/reflex posters):
   - **Event products:** new push subscriptions on the existing topics —
     `facades.ticker-events.reddit`, `facades.matrix-events.reddit`,
     `facades.reflex-signal-posts.reddit` — so it sees the same events the X
     and LinkedIn posters do, without touching them.
   - **Robotics/Arboryx weekly posts:** a Cloud Scheduler job (they have no
     Pub/Sub topic).
   - Reddit-specific text (title + markdown body, link last), dedupe in
     Supabase `poster_dedupe.posted` (product `reddit` — add it to the product check in `ops/dedupe/schema.sql`), then `/external/post` on the Devvit app.
3. **Write the two pinned "How it works" posts** and post them first.
4. **Run in draft / dry-run** first so the Reddit text can be reviewed, then
   switch to live.
5. **Later:** surface new comments to a human (via `/external/comments`) so
   replies come from a person, not a bot.

### Open questions

- Is ~1/day per sub too much at launch? Starting at 3–4/week is safer.
- Should Matrix/Reflex losses be posted individually or only in the weekly
  results? (Proposal: weekly only.)

---

## Moving the stack to another machine (migration.txt)

_Source: `docs/migration.txt` (plain notes)_

~~~text
Move this stack to another machine.

OLD machine
  make postiz-export        # DB (channels + OAuth tokens, post history) + posted_log
  make tunnel-down          # stop cloudflared + trigger. NOT scheduler-down (deletes GCP jobs)
  make down

NEW machine
  1. Copy the 3 sibling repos (soljet-postiz, catalyst-knowledge-graph, arboryx.ai), or clone them.
  2. Copy these by hand — gitignored, so a clone has none of them:
       .env
       auth/
       products/arboryx.ai/handles.yaml
       data/postiz_export/                        (from the export above)
       ../arboryx.ai/dev-utils/service_account.json
  3. echo 'export GOOGLE_APPLICATION_CREDENTIALS="<path to service_account.json>"' >> ~/.bashrc
  4. Install Docker + Compose. Fix absolute paths in .env if the mount layout differs.
  5. make venv
  6. make postiz-import
  7. make deploy
  8. make tunnel-up
  9. Verify: make post-status && make social-schedule && make tunnel-check

Nothing to change on GCP — same tunnel hostname, the jobs just hit the new machine.

Gotchas
- Never run both machines against the same channels: two posted_log.sqlite files
  diverging = the same catalyst posted twice on live accounts.
- postiz-import drops and recreates the target DB before restoring, so the new
  machine gets the source's schema exactly (no orphan tables if it was on a
  different Postiz version). It prints what was there first, and refuses if the
  target already has posts — FORCE=1 to insist.
- make down / tunnel-down only stop containers — volumes survive. Only
  `docker compose down -v` destroys the tokens.
- trigger.arboryx.ai/run needs the Bearer SCHEDULER_TRIGGER_TOKEN (it's in .env).
- Redis needs no export.
~~~

---

## Account auth via the shared LinkedIn app (accounts_app_auth.txt)

_Source: `docs/accounts_app_auth.txt` (plain notes)_

~~~text
'(like we did for @arboryx_ai), the dev portal lets you mint that token directly, skipping the redirect UI — but that only works for accounts under your own developer account, not a separate product's own handle.' - what you mean? i think we post via app on both linkedin and X

Yes, both post through the same shared app — that part's unchanged and true for every account. The distinction is about getting the token in the first place, not about posting.

Concretely, from earlier this session: X's Developer Portal has a "Generate Access Token" button that appears only because that X app was created under/by @arboryx_ai itself — the app's own account gets a free self-service token, no browser consent screen. We used exactly that button for @arboryx_ai.

That button does not appear for any other account — not SolutionJet's X, not a new product's own handle. Those still need the normal path: that account's owner logs in and clicks "Authorize" in the browser (via Postiz's connect flow). LinkedIn never had this shortcut at all — every LinkedIn page we've connected (Arboryx.ai, SolutionJet Inc) went through the real OAuth consent screen.

So: same app for everyone, yes. But a token-mint shortcut only for the one account the app itself belongs to.
~~~

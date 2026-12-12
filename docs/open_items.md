# Open items — one section per product

Living list of what is decided-but-not-built, blocked, or still to decide. Newest context first inside
each section. Nothing in a "PLAN" block below is built yet — plan first, then build.
(CKG keeps its own tracker in `catalyst-knowledge-graph/data/open_items.md`; this one is the poster side.)

Last updated: 2026-12-02

---

## Robotics (`arboryx.robotics`)

### X resume checklist (verified in a simulation 2026-12-03; X is still paused)
Shared code already applies to X: 280-limit thread split (Postiz's measure), hashtag/handle fitting, the attach image,
the patient image fetch, the no-image-no-post guard. To resume X:
1. Uncomment the 3 X rows in `ops/scheduler/channels.conf` and `gcloud scheduler jobs resume` the 3 X jobs.
2. Set `RIPPLE_POST_X_ENABLED="true"` in the robotics `tier.config` — otherwise the X slot falls back to the OLD card format.
3. Clear the X failure marks (292 cards were parked by the credits outage; every one of the 90 catalysts that clear X's
   0.85 confidence gate carries one, so X would see "nothing new"): `posted_log.clear_failed(tier_key, source_id, "X")`
   for each, for tier keys `arboryx.robotics` and `arboryx.robotics:graph`.
4. Needs a paid X API / another provider first (X credits).
(Fixed 2026-12-03: the ripple picker no longer treats a catalyst posted on LinkedIn as taken for X — channel-aware, and the 21-day
company cooldown is per channel too: a LinkedIn post about a company never blocks X, X's own posts cool only X. Decision: each channel's
feed rotates companies on its own; the same catalyst may go to both channels.)
Note: the cooldown/exclusion tests use `want_channels <= row_channels`, which is right for the per-channel scheduler rows (one channel per run).
A run that wants SEVERAL channels at once (`--channel` omitted) would not be cooled by a LinkedIn-only row — if multi-channel ripple runs are
ever used, change it to "cool if ANY wanted channel is covered" or run per channel.

### A. Status right now
- **X is PAUSED** (2026-12-01). The three X rows are commented out of `ops/scheduler/channels.conf`
  (uncommitted — waiting for the security reviewer) and the Cloud Scheduler jobs `postiz-daily-x`,
  `postiz-daily-x-graph`, `postiz-daily-x-insights` are paused.
- **X resumes only when** we enable a paid X API plan **or** move X posting to another provider (e.g. Apify).
  On resume: uncomment the rows → `gcloud scheduler jobs resume <job> --location=us-central1` → clear X
  entries in the poster failure log (`posted_log.clear_failed`) → re-check the 280-char thread splitting.
- ~~LinkedIn app credential/token outage~~ — DONE (channels reconnected 2026-11-03, posting normally). Today it posts: 5 cards/day,
  1 graph post/day, Monday sector digest (multi-bullet, text), plus manual one-card recap posts
  (`bin/recap_card_post.py`).

### B. PLAN — Posting strategy v2: "mini graph per catalyst" (not built)

**Goal.** Stop reading like a tech-news channel. Each post shows the web around a catalyst and tells the
reader what it means, so they want the app (Graph Explorer, layers, recap) and a subscription.

**1. What every post is.** One mini graph (image) + a short text with: the takeaway, the non-obvious
link, what to watch, and a closing either/or question (engagement). Company @handles, CKG hashtags, UTM
links and the short-text rule stay exactly as today.

**2. Which catalysts get one.** Every high-confidence card gets its mini graph. (Threshold to decide —
see §D; today X uses 0.85 and LinkedIn takes all.) The mini graph **replaces the card image as the
default**: where the poster picked a card today, it now posts that card's mini graph.

**3. Cards are NOT dropped.** They stay for roughly 1 post in 5, used when the card is the better image:
- the catalyst has fewer than 3 in-story edges (a graph of 1–2 nodes is empty — CKG's own gotcha), or
- the news names no company (`story_names_entities = false`: market/sector news), or
- it is a headline where the news itself is the value (a funding round, a launch) and the graph adds little.

**4. What the mini graph shows.** At most 5 nodes. The story in the centre (order 1), companies it hits
around it (order 2), companies reached only through those (order 3) on the outside, joined by the `via`
company. Node colour = value-chain layer (capital / infra / maker / deployer / government). Solid line =
reported, dashed = inferred. A readable legend (see §E, CKG). No headline on the image — the post text
carries the takeaway.

**5. Which angle the text takes** (picked per card from what it has, best first):
order-3 chain "A → B → C" → strongest order-2 company → the order-1 link stated as a "so what".
It is never just the news restated.

**6. Quality gate for the tagged company.** Tag a 2nd/3rd-order company only when the edge is reported or
cited (direct / web_grounded), not flagged or speculative; inferred links use "may". Same 21-day
per-company cooldown as the digest. No investment language.

**7. Cadence (LinkedIn).** ~2 posts/day (down from ~6): the best mini-graph catalyst of the day + one
alternate (a card, or a layer/chokepoint post). Weekly: recap, one card per post. If nothing clears
the gate on a day, post nothing rather than force it.

**8. Other formats worth adding** (small share): layer / chokepoint posts from the value-chain view
("where the money moves", "one supplier in 33 of 180 supply links"); "who just got a new rival";
"the quiet link" (an unnamed company with a strong edge). Later, a track record ("we flagged this link
N days before it was confirmed") — needs CKG's lifecycle detector, which is off today.

**9. Funnel.** Each post links to the Graph Explorer for the company in focus, last 30 days
(`<site>/#view=graph&q=<company>&tw=30&twx=1`, built in `kg_explorer_url`). UTM-tag the format
(ripple / card / layer / recap) so GA shows which formats bring clicks; review after 2 weeks.

**LIVE on LinkedIn since 2026-12-02 ~20:00 UTC** (`RIPPLE_REPLACES="card,graph"`, `RIPPLE_POST_LINKEDIN_ENABLED="true"`; commits 9c7aa2b, 3ce12ec; rollback = set either off). First scheduled ripple post: the 22:00 UTC card slot.
**Build status (2026-12-02): poster side BUILT.** New post kind `ripple`
(`src/lib/ripple.py`, `recipe_ripple`, `bin/daily.py --kind ripple`, scheduler plumbing, `tests/test_ripple.py`):
chain picker (order-3 chain → order-2 → best edge for unlabelled cards), gate (card confidence ≥ 0.80,
≥ 3 entities, a usable edge), 21-day per-company cooldown (new catalysts first, then backlog by score),
deterministic text (CKG's mechanism, CKG hashtags, either/or question), company @mentions only for reported/cited
edges, link to the company's Graph Explorer view. Switches: `RIPPLE_POST_LINKEDIN_ENABLED` / `_X_ENABLED` are
**"false"** in the robotics `tier.config`, and the schedule row is commented out in `channels.conf`.
Interim image = the existing `graphs/` poster (`RENDER_GCS_MINI_PREFIX="graphs"`) until CKG ships `minis/`.
**Poster-drawn mini graph in CKG's poster style (2026-12-02, built, OFF):** `RIPPLE_IMAGE_SOURCE="render"` makes the
poster draw the catalyst's graph itself (`src/lib/ripple_image.py`), mirroring CKG's `templates/cards/graph.html`
(headline, "<date> · Robotics catalyst graph", circles sized by connections [from the sector graph doc] and filled on
the heat ramp, arrows coloured by evidence incl. inferred orange and speculative red dashed, faded = background,
legend, card id; 2400x1260; own deterministic layout + Liberation Sans instead of Cytoscape/Inter). ALL evidence types
are drawn. Cards with more than 6 companies are focused on the chain + strongest neighbours; others are drawn in full.
No LLM. Default stays `"bucket"`. If we adopt `"render"` everywhere, CKG no longer needs to render posters for us
(their `graphs/` set) — to be raised with CKG in a ticket after the user approves the look.

**Existing schedule posts ripple (RIPPLE_REPLACES, 2026-12-02):** `RIPPLE_REPLACES="card,graph"` makes the
existing card and graph slots post the ripple format instead (same schedule, same bookkeeping keys); a
catalyst already posted in ANY format (card, graph, ripple) is never picked again; if `RIPPLE_POST_<CH>_ENABLED`
is "false" or `RIPPLE_REPLACES` is empty the slot posts the old format — that is the instant rollback.
The separate `ripple` schedule row is not needed in this mode.
Preview: `make post-preview TIER=arboryx.robotics CHANNEL=linkedin KIND=ripple` (after enabling the switch).
Not built yet: LLM polish of the hook (deterministic text only — decision D.3), the layer/chokepoint format,
format-mix weights (cards ~1 in 5 is today the existing card schedule, unchanged), a "date tag" for backlog cards.

**Status 2026-12-02 evening (all reviewed unless noted):** LIVE on LinkedIn — existing card/graph slots post ripple
(311b025, 3ce12ec) with the poster-drawn graph (`RIPPLE_IMAGE_SOURCE="render"`, c711a16; renderer 7df7e05, guard fix
e6ecc8b). Filed with CKG: `ticket-mini-graph-posting` (R1 order labels, R5 legend still wanted; R2/R3/R4 withdrawn) and
`ticket-poster-draws-own-graphs` (CKG may stop rendering `graphs/` for us — told NOT to stop until we confirm; both
uncommitted in their public repo, strategy details trimmed). Still open: decisions D.1–D.6, LLM-polished hook,
layer/chokepoint format, backlog date tag, card-vs-ripple mix tuning (slots currently 6/day all ripple), X resume,
a follow-up to CKG confirming when `graphs/` is safe to stop, pushing the local commits.

**CKG notice 2026-12-02 (read 2026-12-03) — incorporated:** (1) order/via R1 DONE by CKG: all 1,024 cards rewritten,
1,021 labelled, 167 with an order-3 chain (eligible pool now: 14 chain / 124 second-order / 16 story-only). (2) CKG stops
storing card/graph PNGs; `/card-img/<id>.png` and `/graph-img/<id>.png` are drawn on demand (cold ~13–15 s, then cached):
the poster now sets `KG_IMAGES_ON_DEMAND="true"` + `KG_CARD_IMG_URL_TEMPLATE`, fetches with retries (`src/lib/ckg_image.py`:
3 attempts, 30 s each, backoff) and an attach channel waits for its image — never posts imageless; the bucket is no
longer used for readiness. The poster does NOT draw card images itself (CKG's option 2: fetch the URL, allow ~10–15 s).
(3) R5 legend/R6 link: no change needed. (4) Event dedup: ROB-071826-004 and ROB-071426-002 (certain repeats) were already
posted; the general fix is still open on CKG's side. Staged posts and cached images were cleared so the next posts use the new data.

### C. Why "missing links" mattered, in plain words
(Filed with CKG as R1 in the ticket above.)
- CKG now labels each edge: order 1 = the story, order 2 = a company hit by it, order 3 = a company
  reached only through that one, plus the `via` company between them.
- **Today those labels exist on only ~10% of cards** in Firestore (about 100 of 1,023; ~38 with an
  order-3 chain). That is a labelling gap, not a lack of real second/third-order effects. CKG's notice
  says that after their deploy: ~7,100 order-2 edges (common) and 169 of 1,023 cards (about 1 in 6)
  with an order-3 chain.
- So the plan does not depend on chains being rare or common: **every card gets a mini graph**; the
  order-3 chain is the highlight when it exists. The only "fallback" is for old, still-unlabelled
  cards: use the card's top-confidence edges, as the graph post does today.
- Blocked on: CKG's deploy of the order/via data (and their chain mini-graph render, §E).

### D. Decisions needed from the user
(Backlog handling is decided — see §F, first item.)
1. "High-confidence" threshold for a mini-graph post (card confidence ≥ ? ; LinkedIn vs X).
2. Tag companies in 2nd/3rd-order chains only when evidence is reported/cited? (recommended: yes)
3. Hook and "watch" lines: LLM within strict limits (recommended) vs template-only.
4. Cadence: ~2/day on LinkedIn OK?
5. Add an "information only, not investment advice" line to digest text? (recap images already have it)
6. Replace the Monday multi-bullet digest job with one-card recap posts (scheduled)? Today the digest job
   is still scheduled and the one-card recap is manual.

### E. Work needed (when we build)
**CKG repo (ticket filed 2026-12-02: `catalyst-knowledge-graph/docs/ticket-log.md#ticket-mini-graph-posting`,
R1–R6, uncommitted in their repo):** a chain mini-graph poster (≤5 nodes, layer-coloured, order-aware) for every card with ≥2 edges;
precompute the best chain per card in the card doc; ship each company's layer as a field (today the
browser computes it, the server only ships manual overrides); deploy the order/via data;
**fix the graph legend** — the speculative entry is drawn solid though the edges are dashed, and
"invalidated" (dashed + faded) has no entry (`templates/cards/graph.html`); confirm the Graph Explorer
deep link opens the right company (not browser-tested).
**This repo:** new post kind + schedule row (`--kind ripple`) with its own kill switches per channel,
the chain picker + quality gate + cooldown, text composer (reuse the card LLM-rewrite pattern),
company handle tags for the 2nd/3rd-order company, per-format UTM, kind-mix weights.

### F. Carried over from earlier docs (robotics posting)
- **Confidence gate** (`CONFIDENCE_GATE_ENABLED` / `_MIN`): designed in `robotics.md`,
  never built (zero references in code). Feeds §D.1.
- **"Back in <when>:" dominance / old backlog — DECIDED 2026-12-02: post the backlog as mini graphs too.**
  Checked 2026-12-02: 219 of 1,026 cards are unposted, the oldest dated 2026-10-13, and the poster is
  posting October cards now ("Back in mid October:"). Under v2 (§B) the backlog is not drained as
  cards: each backlog card that clears the gate is posted as its mini graph with the same takeaway text,
  with a small date tag for honesty (not a "Back in…" opener); backlog cards that fail the gate (thin graph,
  no company in the news) are dropped or posted as cards only if still newsworthy. Backlog items
  compete with new catalysts for the ~2 daily slots; new ones first. (The `OLDEST_INTERLEAVE_EVERY` knob
  is replaced by the v2 picker.)
- **LinkedIn link-in-first-comment** experiment: optional, never built (Part 1).
- **Engagement watcher / reply queue** (`robotics.md`, `arboryx-admin/docs/reply-queue-spec.md`):
  parked. Needs LinkedIn Community Management API access and an X read budget; X cold replies are
  disallowed by X's own rule. arboryx-admin side is already deployed.
- **X Premium** (~$8/mo) for algorithm visibility, when there is income (`robotics.md`).
- **Handles:** Booster Robotics' X handle disagrees between sources (`@boosterobotics` from CKG's
  resolver vs `@boosterrobotics` from an LLM guess) — verify by hand before tagging; LG Innotek, SAP,
  HD Hyundai have no X handle; CKG's resolver also lacks NVIDIA's X handle. Add verified ones to
  `products/_shared/handles.json`.
- **Weekly digest vs recap:** the digest job is still the old multi-bullet format (§D.6).
- **Stale docs:** `robotics.md` header says "PROPOSED — not implemented" but imagery
  policy is live; `robotics.md` has stale headers (noted there, not yet fixed).
- **Reviewer:** `ci-sec-bld-postiz` must be running locally to review/commit the X pause
  (`channels.conf`) and this doc.
- ~~**Unknown cause:** the 2026-11-01 LinkedIn app credential/token failure~~ — DONE 2026-12-02: no longer
  failing (channels reconnected 2026-11-03). If it recurs: check the client secret and reconnect.

### G. Process and docs layout (standing)
- After `ci-sec-bld-postiz` passes work done in a session, re-review CKG's `docs/ticket-log.md` and
  `docs/soljet_postiz_posters_updates.md` and mark done vs pending (consumer-status lines). Last pass:
  2026-12-02 (after commits 36e893a X pause, 5718348 docs, 9c7aa2b ripple kind, d1536f0 tests) — notice entries 10-19, 10-26, 10-26b, 10-27, 10-27c DONE; 10-27b (`in_story`) PENDING; 12-01
  (order/via) PARTLY DONE (poster side built, CKG labels pending); tickets "event-level dedup" and "mini graph per catalyst" OPEN.
- Docs here are one file per product: `robotics.md` (merged: graph posters, strategy, imagery policy,
  engagement watcher, growth notes), `reflex_integration.md`, `matrix_integration.md`,
  `simmer_integration.md`, plus `platform.md` (merged: how soljet-postiz itself works — operating manual,
  daily posting, scheduler, LinkedIn mentions, Reddit, migration, account auth) and this file.
  `workbench.md` and `weekly_ga_updates.html` are gitignored private files and stay out of the merge.

---

## Reflex (`reflex`)
(Full handoff: `docs/reflex-session-handoff.md`.)
- Confirm the first real post goes through end to end (Pub/Sub → poster → dedupe row → LinkedIn/X).
- First Friday 16:30 ET weekly recap runs on the new dedupe store — preview with `make reflex-recap MODE=draft`.
- Tidy `products/facades/reflex_tier.config`: `DATA_SOURCE_1_DB_URL_ENV="REFLEX_SUPABASE_DB_URL"` has no
  consumer; comments still mention the removed `reflex-db-url`.
- Reflex's X channel: depends on the same X decision (paid API / other provider).

## Matrix (`matrix`)
- Dedupe store now in the EdgeLane database via `MATRIX_POSTER_DEDUPE_DB_URL`
  (`poster-dedupe-db-url-matrix`); 396 rows copied. Watch the first posts.
- 8 LinkedIn posts from 2026-11-02 failed during the outage; they are time-stale (walls/strategy grid) —
  left unposted on purpose.
- Old Matrix/Simmer dedupe rows still sit in the news-reactor database (harmless; deleting needs the owner login).

## Simmer (`simmer`)
- Dedupe store in the EdgeLane database via `SIMMER_POSTER_DEDUPE_DB_URL` (`poster-dedupe-db-url-simmer`);
  26 rows copied. Watch the first posts.

## Cross-cutting
- **Push** the local commits (`cb5632e`, `f5f76f0`, `caabed5`, plus later ones) — user step.
- **Public repo:** docs name the EdgeLane project ref, pooler host and role name. Not credentials, but
  consider moving them out of the docs before pushing.
- **Shared service account** `facades-poster-sa` for all products: accepted by the user; a compromised
  poster could read the other products' dedupe DSNs.
- **Permission classifier** blocks me from creating/deleting GCP secrets and changing database grants;
  those are user-run commands.
- **`dev-utils/`**: `error.log`, `pre-rewrite-backup.bundle`, `rotate-db-passwords.sh` — user decides what to delete.

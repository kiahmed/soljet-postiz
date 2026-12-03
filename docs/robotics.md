# Robotics (arboryx.robotics) — posting reference

Everything about how the robotics product is posted: graph posters, posting strategy, imagery policy, the engagement-watcher design and growth notes. Open items live in `docs/open_items.md`.

Merged 2026-12-02 from separate docs (history is in git). Sections:

- Catalyst graph posters — wiring guide for soljet-postiz  (`graph-posters.md`)
- Social posting strategy — evidence + required changes  (`social-posting-strategy.md`)
- Design: per-channel imagery policy (X link-card / LinkedIn native image)  (`design-per-channel-imagery.md`)
- Engagement watcher — spec (not built yet)  (`engagement-watcher.md`)
- Growth notes — X Premium, engagement (arboryx_boosting_engmt_txt)  (`arboryx_boosting_engmt_txt`)

---

## Catalyst graph posters — wiring guide for soljet-postiz

_Source: `docs/graph-posters.md`_
**Producer:** catalyst-knowledge-graph (robotics-render). **Consumer:** this repo.
**Status:** images are LIVE in GCS for every catalyst; nothing in this repo
consumes them yet. Written 2026-09-16.

### What they are

A second poster per catalyst: the entity **subgraph** for that card — the same
picture a visitor sees when they open `robotics.arboryx.ai/card/<id>`. Same
Cytoscape code, colors and layout as the site (node fill = heat, node size =
connection count, edge color = evidence type, dashed = speculative/invalidated),
rendered headless by robotics-render and screenshotted at poster size.

It is NOT the card poster reshaped — it is different information. The card sells
the headline; the graph shows who is connected to whom.

### Where to get them

| | Cards (today) | Graphs (new) |
|---|---|---|
| GCS | `gs://robotics-cards/cards/<card_id>.png` | `gs://robotics-cards/graphs/<card_id>.png` |
| Public URL | `https://robotics.arboryx.ai/card-img/<card_id>.png` | `https://robotics.arboryx.ai/graph-img/<card_id>.png` |
| Size | 2400x1260 | 2400x1260 (same 1.9:1) |

Same bucket, same service account you already use for `RENDER_GCS_BUCKET` —
only the prefix differs. No new credentials.

### Freshness guarantee

Graphs are rendered in the **same** `/render-batch` pass that renders cards
(Pub/Sub fan-out after each daily ingest), with the same skip-if-exists rule.
So: every card PNG that exists has a graph PNG beside it, and new catalysts get
both within the same run. All pre-existing catalysts were backfilled.

Treat a missing graph as "not ready", never as an error — fail closed and post
exactly as you do today.

### Suggested config (mirrors the card keys)

```ini
# tier.config — products/arboryx.ai/branches/robotics/tier.config
RENDER_GCS_GRAPH_PREFIX="graphs"          # sibling of RENDER_GCS_PREFIX
KG_GRAPH_URL_TEMPLATE="https://robotics.arboryx.ai/graph-img/{card_id}.png"

# Per-channel: none | second_image | alternate
GRAPH_IMAGE_POLICY_LINKEDIN="second_image"
GRAPH_IMAGE_POLICY_X="none"
```

`src/lib/card_images.py` already has everything needed — `_gcs_list_ids()` and
`has_render()` just need the prefix parameterised, so a `has_graph(tier, card_id)`
is a few lines rather than a new module.

### Recommended per-channel usage

- **LinkedIn — attach both** (card first, graph second). LinkedIn renders
  multi-image posts as a swipeable pair; the card wins the scroll, the graph
  earns the dwell time. This is the highest-value use.
- **X — leave as is initially** (`none`). You already attach the card natively
  and put the deep link in a self-reply; a second image competes with that
  reply for attention. If you want to test it, the cleanest slot is attaching
  the graph to the `X_REPLY_LINK` reply, not the root post.
- **Never post the graph alone.** Out of context it reads as an abstract
  diagram — it needs the card's headline next to it.

### Per-card hashtags (`card.hashtags`)

Every card (cards.json + `catalysts/items/{entry_id}`) now carries
`hashtags: [...]`, computed deterministically at ingest and stored per
catalyst. Priority-ordered — entity, topic, theme, sector last — so take a
prefix to fit the channel budget and keep the sector tag:

```python
tags = card.get("hashtags") or []
picked = tags[:HASHTAG_TARGET - 1] + tags[-1:] if len(tags) > HASHTAG_TARGET else tags
```

This replaces `composer._relevant_hashtags` / `SECTOR_HASHTAGS` /
`_camel_tag`; keep them only as a fallback when `hashtags` is empty
(older docs before the first post-deploy ingest).

### Gotchas

1. The `/graph-img/**` route is served by the `robotics-og` Cloud Run service
   via a Firebase Hosting rewrite. If the URL 404s, the hosting deploy that
   adds that rewrite has not run yet — use the GCS path in the meantime.
2. Graphs are sparse for catalysts with one or two entities; that is correct,
   not a render failure. If you want a floor, skip attaching when the card has
   fewer than 3 entities.
3. Both images live in a **private** bucket. The public route streams them; do
   not hand out signed GCS URLs.

---

## `graph_insights[]` — now populated (2026-09-20)

The field technical_spec §2.9a asked for is live in the KG repo
(`src/detect.py`). It is **not** in the per-card documents you already read —
it is one array per sector, so it lives on the graph doc:

```
Firestore: CKG-Robotics/graph/sectors/Robotics  →  field: graph_insights
```

One extra document read per run. It is deliberately not mirrored into
`catalysts/items/*` — the same array copied onto 640+ card docs would bloat
every doc and every write for no new information.

### Shape

```jsonc
[
  {"type": "chokepoint", "entity": "XPeng", "growth_ratio": 25.29,
   "recent_count": 59, "baseline_count": 7,
   "window_days": 30, "baseline_days": 90,
   "headline": "XPeng: 59 competitive collisions in 30 days (25.3x prior 90-day rate)"},

  {"type": "velocity", "rel_type": "pilots", "growth_ratio": 3.9,
   "recent_count": 78, "baseline_count": 60,
   "window_days": 30, "baseline_days": 90,
   "headline": "Pilot deployments across the sector: 78 in 30 days (3.9x prior 90-day rate)"}
]
```

> **Wording changed 2026-10-26** (see "Weekly recap" below): an entity whose
> edges are of mixed types now reads e.g. `"Booster Robotics: 16 new
> connections in 30 days (9.6x prior 90-day rate), led by 8 competitive
> collisions"` (live, 2026-10-26). The old form labelled all 16 as the top
> type — overstated; the XPeng example above has the same flaw. Still
> quote `headline` verbatim; new fields `top_rel` / `top_rel_count` / `hashtags`.

- `type: "chokepoint"` → the subject is an **entity** (`entity` key present).
- `type: "velocity"` → the subject is a **relationship type** across the whole
  sector (`rel_type` key present).
- Sorted strongest-claim-first. Empty array = nothing cleared the thresholds
  that day; that is a normal outcome, not an error — skip the post.

### Rules of use

1. **Quote `headline` verbatim.** Same contract as every other composer on
   your side: never re-derive a claim from `recent_count`/`growth_ratio`
   yourself. The counts are exposed for filtering, not for prose.
2. **`growth_ratio` can be `null`.** That means the entity had too thin a
   prior baseline to support a multiplier (fewer than 3 prior edges). The
   `headline` is still safe to publish — it states raw counts instead
   ("50 in 30 days (vs 1 in the prior 90)"). If you only want multiplier
   claims, filter on `growth_ratio is not None`.
3. **These are sector-level, not card-level.** They suit the "state of the
   sector" slot in `docs/robotics.md` Part 2 §3 — the post
   that currently has to fall back to honest-but-dull counts. One insight
   per post; do not staple them onto a catalyst card post.
4. **Freshness:** recomputed on every KG export (each daily ingest), over a
   rolling 30-day window vs the prior 90. A given claim will persist for
   several days — dedupe on `headline` against what you have already posted.

### Why the thresholds exist

Live data on 2026-09-20 produced `"JD.com: 50 supply agreements in 30 days
(150.0x prior 90-day rate)"` — arithmetically true, off a baseline of exactly
one edge. That headline would have been published verbatim. The KG side now
refuses a multiplier below 3 baseline edges (`insights.min_baseline`), plus
floors on recent volume (`min_recent`) and ratio (`min_growth_ratio`). If a
claim ever looks inflated, those knobs are in the KG's `config/config.yaml`,
not here.

---

## Weekly recap — digest record, images, hashtags (2026-10-26)

**Status:** committed in the KG repo (`10afe7a`), **live once the KG deploy
lands**. Up to 6 cards per week: up to 5 `entity` cards + 1 `sector` card
(generic category names are filtered out of the sector card; it's omitted
only when there's no trend insight or every name is generic). Until then the fields below are absent — keep posting the digest
text-only. Detect readiness by presence, never by date.
KG spec: `technical_spec.md` §2.9b.

### What changed on the KG side

1. **Honest entity headlines.** `graph_insights[]` chokepoint headlines no
   longer call all of an entity's edges by its top type:
   `"HD Hyundai: 16 new connections in 30 days (9.6x prior 90-day rate), led by 9 partnerships"`.
   Single-type entities read as before. New fields: `top_rel`, `top_rel_count`.
2. **Hashtags on every insight row** — `graph_insights[i].hashtags`
   (entity, its topic, sector; sector trends: topic + sector). Stop guessing.
3. **A `recap` block** for the week: chart cards with a one-line verdict, and
   a rendered image per card.

### Where things are

| What | Location | Lifetime |
|---|---|---|
| Insights (+ `hashtags`) | `CKG-Robotics/graph/sectors/Robotics` → `graph_insights` | overwritten daily |
| Recap, live copy | same doc → `recap` | overwritten daily |
| **Recap, the week's record** | `CKG-Robotics/recaps/weeks/<YYYY-Www>` (e.g. `2026-W44`) | **write-once per schema** — created by the first export of the ISO week that has recap cards (normally Monday's; can slip a day if Monday has none). Rewritten exactly once if the KG ships a newer `schema` (never downgraded); key caches on `(week, schema)` |
| Recap card images | `gs://robotics-cards/recaps/Robotics/<YYYY-Www>/<card.id>.png` | **write-once** (only a manual `recaps_force` re-render overwrites); deleted by the bucket's 90-day lifecycle rule |

Images are in the same **private** bucket as card PNGs, read the same way
(`storage.Client()` with your runtime's Application Default Credentials; no
public route yet). Bucket IAM is bucket-wide, not per-prefix, so whatever
lets `card_images.py` read `cards/` also reads `recaps/`. **Verify in the
runtime that posts** — the only evidence so far is this repo's own local
cache (`data/render_gcs_cache.json`, gitignored) showing a successful
`cards/` listing on 2026-09-05 from a local run, which may not be the
posting identity:

```bash
gcloud storage ls gs://robotics-cards/recaps/Robotics/   # as the posting identity
```

`_gcs_list_ids` swallows a 403; for recap images log a missing/denied read
loudly, or a permissions gap silently turns every digest text-only.

### Record shape (`recap`, identical in both places) — schema 2 (2026-10-27)

Illustrative (2026-W44 values; the week doc additionally carries
`"sector": "Robotics"`). **Every card has a `kind`** — that's how you tell
what you're attaching:

```jsonc
{
  "schema": 2,                       // 1 = old separate mix/grounding/concentration cards
  "week": "2026-W44", "as_of": "2026-10-27", "window_days": 30, "baseline_days": 90,
  "groups": ["Competition", "Partnership", "Deployment", "Supply & tech", "Capital & talent", "Other"],
  "hashtags": ["#SAP", "#HuggingFace", "#Integration", "#Robotics"],   // digest default
  "cards": [                         // ordered: lead company, the sector card, other companies
    {"id": "entity-sap", "kind": "entity", "entity": "SAP",
     "insight_headline": "SAP: 25 new connections in 30 days (12.5x …), led by 10 competitive collisions",
     "title":   "What's behind SAP's surge?",
     "verdict": "SAP may be becoming a hub others join.",   // ≤10 words — the takeaway
     "hedged":  true,                // verdict softened: <40% of its links reported/cited
     "big": "25 new connections", "sub": "in the last 30 days · was about 2 a month before",
     "sentence": "Mostly partnerships: 15 of 25.",
     "confirmation": {"big": "36% confirmed", "verdict": "Early signal: mostly inference, not yet reported.",
                      "sentence": "9 are reported or cited by sources; 16 are our model's inference."},
     "hashtags": ["#SAP", "#Partnership", "#Robotics"],
     "data": {"mix": {…}, "grounding": {…}}},              // chart data — don't parse
    {"id": "sector-integrates_with", "kind": "sector", "rel_type": "integrates_with", …},
    {"id": "entity-hugging-face", "kind": "entity", "entity": "Hugging Face", …}
    // … one "entity" card per chokepoint insight, up to 5
  ]
}
```

Card kinds:
- **`entity`** — ONE image per company: what its surge is made of (verdict +
  before/now chart) **and** how much of it is confirmed (a sub-panel on the
  same image). There is no separate "confirmed" card any more.
- **`sector`** — who the sector leans on, now vs before; matches the velocity
  insight via `rel_type`.

Coverage: one `entity` card for each of the top **5** chokepoint insights,
so the companies your digest picks (after your 21-day skip) have a card.
2026-10-27 a digest named HD Hyundai (insight #3) when cards only covered the
top 2 — that's what this fixes.

### How to build the Monday digest post (do it in this order)

1. **Read the week record**, not the live copy:
   `week = now_utc.strftime("%G-W%V")` → `CKG-Robotics/recaps/weeks/{week}`.
   Missing → fall back to today's text-only digest (graph doc
   `graph_insights`), exactly as now.
2. **Pick insights as you do today** from `graph_insights` (strongest first,
   your 21-day `posted_log` skip). The recap does NOT apply your skip — you do.
3. **Text:** quote each picked row's `headline` verbatim (unchanged rule).
4. **Lead image + opening line:** for the first picked row, find its card —
   chokepoint row → card with `kind == "entity"` and `entity == row.entity`;
   velocity row → card with `kind == "sector"` and
   `rel_type == row.rel_type`. (Archived schema-1 weeks used kinds
   `mix`/`concentration`; treat `mix` like `entity`.) Open the post with that card's **`verdict`**
   (it is the takeaway; the headline is the evidence) and attach
   `recaps/Robotics/{week}/{card.id}.png`.
   No matching card (your post's subjects aren't among the up-to-5
   `entity` cards, e.g. your skip went past insight #5) → use `cards[0]`'s
   image only if its subject is in your post; otherwise post text-only. **Never attach an image for a subject the text doesn't mention.**
5. **Hashtags:** union the `hashtags` of exactly the rows you posted, in row
   order, deduped, then take a prefix to fit the channel (keep the sector tag
   last, same helper as `card.hashtags`). Use `recap.hashtags` only if you post
   the recap's default set unchanged. Never invent tags.
6. **Image not there yet** (render runs after ingest; Monday's can lag the
   export by minutes): check existence, retry later in the window, else post
   text-only. A missing image is "not ready", never an error.
7. **Link:** keep the site root for now; the Recap tab is
   `https://robotics.arboryx.ai/#view=recap` (sign-in required; premium-gated
   later).

### Rules

- **Don't re-derive numbers or verdicts.** `verdict`, `big`, `sentence` are
  computed from the same windows as the headlines; rewording them can make
  the image and text disagree.
- **Each `entity` image already carries its own "how much is confirmed"
  panel** — never source that number from anywhere else. If `hedged` is true,
  keep the verdict's "may be" wording; don't firm it up.
- **Cache on the image URL and on the week record keyed by `(week,
  schema)`** — images are write-once (only a manual `recaps_force` re-render
  overwrites one; objects expire after 90 days); the record is write-once per
  schema (a newer `schema` rewrites it once, with new card ids → new images). Unlike `graphs/<card_id>.png`, which
  routine `force` backfills re-render in place.
- Footer on every image already says *Information only — not investment
  advice*; keep posts free of buy/valuation language to match.

---

## Social posting strategy — evidence + required changes

_Source: `docs/social-posting-strategy.md`_
**Date:** 2026-07-20 (Part 1, below); **2026-09-19 (Part 2, content quality —
jump there)**. Part 1 status: mostly implemented (see Part 2's recap).

### Context

The publisher currently posts high volume with per-channel budgets
(LinkedIn 12×/day, X 5×/day while draining a backlog) and **auto-@mentions the
1–2 subject companies of every story** (`HANDLE_INJECTION=true`, resolved to real
org URNs on LinkedIn and `@handle`s on X). A deep-research pass (104 agents,
3-vote adversarial verification, 2026-07-20) surfaced platform-documented rules
that conflict with two of those behaviours. This doc records the findings and the
changes they imply, separating **platform-documented** facts from
**practitioner folklore**.

### Findings

Every finding below passed 3-of-3 adversarial verification. Confidence is the
verifiers'; the doc-author's read on *what to do* is in "Required changes".

#### 1. X: batching cannibalises your own posts — DOCUMENTED
X open-sourced its For You algorithm; it contains an **Author Diversity Scorer**
that exponentially decays each successive post from the same author in the
candidate set (first post full score, each next one attenuated). So firing 5 X
posts back-to-back makes them compete with each other. There is also a **~50
original-posts/day account cap** for unverified accounts (May 2026) — which is
exactly the wall we hit at 47.
Source: github.com/xai-org/x-algorithm ; docs.x.com/developer-terms/policy

#### 2. X: the prohibited pattern is UNSOLICITED BULK mentions, not factual crediting — DOCUMENTED (nuanced)
The rule's own words: "Automating mentions and replies to reach many users on an
**unsolicited basis** is an abuse… **Spammy or duplicative** use of mentions… may
result in enforcement." Read in context, this targets reach-farming (tagging
accounts that aren't in your story to fish for attention) and harassment
(continuing to tag someone who asked you to stop) — **not** factually crediting
the actual participants of a real event. A single relevant @mention of the
company a news post is genuinely about is a gray area, not the spam pattern. The
enforcement risk scales with **volume and irrelevance**, not with a tag count.
So on an "Oracle partnered with Nebius" post, tagging **both** is legitimate —
they're both subjects, both benefit, it's the citation fabric these platforms run
on. The guardrail is: tag only the story's genuine subjects, keep volume low and
spaced, never tag non-participants or individuals.
Source: help.x.com/en/rules-and-policies/x-automation

#### 3. Individuals: never auto-tag — DOCUMENTED (both platforms)
Auto-tagging CEOs/founders/researchers with no relationship is the
highest-report-risk behaviour. On X it directly breaks the unsolicited-mention
rule; on LinkedIn it's reportable reach-seeking spam. We don't do this today —
the rule is: never start.
Source: help.x.com/en/rules-and-policies/x-automation ; linkedin.com/help spam policy

#### 4. LinkedIn: tagging isn't policy-governed, but spam is — DOCUMENTED
LinkedIn's Professional Community Policies say nothing about tag etiquette (so
"tag the company for reach" is **folklore**), but "reach-seeking, irrelevant, or
gratuitously repetitive" promotional content **is** documented, reportable spam.
High-frequency automated link posting can be classified this way.
Source: linkedin.com/legal/professional-community-policies ; linkedin.com/help spam policy

#### 5. LinkedIn: link posts are the weakest format — DIRECTIONAL (vendor benchmark)
Link posts show materially lower engagement than native formats (one vendor
benchmark: 3.25% vs 5.20% average). LinkedIn says there's no *intentional* blanket
link penalty; the effect is model-learned, not a documented rule. Our
headline+deep-link cards are structurally on the weak end. Directional, not proof.
Source: socialinsider.io/social-media-benchmarks/linkedin

#### 6. Communities/Groups are dead ends — DOCUMENTED
X Communities shut down **May 30, 2026** (low adoption, 80% of X's spam reports).
LinkedIn Groups route external-link posts into a **14-day admin-moderation queue**
— invisible until approved, auto-deleted if not. Neither scales for an automated
feed.
Source: techcrunch/engadget (X Communities shutdown) ; linkedin.com/help groups

#### What was REFUTED (don't act on these)
The marketer staples failed verification: "post 2–5×/week for the sweet spot,"
"11+ posts/week = +17k impressions," "high frequency has no penalty." No primary
support. Also unverifiable: whether LinkedIn cannibalises a page's own rapid-fire
posts — LinkedIn doesn't open-source its algorithm, so it's absence-of-evidence,
not a green light.

### Required changes

Most of this is **config or standing policy, not code** — the composer already
does the right thing (`primary_entities()` tags the story's relationship-weighted
*subjects*, capped at `MAX_ENTITY_TAGS=2`, orgs only).

#### Config only (scheduler / crontab)
1. **Cut and space X cadence.** Author Diversity Scorer + the ~50/day account cap
   both say low-and-spaced. Target **≤5 X posts/day, ≥1h apart** — never batch.
   Pure `ops/scheduler/crontab` timing: e.g. 2–3 fires of 2 posts, `DELAY` high.
   Optional nicety: jitter the spacing so it's not a robotic fixed heartbeat.
2. **Drop steady-state LinkedIn cadence.** Backlog drain at 12–48/day is a fine
   one-off; steady state should be a few high-signal posts/day, not dozens (link
   posts are weak, and mass automated link posting is reportable spam). Also
   crontab, not code.

#### Standing policy (no change needed — keep as is)
3. **Keep subject-company @mentions on X and LinkedIn.** Tag the story's genuine
   subjects (1–2, both parties of a partnership/deal) — this is legitimate
   crediting, drives discovery + reposts, and is already what the code does. Do
   NOT drop it or cap to one.
4. **Never tag individuals.** Entity resolution stays scoped to organisations —
   no CEO/founder/researcher handles, ever. Already true; keep it true.
5. **Skip communities/groups.** X Communities is gone; LinkedIn Groups won't pass
   an automated feed through moderation. Don't build it.

#### Optional code experiment (only real code item)
6. **LinkedIn link-in-first-comment.** The usual mitigation for the weak link
   format is putting the URL in the first comment, not the body. Directional, not
   proven — worth an A/B if engagement lags. Needs a follow-up comment API call
   after the post publishes; non-trivial, defer until there's a reason.

### What NOT to change
- Deep links / card images stay — the link-format effect is directional and the
  card image is our main visual hook. Don't strip the thing that makes the post
  legible to chase an unproven penalty.
- LinkedIn org URN mentions can stay for now (policy-silent), but revisit if
  volume ever draws spam reports.

### Verification when implemented
- Preview an X card and confirm no `@` tags in the X variant; confirm LinkedIn
  variant unchanged: `make post-preview CHANNEL=x TIER=arboryx.robotics` vs
  `CHANNEL=linkedin`.
- Confirm scheduler X cadence is ≤5/day, spaced ≥1h, in `ops/scheduler/crontab`.
- Watch the account for the ~50/day cap; the rolling-24h X counter in the DB is
  the local guard.

---

## Part 2 — Content quality & audience engagement (2026-09-19)

**Scope of this pass:** robotics (`arboryx.robotics`) only, per direction —
copy the pattern to other products once this one is proven. Method: read
this repo's actual composer code, pulled real published posts from the
Postiz DB, and read catalyst-knowledge-graph's schema/export code
**read-only** — no changes made there, as instructed. This is a single-pass
engineering read, not the 104-agent adversarial verification Part 1 had;
confidence levels are marked per finding.

Part 1 solved **"will the platform punish us."** Nothing here contradicts
it — the recap below confirms Part 1 shipped and is holding. This part is
about a different question Part 1 didn't ask: **is the post itself worth
someone's attention once it's not being punished for existing.**

### Recap — what's already there (so nothing below repeats it)

**Part 1 (platform policy/cadence), verified against the live config:**
- X cadence: `ops/scheduler/channels.conf` fires cards at 5×/day (`30
  8,11,14,17,20 * * *`, ~3h apart) — matches "≤5/day, ≥1h apart" exactly.
  One drift worth a note: the new graph poster (below) adds a 6th X post/day
  (`30 13 * * *`), so X is at 6/day counting it, not 5. Likely fine — it's a
  different post type, not backlog-card volume — but worth knowing it's no
  longer strictly ≤5.
- LinkedIn cadence: 5×/day card + 1×/day graph = 6/day, down from the
  12–48/day backlog-drain figure Part 1 flagged. Matches the spirit ("a few
  high-signal posts/day, not dozens").
- Subject-company @mentions, no individual tagging, no communities/groups:
  all still true in the code (`primary_entities()`, `_COMPANY_TYPES` scoping
  in composer.py) — nothing to redo.
- LinkedIn link-in-first-comment (Part 1's one deferred "optional
  experiment"): still not built. Still optional, still not urgent — noted so
  it isn't rediscovered as if new.

**Already shipped, not proposals anymore (docs elsewhere say otherwise — trust the code, not the doc header):**
- `docs/robotics.md` is marked **"PROPOSED — not
  implemented"** but is stale — per-channel imagery (`IMAGERY_POLICY_X`/
  `IMAGERY_POLICY_LINKEDIN`, `tier.imagery_policy`) is fully live
  (`config_loader.py`, `channel_dispatch.py`, `daily.py`, `post.py`, all
  reference it). The one piece of that doc genuinely **not** built: the
  **confidence gate** (`CONFIDENCE_GATE_ENABLED`/`CONFIDENCE_GATE_MIN`) —
  zero references anywhere in this repo. That's a real, still-open item —
  picked up below (§Phase 1.2) because it's a direct quality lever ("don't
  post shaky catalysts") that was already designed and never finished.
- `docs/robotics.md`'s standalone catalyst-graph post
  (`compose_graph()`, the entity dependency map as its own LinkedIn+X post,
  `--kind graph`) shipped this week (`bec9e00`, plus two follow-up fixes:
  `fafbff1` per-channel thread splitting, `0f9ad27` never-retry-a-failed-
  channel). This is good, recent, real quality work — recapped, not
  reproposed. One thing worth watching, not fixing yet: a `compose_graph()`
  post over 280 chars splits into 2 X tweets; part 2/2 alone (dependency
  list + hashtags + link, no headline) reads as an orphaned diagram if seen
  out of thread context (quote-tweet, direct permalink) — exactly the
  failure mode `docs/robotics.md` itself warns against ("never post
  the graph alone... it needs the card's headline next to it"), just via a
  path (thread splitting) that doc didn't anticipate. Flagged, not fixed —
  low frequency, needs a real decision on whether to repeat the headline in
  every thread part or just accept it.

### The actual finding: the post text is a headline, nothing more

This is the load-bearing discovery of this pass, and it's code-verified, not
inferred. Traced the text from source to post:

`compose_catalyst()` (`src/lib/composer.py:376`) uses the KG card's own
`share.linkedin_text` / `share.twitter_text` **verbatim** as the post body —
deliberately, to avoid the LLM-fabrication risk a rewrite would carry (a
documented, correct design decision, see the comment at composer.py:46-48).
But those fields, read straight from catalyst-knowledge-graph's own
`src/export.py`:

```python
def _twitter_text(headline, entities):
    ...  # headline + up to 3 $TICKERs
def _linkedin_text(headline, subtitle, source_url):
    return "\n".join([headline, "", subtitle, "", source_url])
```

**are the headline restated, plus tickers or a source link.** No synthesis,
no reasoning, no "why," no comparison. Whatever "insight" a post carries
today comes entirely from what Postiz wraps around that headline —
hashtags, the deterministic forward-hook (`_relationship_hook`), and the
temporal lead-in. Confirmed against 6 real published posts (query below):
every one is `<headline> #tags @mentions` + a hook line + the link. The hook
varies well ("Who's supplying whom", "How we read the rivalry", "See who's
consolidating" — this part is genuinely good, don't touch it) but the body
itself never explains anything.

```sql
select left(content,400) from "Post"
where "integrationId" in ('cmpd49hxe0001n076cwi113lo','cmocawx900003pv7rml68uos4')
and state='PUBLISHED' order by "createdAt" desc limit 6;
```

Two consequences worth naming plainly:

1. **A reader gets zero reasoning without clicking through.** The one thing
   that would make a post itself worth engaging with — *why does this
   matter* — is locked behind the deep link, every time.
2. **The `mechanism` field is sitting right there, unused, already in the
   payload this repo receives.** Every relationship on every card carries a
   `mechanism` string — a real, specific, already-written sentence. Sampled
   from the live export (`data/exports/cards.json`, read-only):

   > "ABB Robotics and NVIDIA co-published a white paper defining
   > 'Autonomous Versatile Robotics' (AVR) as a new industry benchmark,
   > building on their strategic partnership."

   This repo already partially trusts this field — `card_to_graph.py`
   pulls it for the graph node's tooltip, clipped to **14 characters**
   (`_short_note`, `mechanism.split(".")[0][:14]` — "co-published a", a
   fragment, not a note). `compose_catalyst()` never reads it at all.

### Executive takeaways

1. **The composer's craft (hooks, hashtags, temporal framing, cadence) is
   already good — the raw material it's dressed around is thin.** Fixing
   that raw material is the highest-leverage, lowest-risk lever available,
   and it requires **zero changes to catalyst-knowledge-graph** — the data
   is already in the payload this repo reads.
2. **One field — `mechanism` — is the single biggest unlock.** Surfacing a
   trimmed `mechanism` sentence (not the 14-char fragment already in use
   elsewhere) turns "ABB and NVIDIA define new benchmark" into "...
   co-published a white paper defining a new autonomous-robotics standard,
   building on their partnership" — a concrete claim instead of a label.
   Deterministic, sourced, no LLM, no new risk — same design contract
   `compose_catalyst()` already holds itself to.
3. **Two sector-level stats are computed and completely unused**:
   `top_chokepoint_entity` (most-connected entity, all-time) and
   `fastest_accelerating_relationship` (most common relationship type,
   last 14 days) — real, live numbers in every export, sitting in
   `stats{}`, referenced by zero code in this repo. Honest caveat: despite
   the names, these are coarse counts (no growth-ratio math, no baseline
   comparison) — pitch them as "state of the sector," not as a dramatic
   trend claim.
4. **The genuinely dramatic version of #3 — `graph_insights[]`
   ("NVIDIA: 12 new partnerships in 30 days, 3.2× prior quarter") — is
   real in the schema but not yet built.** catalyst-knowledge-graph's own
   `src/export.py` ships it as `"graph_insights": []  # populated when
   detectors land (Phase 1 W4)`. This is the highest-ceiling engagement
   lever found in this whole pass — a comparative, superlative,
   inherently-shareable claim — but it lives entirely on the other side of
   the line we're not crossing today. Documented here so it's on record as
   the #1 ask **for** that repo, not attempted **in** it.
5. **Backlog drain has an emergent side effect on the feed's voice.**
   `_temporal_frame()`'s "Back in mid August:" lead-in was designed as an
   occasional device for a stale item. With the backlog being drained
   newest-unposted-last (oldest first, per the existing selection order),
   it's currently the opening of *most* posts — the account can read as
   "always behind" rather than live. Not a bug in the mechanic itself
   (it's honest — the item really is old); the side effect of *how much*
   of the feed it now touches is the issue.
6. **The pasted engagement note (`docs/robotics.md`) names a
   real, distinct axis — replying into others' threads to borrow
   audience — but its specific claims don't clear Part 1's evidence bar.**
   "Free accounts get near-zero reach on links," "6×/15× Premium
   multiplier," exact numbers — no citations, contradicts nothing Part 1
   verified but isn't verified itself either. Treat the **structural idea**
   (the pipeline is 100% broadcast, 0% reply/engagement-with-others) as
   worth a real decision; treat the specific numbers as folklore until
   someone runs Part 1's kind of check on them. This is also a different
   kind of change than 1-5: it needs an editorial human in the loop
   (replying into strangers' threads isn't something to fully automate
   without judgment), not just a composer edit — scoped separately below.

### Step-by-step implementation plan

**Phase 1 — this repo only, no catalyst-knowledge-graph changes, ships fast:**

1. **Surface `mechanism` in `compose_catalyst()`.**
   `_top_relationship(card)` already exists and already ranks by
   confidence/evidence/impact (composer.py:119) — reuse it (don't
   re-derive "the top relationship" a second way). Add a
   `_mechanism_clause(card, max_chars=220)` that takes
   `_top_relationship(card).get("mechanism")`, cuts at a sentence boundary
   under the budget, and returns `None` if there's no relationship or no
   mechanism text (fail closed, exactly like `_relationship_hook`). Insert
   it in `compose_catalyst()` between the headline and the hashtags/hook —
   one new sentence, not a rewrite of the headline. Verify with
   `make post-preview TIER=arboryx.robotics` before touching `--push`;
   spot-check 5-10 previews for sentence-boundary truncation quality.
2. **Finish the confidence gate.** It's already designed
   (`robotics.md` §"Optional feature") and never built —
   add `CONFIDENCE_GATE_ENABLED`/`CONFIDENCE_GATE_MIN` to `config_loader.py`,
   gate the newest-unposted scan in `daily.py` on the card's max relationship
   confidence when the tier has the signal. Default **OFF** — this is a
   quality floor to turn on deliberately, not a silent behavior change.
3. **A recurring "state of the sector" post**, same mold as the graph
   poster (own `--kind`, own schedule row in `channels.conf`, deterministic
   template, no LLM): pull `stats.top_chokepoint_entity` +
   `fastest_accelerating_relationship` from the export, once a week. Keep
   the copy honest per takeaway #3 ("NVIDIA remains robotics' most-connected
   name" / "Partnership announcements are outpacing every other deal type
   this fortnight") — don't imply a trend calculation that isn't there.
4. **Ease off "Back in <when>:" dominance.** Two independent levers, pick
   one to start: (a) in the daily selection, interleave a recent item
   before the oldest backlog item when both are ready, so the feed isn't
   100% retrospective while backlog drains; or (b) if the backlog is close
   to drained, just let it finish — check `pending_ids_for()`'s count for
   `arboryx.robotics` first, this might resolve itself in weeks without a
   code change.
5. **Thread-part self-containment** (low priority, low effort): when
   `split_for_thread` produces >1 part for a channel, prefix parts after
   the first with the entity name so a part seen out of context still says
   what it's about. One line in `split_for_thread` or at the call site.

**Phase 2 — proposed for catalyst-knowledge-graph, not built here:**

6. Build the `graph_insights[]` detectors that repo's own
   `technical_spec.md` already specs (chokepoint growth-ratio, narrative
   velocity vs. prior period) — the highest-ceiling item in this whole
   analysis, already designed, just not implemented. Hand this doc's
   §Executive-takeaways-4 to whoever owns that repo's backlog.
7. Optional, lower priority once Phase 1.1 ships: richer `share.linkedin_text`
   at the source (a deterministic `mechanism`-based line, not an LLM
   rewrite) — mostly superseded by doing it in `compose_catalyst()` instead,
   which needed no cross-repo coordination. Only worth revisiting if other
   consumers of `share.*` (outside this repo) would also benefit.

**Phase 3 — a product decision, not a sprint item:**

8. Whether to build a reply/engagement-with-others capability at all. Real
   axis, real potential, genuinely different risk profile (this repo posts
   to its own accounts today; replying means interacting with other
   people's content, which needs an editorial policy — what counts as
   "genuinely helpful," how to avoid looking like reach-farming under the
   same X rule Part 1 already found) before any automation. If this is
   wanted, treat it as its own design doc with the same adversarial-
   verification rigor Part 1 used for the specific claims — not as an
   extension of Phase 1's checklist.

### Applying this to Simmer / Matrix later

Once Phase 1 is proven on robotics, the same pattern generalizes:
- Simmer/Matrix's `compose_simmer()`/`compose_matrix()` already synthesize
  real numbers into text (IV%, VRP, composite score, tag-derived plain-
  English clauses) — they're actually ahead of robotics' pre-Phase-1 state
  in this one respect (see `docs/simmer_integration.md` §Text/copy,
  `docs/matrix_integration.md` §Text/copy). The open question for those two
  is less "surface a hidden mechanism field" (there isn't an equivalent
  today) and more Phase 1's other levers: a confidence/significance floor
  (Matrix already has one — the min-gap safety net; Simmer doesn't), and
  whether either would benefit from an occasional "state of the book"
  digest post the way robotics' graph poster and this doc's §3 sector-stats
  idea do.

---

## Design: per-channel imagery policy (X link-card / LinkedIn native image)

_Source: `docs/design-per-channel-imagery.md`_
**Status: PROPOSED — not implemented.** Drafted 2026-07-05 from the gap
analysis between this repo and catalyst-knowledge-graph's
`tools/robotics-social` container (see that repo's `docs/workbench.md`,
entries 2026-07-05*).

---

### Why

LinkedIn demoted **organic link posts** to a compact thumbnail in 2024 —
og:image size/quality no longer matters; the feed shows a tiny thumb next
to the text no matter what. X still renders full-width
`summary_large_image` link cards, and robotics.arboryx.ai now serves
per-card server-rendered og pages (`/card/{card_id}` → 2400×1260 PNG with
a cache-busting `?g=<gcs-generation>` image URL), verified working on X
and in LinkedIn's Post Inspector.

So the winning strategy diverges per platform:

| Channel | Strategy | Why |
|---|---|---|
| X | **No media attached.** Deep link in text; X renders the og link card. | Proven working; link card is full-width and clickable. |
| LinkedIn | **Attach the card PNG natively** + deep link in the text. | Native image posts get the big view; link previews don't. |

Today the pipeline decides imagery **once per post, not per platform**
(`src/lib/funnel.py` — `let_platform_render_link_card` applies to every
channel the post fans out to). That single decision point is the gap.

### What changes

#### 1. Imagery policy becomes per-channel

New tier.config key, additive and backward-compatible:

```
# Per-channel imagery. Values: link_card | attach | inherit (default).
# Unlisted channels fall back to the existing single-decision behavior
# (LET_PLATFORM_RENDER_LINK_CARD + imagery ladder).
IMAGERY_POLICY_X="link_card"
IMAGERY_POLICY_LINKEDIN="attach"
```

- `link_card` — never attach media on this channel; requires a deep link
  in the text (if the item has no deep link, fall back to `attach` so the
  post isn't naked).
- `attach` — run the existing imagery ladder (explicit → KG screenshot →
  entity graph → branded card → LLM image) and attach the result on this
  channel only.
- `inherit` / key absent — current behavior, unchanged. **Every existing
  tier keeps working with zero config edits.**

#### 2. Where it lands in code (no new modules)

- `src/lib/config_loader.py` — parse `IMAGERY_POLICY_<CHANNEL>` keys into
  `tier.imagery_policy: dict[channel, str]`, inheriting parent → child
  like other keys.
- `src/lib/imagery.py` — `pick_image(...)` gains a `policy` argument;
  `let_platform_render_link_card` consults the per-channel policy instead
  of the global flag when a policy exists for the channel.
- `bin/daily.py` — already dispatches **one `create_post` per
  integration id**; pass the channel's resolved policy so the media list
  differs per call. Media is still uploaded **once** and reused for every
  `attach` channel.
- `bin/post.py` — currently fans out to all integrations in a single
  `create_post` call. When any per-channel policy is set for the tier,
  split into per-integration calls like daily.py (also removes the
  long-standing asymmetry between the two entry points).
- `src/lib/postiz_client.py` — no changes; it already supports media (or
  none) per call.

#### 3. Content is still composed once

Text, hashtags, deep link, thread splitting: unchanged, one composition
per item (content cache still guarantees preview == publish). Only the
`image[]` list on each per-integration Postiz call differs.

#### 4. Card PNG source for the robotics tier

The LinkedIn `attach` path for `arboryx.robotics` uses the KG card PNG.
Resolution order:

1. Local `../catalyst-knowledge-graph/data/exports/card_images/{card_id}.png`
   (bind-mounted sibling — the normal local case).
2. `https://robotics.arboryx.ai/card-img/{card_id}.png` (public, served by
   robotics-og from the private bucket) — download to
   `data/imagery_cache/`, hash-keyed like other imagery.

If neither resolves, LinkedIn falls back to `link_card` for that item
(post still goes out; compact thumb is the degraded mode, not a failure).

#### 5. Manual queue + confirmation unchanged

Per-channel dispatch already isolates failures; `manual-post-queue.md`
entries now record which imagery policy applied so a human reposting by
hand knows whether to attach the image.

### Optional feature: KG confidence gate (ported from robotics-social)

The retired container selected cards by relationship confidence. Worth
keeping as an **opt-in** selection filter:

```
# Skip items whose max relationship confidence is below the threshold.
# OFF by default — daily.py keeps posting the newest unposted item.
CONFIDENCE_GATE_ENABLED="false"
CONFIDENCE_GATE_MIN="0.75"
```

- Applies only to tiers whose items carry a confidence signal (robotics
  cards: max relationship `confidence` from the Firestore doc /
  DuckDB join). Tiers without the signal ignore the gate.
- When ON, daily.py's newest-unposted scan skips below-threshold items
  (they stay unposted — a later confidence revision can resurrect them).
- Default **OFF**: cadence stays "1 newest item per tier per day",
  identical to today.

### Explicit non-goals

- **No fixing `tools/robotics-social`** in catalyst-knowledge-graph. It
  never spoke the real Postiz API (wrong endpoints, auth, payloads) and
  duplicates what this repo does properly. It stays dormant; the KG repo's
  `robotics-social-daily` Cloud Scheduler job stays paused. Retirement is
  a roadmap decision, not part of this change.
- No per-platform *text* divergence (same copy everywhere; only media
  differs).
- No analytics pull (was never implemented anywhere; separate ticket).
- Cloud/prod wiring. This design is local-first: cron + `make post` as
  today. If posting later moves to cloud, that's a separate design on top
  of this one.

### Acceptance checklist (when implemented)

- [ ] Tier without any `IMAGERY_POLICY_*` keys behaves byte-identically to
      today (regression: arboryx parent tier).
- [ ] robotics tier, X channel: post has deep link, **no** `image[]` in
      the Postiz payload; X renders the og card.
- [ ] robotics tier, LinkedIn channel: post has `image[]` with the card
      PNG (`{id, path}` pair) + deep link in text; LinkedIn shows the
      native image post.
- [ ] Missing PNG → LinkedIn degrades to link_card, run does not fail.
- [ ] `--dry-run`/preview shows the per-channel imagery decision.
- [ ] Confidence gate OFF: selection identical to today. ON with 0.75:
      low-confidence robotics cards skipped, not marked posted.

---

## Engagement watcher — spec (not built yet)

_Source: `docs/engagement-watcher.md`_
**Status:** DESIGN ONLY, 2026-09-24. Nothing in this doc is implemented.
**Owner:** soljet-postiz (this repo) — the watcher itself.
**Consumer:** `arboryx-admin` (sibling repo) — the queue UI + notifications.
See `../arboryx-admin/docs/reply-queue-spec.md` for that side.

### Why this exists, and why it's a queue, not a bot

Phase 3 of `docs/robotics.md` asked "should we build reply/
engagement automation." Checked against both platforms' current policy
(2026-09-24):

- **X**: since 2026-02-23, the API only permits a reply when the original
  post's author has explicitly **summoned** the replying account. Posting a
  cold reply to someone else's post via API is against X's own stated
  policy, not just costly.
- **LinkedIn**: 2026 API restrictions broadly push third-party automation
  of comments toward manual-only engagement.

So: **no auto-posting, on either channel, ever, for this feature.** The
watcher's only job is to *find* things worth a human's attention and put
them in a queue. A person reads the queue and comments themselves, by hand,
logged into the real account. This sidesteps both platforms' restrictions
entirely — they're restricting *automated writes*, not a human being told
where to look.

### Scope, v1: comments on our own posts only

Three watcher scopes were discussed; only the first is in v1:

| Scope | v1? | Why |
|---|---|---|
| **Comments on posts we published** | **Yes** | Already-earned engagement, not cold outreach. Lowest effort (we already have the post IDs), lowest risk (replying to someone who replied to us first reads as normal community management, not reach-farming). |
| Posts from accounts our entity-handles follow/mention | No | Needs a relevance/scoring model to avoid flooding the queue with noise — its own project. |
| Sector-wide scanning for anything relevant | No | Same scoring problem, bigger; also the use case off-the-shelf social-listening SaaS (Brand24, Mention, Sprout Social) already covers reasonably well — evaluate buying before building this scope. |

v2/v3 (the other two rows) are out of scope for this doc. If pursued later,
they're additive: same queue, same UI, a different watcher module feeding it.

### Architecture: ONE shared watcher, not one per product

Every product (arboryx.robotics today; Simmer, Matrix, Facades, and future
branches like power-and-energy or ai-chips) already posts through the
**same Postiz instance** — confirmed live:

```sql
-- real query against postiz-postgres, 2026-09-24
SELECT name, "providerIdentifier", "customerId" FROM "Integration";
--  Arboryx.ai | linkedin-page | ab2d1389-...
--  Arboryx.ai | x             | ab2d1389-...
--  Simmer     | linkedin-page | be8049c0-...
--  Matrix     | linkedin-page | be8049c0-...
--  Torque     | linkedin-page | be8049c0-...
--  Facades.trade | linkedin-page | be8049c0-...
```

Products are already segmented by `customerId` in Postiz's own DB. The
watcher's core loop — "list our published posts, check each for new
comments, enqueue the new ones" — needs **zero product-specific knowledge**
to do that part: it's the same two Postiz tables (`Post`, `Integration`)
for every product.

**What DOES need to be per-product** is *context enrichment*, so a human
reading the queue sees "this is about the Agtonomy/Kubota card" rather than
a bare comment string. That's a thin, declarative config, not a code fork —
see "Per-product config" below.

**Recommendation: one container, in this repo's docker-compose stack,
config-driven per product.** Rationale:
- Avoids N deployments of near-identical polling logic.
- The one piece of real logic (call platform's read API, diff against what
  we've already queued, write to Firestore) is 100% shared.
- New products (a `power-and-energy` branch, say) add a config entry, not a
  new service.
- Counter-argument considered and rejected: "keep it per-product so it can
  use that product's KG for scoring." Not needed for v1 — v1 doesn't score
  or filter by relevance (there's nothing to score: EVERY comment on our own
  post is worth a human glance). Scoring only becomes necessary for the v2/v3
  scopes (follows / sector-wide), which are explicitly out of scope here and
  can revisit this decision when they're built.

### Data flow

```
┌─────────────────────────────────────────────────────────────┐
│ postiz-postgres (existing, shared)                           │
│   Post (state=PUBLISHED, releaseURL, integrationId)           │
│   Integration (providerIdentifier, token, customerId)         │
└───────────────────────────┬───────────────────────────────────┘
                            │ read-only SQL, same pattern as
                            │ bin/daily.py's _psql() helper
                            ▼
┌─────────────────────────────────────────────────────────────┐
│ engagement-watcher (NEW container, this repo)                 │
│  1. list PUBLISHED posts per product (by customerId), last N  │
│     days (configurable window — comments trickle in for       │
│     days after posting, don't stop watching at 24h)           │
│  2. per post: call the platform's OWN read API using the      │
│     Integration's stored token —                              │
│       LinkedIn: Social Actions API, GET comments on the share  │
│       X: GET /2/tweets/:id and expand replies (a READ, not     │
│          a reply — the summon restriction is on writes only)   │
│  3. diff against what's already in the Firestore queue         │
│     (dedupe on platform comment id)                             │
│  4. new comment → write a queue doc (schema below) + resolve   │
│     product context (headline/card_id from that product's      │
│     own posted_log.sqlite, keyed by the Post row's source)     │
└───────────────────────────┬───────────────────────────────────┘
                            │ Firestore writes
                            ▼
┌─────────────────────────────────────────────────────────────┐
│ Firestore: engagement_queue/{doc_id}   (NEW collection)        │
│  read + managed by arboryx-admin — see its own spec doc         │
└─────────────────────────────────────────────────────────────┘
```

### Per-product config (`ops/watcher/products.yaml`, sketch)

```yaml
- product: arboryx.robotics
  postiz_customer_id: ${POSTIZ_CUSTOMER_ID_ROBOTICS}
  context_source: sqlite            # reads data/posted_log.sqlite (this repo)
  context_tier: arboryx.robotics    # for card_id -> headline/link lookup
- product: simmer
  postiz_customer_id: ${POSTIZ_CUSTOMER_ID_FACADES}
  context_source: none              # no per-item context available yet; queue
                                     # item shows the post text itself, no headline
- product: matrix
  postiz_customer_id: ${POSTIZ_CUSTOMER_ID_FACADES}
  context_source: none
```

Adding a product = one new entry. `context_source: none` degrades
gracefully (queue item just shows the comment + our post text, no extra
card metadata) — never a hard failure for a product without a KG.

### Firestore queue schema (`engagement_queue/{doc_id}`)

```jsonc
{
  "product": "arboryx.robotics",
  "channel": "linkedin",                 // linkedin | x
  "our_post_id": "cmu8le3f400djpw8ez2ej1448",   // Postiz Post.id
  "our_post_url": "https://www.linkedin.com/feed/update/urn:li:share:...",
  "platform_comment_id": "...",          // dedupe key, per channel's own id shape
  "commenter_name": "Jane Doe",
  "commenter_profile_url": "https://linkedin.com/in/...",
  "comment_text": "Great point about Kubota's role here...",
  "comment_posted_at": "2026-09-24T10:15:00Z",
  "context": {                           // optional, from context_source
    "card_id": "ROB-082826-007",
    "headline": "Agtonomy Scales Physical AI Platform...",
    "card_url": "https://robotics.arboryx.ai/card/ROB-082826-007"
  },
  "status": "open",                      // open | replied | dismissed | expired
  "queued_at": "2026-09-24T10:20:00Z",
  "expires_at": "2026-09-26T10:20:00Z"   // queued_at + TTL, see below
}
```

### TTL / expiry

**Default 48 hours** from `queued_at`. Rationale: a comment reply reads as
genuine engagement only while the conversation is warm; a reply to a
2-week-old comment reads as noise (or worse, makes it obvious a human
wasn't actually watching). A daily cron (or the watcher's own poll loop)
flips `status: open` → `status: expired` past the TTL — never deleted
outright, kept for a "what did we miss" retro view in the admin UI.

Configurable per product later if 48h proves wrong for a slower-moving
product; hardcode it for v1, don't build a config knob for a number nobody
has validated yet.

### What this doc does NOT cover

- Scoring/ranking queue items (v1 has no scoring — every comment on our own
  post qualifies).
- The v2/v3 scopes (follows, sector-wide) — separate future doc if pursued.
- Notification delivery and the queue UI — `arboryx-admin`'s spec.
- LinkedIn/X API rate limits for the comment-read calls — needs measuring
  against real volume before this is built, not guessed here.

### Open questions before implementation

1. Does the existing LinkedIn integration token (already used for
   `linkedin_urn.py`'s org lookups) have the scope to read comments on our
   own shares, or does that need a different permission grant?
2. X's read API for replies still costs money per the pay-per-use model
   (`$0.005/read` per the 2026 pricing) — needs a monthly budget estimate
   once real comment volume is known.
3. Where does `docker-compose.yml` best host this — a new profile like
   `scheduler`/`scheduler-gcp`, polling on its own cron, or a long-running
   poll loop? Lean toward a cron-fired one-shot (matches every other job in
   this stack) over a persistent daemon, but not decided.

---

## Growth notes — X Premium, engagement (arboryx_boosting_engmt_txt)

_Source: `docs/arboryx_boosting_engmt_txt` (plain notes)_

~~~text
## 1. Why Your Posts Aren't Reaching People (The Algorithmic Truth)
X uses strict rules that automatically hold back unverified accounts:

* 
* The Premium Multiplier: X explicitly codes a visibility boost for paying users. Standard X Premium ($8/month) accounts get roughly 6x the reach, and Premium+ gets 15x the reach of free accounts. Without it, your standalone posts are fighting an uphill battle. [1, 3, 4] 
* The External Link Penalty: If you are putting links in your main posts (to a website, store, portfolio, or YouTube video), X is completely suppressing them. For free accounts, posts with external links get near-zero reach because X wants to keep users on its own platform. [2, 5] 
* The "For You" Feed Filter: The main feed defaults to showing content from accounts with high initial engagement or a verification badge. If a brand-new, unverified account simply posts a status update, the algorithm rarely even tests it on an audience. [1, 4, 6] 
* 

------------------------------
## 2. The Zero-Dollar Strategy: How to Build Reach for Free
You do not need money to grow, you just need to change your strategy from broadcasting to networking. Since the algorithm won't push your standalone posts, you must "borrow" other people's audiences using the Reply Strategy. [6, 7] 

* 
* Stop Posting on Your Own Timeline: Writing a post on an empty profile is a dead end. Instead, spend 90% of your time in the replies of big accounts.
* The High-Value Reply Method: Find 10 to 15 large, verified accounts in your industry or niche. Turn on notifications for them. The moment they post, drop a genuinely helpful, funny, or insightful comment. Do not spam or plug a product. If people like your reply, they will click your profile name and follow you.
* The "First Reply" Link Trick: If you absolutely must share a link to something, never put it in the main post. Write a compelling text-only post or share an image, and put the link in the very first reply underneath your own post.
* Write for Replies, Not Likes: When you do post, end with a question or a controversial (but polite) take that forces people to comment. The algorithm tracks replies much higher than passive likes. [2, 6, 7, 8, 9, 10, 11] 
* 

------------------------------
## 3. The Future Goal (When You Do Have Income)
Once your business starts bringing in money, you still do not need the $200/month Gold badge. [6] 
The standard X Premium Blue checkmark ($8/month) gives you the exact same algorithmic visibility advantages, prioritizes your replies at the top of comment sections, and stops the link-suppression penalty. Treat that $8 tier as a future business utility bill once you have a small cash flow, but ignore the Gold tier entirely until you are a massive enterprise. [2, 12] 
What kind of business, product, or content are you trying to promote? If you share your niche, I can help you brainstorm a few zero-dollar hook frameworks or list top accounts you should be replying to.
~~~

---

## Ripple posts (mini graph + chain takeaway) — how it works

_Added 2026-12-02. Plan and status: `docs/open_items.md` Robotics §B._ Kind `ripple` (`bin/daily.py --kind ripple`)
posts a catalyst's mini graph with a deterministic takeaway: `Ripple: A → B → C` (or `Knock-on: A → B`,
`The link: A vs B`), the mechanism CKG wrote for the far edge, an either/or question, CKG's hashtags and a link to
the Graph Explorer for the company in focus. Picker: cards that clear `RIPPLE_MIN_CONFIDENCE` (0.80), have ≥ 3
entities and a usable edge (not flagged / speculative / invalidated); new catalysts (last 3 days) first, then
the backlog; a company is not the subject again for `RIPPLE_COOLDOWN_DAYS` (21). Inferred links read "Possible …"
and never tag the far company. Image: `RENDER_GCS_MINI_PREFIX` (interim `graphs/`). Off by default
(`RIPPLE_POST_<CHANNEL>_ENABLED`).

`RIPPLE_REPLACES="card,graph"` (tier.config): the existing card/graph schedule slots post ripple instead — no schedule
change. Pool = catalysts not yet posted in any format; no eligible catalyst → the slot posts nothing. Switch
`RIPPLE_POST_LINKEDIN_ENABLED="false"` or empty `RIPPLE_REPLACES` to roll back to the old format.

`RIPPLE_IMAGE_SOURCE="render"` (tier.config; default `"bucket"`): the poster draws the chain-only mini graph itself
(`src/lib/ripple_image.py`, CKG's poster style, all evidence types, focused on the chain when a card has more than 6
companies) instead of reading CKG's image from `RENDER_GCS_MINI_PREFIX`.

`KG_IMAGES_ON_DEMAND="true"` (tier.config): CKG draws `/card-img/<id>.png` and `/graph-img/<id>.png` on request (cold start
~13–15 s). `src/lib/ckg_image.py` fetches them patiently (3 attempts × 30 s, backoff 3/6 s, PNG check; worst case ~1.7 min); every catalyst
counts as rendered (no bucket listing); an `attach` channel on such a tier never posts without its image (it retries on the
next fire). The rollback for `RIPPLE_IMAGE_SOURCE` ("bucket") fetches the graph URL on demand, not the bucket.

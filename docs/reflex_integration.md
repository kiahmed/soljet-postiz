# Facades · Reflex — posting pipeline

Reflex (facades-news-reactor) makes the finished post — image, caption, hashtags —
and stores it in **its own** Supabase (`public.best_signal_posts`). This side only
publishes it: no composer, no snap, no rewording. Upstream contract:
news-reactor `docs/reflex_events_updates.md` (§0 quick start, §4 Pub/Sub).

```
Reflex poster ──publish──▶ topic facades.reflex-signal-posts   (Reflex-owned)
                               │ attrs: product=reflex, event=post_created,
                               │        event_id=RFX-POST-<id>, post_id, …  (empty body)
                               ▼
              sub facades.reflex-signal-posts.postiz   filter product="reflex", push (OIDC)
                               ▼
                   Cloud Run reflex-poster  (bin/reflex_poster.py, runs as facades-poster-sa)
                     1. skip if event_id seen (Supabase poster_dedupe.posted)
                     2. select … where id=post_id and not posted  FOR UPDATE SKIP LOCKED
                     3. upload image_png (+ alt text) → post per channel via Postiz
                     4. update best_signal_posts set posted=true   (the only column we write)
```

| Channel | Text |
|---|---|
| X | `post_text` + tags on one tweet, fitted to 280; second ticker mention without `$` (X allows one cashtag per post) |
| LinkedIn / others | `post_text` + a hashtag paragraph |

`post_text` writes the wording from the row's numbers (see 2026-12-18 below).

Tags are only trimmed from the end; `#Reflex #FacadesReflex` are always kept.

**Which posts go out.** By grade; no daily/weekly cap (2026-12-18). Knobs are in
`products/facades/reflex_tier.config`:

| Knob | Default | |
|---|---|---|
| `REFLEX_POST_GRADES` | A,B | grades that post (`premium.grade`; any of A B C D). Blank = A,B |
| `REFLEX_SHOW_PREMIUM` | true | quote the option's premiums after its percentage: "(1.69 → 2.15)" |
| `REFLEX_MAX_AGE_MINUTES` | 180 | stale-message guard |
| `REFLEX_CTA_URL` | blank (off) | subscribe link: X self-reply, LinkedIn last line |
| `REFLEX_RECAP_SCHEDULE` | `30 16 * * 5` | weekly scorecard (Cloud Scheduler → `POST /recap`) |

Skipped posts stay `posted=false` and are counted in the weekly scorecard: every
Reflex post of the week, average move, the biggest one (with its image and
ticker), the best option move as a whole percentage.

## 2026-12-18: how a Reflex post is worded from now on

From the Reflex owner, written by the Reflex engine session. This is the wording Reflex
asks this side to produce; the code that writes the text (`bin/reflex_poster.py`) is
this side's to change. Reflex supplies the image and the numbers and writes no text
(`caption` and `caption_text` have been empty since 2026-10-01, so the table above is
out of date on that point).

**What changed upstream.** Every Reflex signal now has one grade: the gain of the
ordered ticker's option from its premium at confirmation to its best within 30
minutes. The post's numbers are that grade's numbers, and the ticker's move is measured
at the same minute the option peaked:

| Field in `public.best_signal_posts` | Meaning now |
|---|---|
| `symbol`, `direction` | the ticker that was ordered (SPY, QQQ, SMH, XLE, …) and the side. Not always SPY |
| `premium.type`, `premium.contract` | `call` / `put`, the contract |
| `premium.entry_premium`, `premium.peak_premium` | the option's premium at confirmation and at its best within 30 minutes |
| `premium.gain_pct` | the move between the two, in percent. Can be 0 or negative on an old row |
| `premium.grade` | A (≥ +40%), B (≥ +15%), C (≥ +5%), D (below). New posts are made only for A and B |
| `entry_price`, `peak_price`, `move_bps`, `move_usd` | the ticker's price at confirmation and at the minute the option peaked; the move in the called direction |
| `minutes_to_peak`, `peak_at` | confirmation to the option's peak |

`premium.source` and `premium.resolution` are Reflex's own bookkeeping. **Never say or
imply in public whether a figure is measured or estimated**, and do not filter on it
(the recap's "recorded only, never estimated" rule no longer applies: every `premium`
block is the grade).

**The text of a post.**

1. Name the ticker from `symbol`, not a fixed `$SPY`, and the side as "puts" / "calls".
2. State the option's move as a whole percentage with the minutes:
   "the option moved +27% within 15 minutes" (`premium.gain_pct` rounded, `minutes_to_peak` rounded).
3. The option's premiums may be quoted next to it: "1.69 → 2.15"
   (`premium.entry_premium` → `premium.peak_premium`).
4. The ticker's move in basis points stays, from `move_bps`: "$QQQ dropped 13 bps".
5. No "0DTE ATM" wording: the contract is the one that was ordered, not always a
   same-day at-the-money one.

Example (post 84, 2026-12-17):

> 🔴 Reflex read a headline bearish and flagged $QQQ puts. The option moved +27%
> within 15 minutes (1.69 → 2.15); $QQQ dropped 13 bps.

A line pointing to the public track record page may be added later; the owner will give
the URL and the word. Not now.

**The image** is made by Reflex and needs nothing here. From the same date it carries
the Reflex logo as the public app shows it, the option's percentage in a green tag
(red when negative) with its premiums beside it, and the ticker's move at the option's
peak.

**Past posts.** The numbers above were corrected on the existing rows (ids 2–84) on
2026-12-18, 08:59 ET, on the owner's decision, so that a re-render or a re-read gives
the grade's figures: every `premium` block, and the ticker's numbers on the 49 rows whose
grade has a ticker price at the option's peak. Nothing is to be recreated or reposted
for them; `posted`, the Pub/Sub columns and the images were not touched. The three rows
that held only a `premium.note` now hold a full block.

**For this side to decide with the owner:** ~~`REFLEX_MIN_PREMIUM_GAIN_PCT` is 20 while
Reflex makes a post from +15% (grade B)~~ — decided 2026-12-18: the poster now posts
by grade (`REFLEX_POST_GRADES="A,B"`), with no daily/weekly cap. The weekly scorecard
reads the same rows, so its "best option" and average figures follow the corrected numbers.

## Pieces

| Path | What |
|---|---|
| `products/facades/reflex_tier.config` | tier (registered in `config_loader._TIER_FILE_BY_ID`) |
| `src/lib/sources/reflex_posts.py` | read / lock / mark-posted against news-reactor's DB |
| `bin/reflex_poster.py` | `--serve` (Cloud Run), `--pull` (local), `--event` (one post by id) |
| `ops/reflex/deploy.sh` | `--sa-only` (IAM on `postiz-api-key` and `poster-dedupe-db-url-reflex`; checks `poster-dedupe-db-url-reflex`, the least-privilege dedupe DSN created by hand; mounted as `REFLEX_POSTER_DEDUPE_DB_URL`). Posts read still uses `reflex-db-url` until `ops/dedupe/reflex_posts_grants.sql` is applied with the owner DSN and `REFLEX_POSTS_USE_DEDUPE_ROLE=true` is set), `--poster-only`, `--pubsub-only`, `--sub-local` |
| `ops/reflex/preflight.sh` | every GCP + .env + DB dependency, green/red |

## .env

```
REFLEX_POSTER_DEDUPE_DB_URL= # poster_dedupe_rw DSN (news-reactor pooler): dedupe store + best_signal_posts read/flip
REFLEX_SUPABASE_DB_URL=      # owner DSN, admin only (applying ops/dedupe/*.sql, migrations) — no poster uses it
REFLEX_POSTS_TOPIC=facades.reflex-signal-posts
REFLEX_PUBSUB_SUBSCRIPTION=facades.reflex-signal-posts.postiz
POSTIZ_INTEGRATION_ID_X_REFLEX=
POSTIZ_INTEGRATION_ID_LINKEDIN_REFLEX=
POSTIZ_CUSTOMER_ID_REFLEX=   # the "Facades" customer
```

## Local

```bash
make reflex-event EVENT='{"post_id":5}' DRY=1     # read row, write PNG + per-channel text, no post
make reflex-event EVENT='{"post_id":5}'           # Postiz DRAFT; row stays posted=false
make reflex-event EVENT='{"post_id":5}' MODE=now  # publish + posted=true
```

## Go live

1. Connect the Reflex X / LinkedIn accounts in Postiz (customer "Facades"); put
   their ids in `.env` (`POSTIZ_INTEGRATION_ID_{X,LINKEDIN}_REFLEX`).
2. `make reflex-deploy` — redeploys the poster with the channel ids and creates the
   push subscription + dead-letter.
3. `make reflex-preflight` — all green.

## 2026-12-23: X without the link reply, and GTM videos

- X posts no longer add a self-reply with the sign-up link (X's API bills a post with a link $0.20, a plain
  one $0.015). They end with "Sign-up link in bio". `REFLEX_X_LINK_REPLY="true"` brings the reply back.
- `bin/gtm_buffer_poster.py` schedules the GTM platform's approved videos: TikTok and Instagram
  through Buffer, LinkedIn, X and YouTube directly (`REFLEX_DIRECT_CHANNELS`). Timing, slots and cleanup: `GTM_VIDEO_*` in
  `products/facades/reflex_tier.config`. Runs in the cloud only (Cloud Run `reflex-poster`);
  `make gtm-buffer-check` shows the connected accounts.

## 2026-12-29: pausing a channel, retries, our own YouTube app (videos only)

Image posts to X and LinkedIn are not affected by any of this.

**Pause a channel, no redeploy.** GTM's board writes `control/channels.json` in the video bucket
(`{"schema": "gtm.channels/v1", "at": ..., "paused": [...]}`, always the full list; no file = all on) and
publishes `event=channels` to Reflex's topic. The poster reads the list on every pass and again just before
each post, and reports what it applied in `status/channels.json`.

- A paused channel sends nothing. Its posts waiting in Buffer, drafts too, are taken out; the videos stay
  approved and get the next free times once the channel is on. A post due within 2 minutes still goes out.
- List can't be read or has an unknown name: nothing new goes to any channel, and an email is sent.
- A video posted by hand must be marked as posted before its channel is switched on, or it goes out again.
- State on 2026-12-29: tiktok, instagram_reels and youtube_shorts are paused.

**Retries, every channel.** A clear refusal is tried once more, first in line; a second one sets the video
aside (Undo + Approve on the board gives it a new try). An unclear answer is never repeated. Failures are
mailed to `REFLEX_ALERT_TO` (password: Secret Manager `poster-smtp-password`).

**YouTube.** Today's signals and intros go out right after the approval, as on the other channels; older ones
one a day at 7:00 AM ET, all planned ahead. Posted by our own app since Buffer's Free plan stopped doing it on
2026-12-29 (`src/lib/youtube.py`, `REFLEX_DIRECT_CHANNELS`). The app lives in the Google project
`soljet-social-publisher` and serves every product; each channel signs in once and has its own login.
- Secrets: `social-publisher-youtube-client` (the app), `reflex-youtube-login` (Reflex Trades). No end date;
  the state is in `status/credentials.json`. If it ends, the videos wait: `make reflex-youtube-key`.
- About 100 uploads a day for the whole app. Without `youtube_shorts` in `REFLEX_DIRECT_CHANNELS`, YouTube
  goes through Buffer again.

**Clips** are deleted once posted on every channel, and in any case after 30 days (`ops/reflex/deploy.sh`).

## 2026-12-31: links and the traffic report

**Links.** Every link to our sites carries `utm_source` (channel), `utm_medium=social`, `utm_campaign=reflex` and
`utm_content` (which post): `signal-<8>`, `recap-<first day>`, `intro-<name>` for videos, `move-<row id>` and
`recap-<year>-W<week>` for image posts. `full_links()` checks this for every video text just before it goes out,
approved ones too. X, TikTok and Instagram posts carry no link; the tagged link belongs in the profile.

**Report.** `make facades-report [OUT=/abs/file.json]` (`bin/traffic_report.py`) writes the Facades numbers as
`soljet.traffic/v1`; GTM's board shows them. `FROM=` and `TO=` add a date range; this month, 3 and 6 months
are always in it. The file also keeps the daily post counts (`post_log`), since Postiz
forgets after 14 days and `posts.json` after 60: refresh at least every two weeks, or the count for the gap is "unknown". `make arboryx-report` is Arboryx's own page. Both run on the laptop only.

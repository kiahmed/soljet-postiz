# Postiz operator targets. Thin wrappers over the existing *.sh scripts,
# docker-compose, and the daily poster (bin/daily.py). Run `make` for the list.
.DEFAULT_GOAL := help
.PHONY: postiz-image gtm-buffer-check gtm-postiz-ro reflex-backfill-preview reflex-backfill-up reflex-backfill-status reflex-backfill-logs reflex-backfill-down help venv postiz-export postiz-import postiz-uploads deploy status update down clean clean-stopped clean-deep logs \
        ps restart heal heal-check check post post-preview regenerate insights-post manual-queue post-status facades-report arboryx-report \
        social-status social-cache social-cache-list social-cache-clean social-cache-update \
        scheduler-up scheduler-down scheduler-restart scheduler-logs scheduler-run scheduler-show \
        tunnel-up tunnel-check tunnel-down \
        simmer-preflight simmer-e2e simmer-poster simmer-sub-local simmer-serve simmer-event simmer-deploy \
        matrix-preflight matrix-poster matrix-sub-local matrix-serve matrix-event matrix-deploy \
        reflex-preflight reflex-poster reflex-sub-local reflex-serve reflex-event reflex-recap reflex-deploy reflex-linkedin-key reflex-x-key reflex-youtube-key \
        reddit-deploy \
        worktree-clean _notmain commit push pr ship

# --- typo guard: reject unknown KEY=val on the command line (not a help section)
# `make post-preview OLDERST=1` silently ignored the typo and posted the NEWEST
# card. Catch it: any command-line variable not in this allowlist aborts.
KNOWN_VARS := OLDEST CHANNEL TIER FORCE MISSING COUNT DELAY READY WATCH POLL m DRY FILE UPLOADS \
              KEEP MODE EVENT PART SUB KIND WEEKS OUT FROM TO
_cmdline_vars := $(foreach kv,$(MAKEOVERRIDES),$(firstword $(subst =, ,$(kv))))
_unknown_vars := $(filter-out $(KNOWN_VARS),$(_cmdline_vars))
ifneq ($(_unknown_vars),)
$(error unknown option(s): $(_unknown_vars) — valid knobs are: $(KNOWN_VARS). Check spelling (e.g. OLDEST, not OLDERST))
endif

# facades-report reads these from its environment: they come from a request on GTM's board and must
# never be part of a shell command. No $ either, or make itself would run a $(shell ...) in them.
ifneq ($(findstring $$,$(value OUT)$(value FROM)$(value TO)),)
$(error OUT, FROM and TO can't contain a dollar sign)
endif

# --- python interpreter -------------------------------------------------------
# bin/*.py import the src/ chain (duckdb, pandas, google-cloud-*, openai, Pillow
# from requirements.txt). Prefer the project venv; fall back to system python3
# so machines that install the deps system-wide are unaffected. Run `make venv`
# once on a fresh checkout to create .venv.
PYTHON := $(shell [ -x .venv/bin/python3 ] && echo .venv/bin/python3 || echo python3)

# ---- setup (once per machine, and when moving to a new one) --------------
venv:           ## Create .venv and install Python deps (run once per checkout)
	python3 -m venv .venv || python3 -m venv .venv --without-pip
	.venv/bin/python -m ensurepip --upgrade 2>/dev/null || \
		curl -sS https://bootstrap.pypa.io/get-pip.py | .venv/bin/python
	.venv/bin/python -m pip install -U pip
	.venv/bin/python -m pip install -r requirements.txt

# The other half of a machine move. A git clone + .env carries NONE of this:
# the Postgres volume holds every connected channel and its OAuth tokens, and
# posted_log.sqlite is what stops a fresh machine reposting the whole backlog.
# Both targets need postgres only — they start it if it's down and stop it again
# afterwards, so they work on a torn-down stack mid-migration.
postiz-export:  ## Dump Postiz DB (channels/tokens/history) + posted_log to data/postiz_export [UPLOADS=1]
	@./bin/postiz-data.sh export "UPLOADS=$(UPLOADS)"

postiz-import:  ## Restore that export on a new machine [FILE=<path>] [UPLOADS=1] [FORCE=1]
	@./bin/postiz-data.sh import "FILE=$(FILE)" "UPLOADS=$(UPLOADS)" "FORCE=$(FORCE)"

# Media only, no DB touched — for when the DB is already imported but images 404.
postiz-uploads: ## Reload the /uploads volume from postiz-uploads.tar.gz [FILE=<path>]
	@./bin/postiz-data.sh uploads "FILE=$(FILE)"

# Reddit channel: Reddit no longer issues self-serve Data API keys, so it goes
# through a Devvit app (reddit-intg/soljet-postiz-intg) that Reddit hosts — a
# thin post/reply pass-through for every product's poster. Needs
# `npx devvit login` once; subs come from each tier.config's REDDIT_SUBREDDIT.
reddit-deploy:  ## Upload the Reddit Devvit app, set its key, install on every product's REDDIT_SUBREDDIT (DRY=1 to print) [PART=--devvit-only|--upload-only|--key-only|--install-only]
	@DRY=$(DRY) ./ops/reddit/deploy.sh $(PART)

# ---- stack lifecycle (reuse existing scripts) ----------------------------
deploy:         ## Pull images + start the whole stack, wait for health
	./deploy.sh

postiz-image:   ## Build our patched Postiz image (ops/postiz/Dockerfile); then: docker compose up -d --no-deps postiz
	docker build -t postiz-app:v2.23.0-soljet1 ops/postiz

update:         ## Pull latest images + recreate containers (self-heals backend)
	./update.sh

status:         ## docker compose ps + app/DB/Temporal health checks
	./status.sh

down:           ## Stop & remove containers (volumes preserved)
	./teardown.sh

clean:          ## Reclaim docker disk + drop staged content_cache card JSON
	./cleanup.sh
	@find data/content_cache -mindepth 2 -name '*.json' -type f -print -delete 2>/dev/null || true

clean-stopped:  ## clean + also remove stopped containers
	./cleanup.sh --stopped

clean-deep:     ## clean + prompt to remove unused tagged images
	./cleanup.sh --deep

ps:             ## Raw container list
	docker compose ps

logs:           ## Follow the postiz container log
	docker compose logs -f postiz

restart:        ## Restart just the postiz container
	docker compose restart postiz

# ---- connectivity healing (Temporal <-> Postiz workers) ------------------
heal:           ## Check Temporal+worker health, re-register if broken
	./bin/heal.sh

heal-check:     ## Report Temporal+worker health only (no restart); exit 1 if unhealthy
	./bin/heal.sh --check

# ---- daily posting -------------------------------------------------------
check:          ## Daily poster's view: worker pollers + each tier's channels
	$(PYTHON) bin/daily.py --check

# TIER= is REQUIRED for post / post-preview / regenerate — a run always targets
# exactly one named tier, never "all" (bin/daily.py refuses without it). Use
# `make check` for the tier-less overview.
# Optional knobs for ALL post targets below:
#   OLDEST=1               oldest unposted entry instead of newest
#   CHANNEL=linkedin|x     one channel only (default: all the tier's channels)
#   TIER=arboryx.robotics  REQUIRED — the one tier to operate on
#   KIND=card|graph|ripple 'card' (default) or the standalone catalyst-graph
#                          post (docs/robotics.md) — run this on its OWN
#                          schedule, not mixed into the same fire as KIND=card
_POSTOPTS = $(if $(OLDEST),--oldest)$(if $(COUNT), --count $(COUNT))$(if $(DELAY), --delay $(DELAY))$(if $(READY), --ready-only)$(if $(WATCH), --watch $(WATCH))$(if $(POLL), --poll $(POLL)) $(if $(CHANNEL),--channel $(CHANNEL)) $(if $(TIER),--tier $(TIER)) $(if $(KIND), --kind $(KIND))

post-preview:   ## Compose posts, DO NOT publish — TIER= required [OLDEST=1] [CHANNEL=] [KIND=card|graph|ripple]
	$(PYTHON) bin/daily.py $(_POSTOPTS)

regenerate:     ## Re-compose + re-stage (discard staged), no publish — TIER= required [OLDEST=1] [CHANNEL=] [KIND=card|graph|ripple]
	$(PYTHON) bin/daily.py --regenerate $(_POSTOPTS)

post:           ## Publish posts — TIER= required [COUNT=n] [DELAY=secs] [WATCH=2h] [OLDEST=1] [READY=1] [CHANNEL=] [KIND=card|graph|ripple]
	$(PYTHON) bin/daily.py --push $(_POSTOPTS)

insights-post:  ## Weekly sector-insights digest (kind=insights) — TIER= required [CHANNEL=]
	$(PYTHON) bin/graph_stats_post.py --push --mode now $(if $(TIER),--tier $(TIER)) $(if $(CHANNEL),--channel $(CHANNEL))

manual-queue:   ## Show posts awaiting a hand-post (failed/stuck channels)
	@cat data/manual-post-queue.md 2>/dev/null || echo "(manual queue is empty)"

post-status:    ## Posted vs available + PNG-rendered per tier [TIER=] [MISSING=1]
	@$(PYTHON) bin/post-status.py $(if $(TIER),--tier $(TIER)) $(if $(MISSING),--missing)

facades-report: ## Facades traffic (GA4 + post counts) -> JSON for GTM's board; fetches only what changed [OUT=/abs/file.json] [FROM=2026-11-01 TO=2026-11-15] [WEEKS=n]
	@$(PYTHON) bin/traffic_report.py

arboryx-report: ## Arboryx weekly traffic -> data/reports/arboryx.html [WEEKS=n]
	@$(PYTHON) bin/ga_weekly.py $(if $(WEEKS),--weeks $(WEEKS))

social-status:  ## Per-channel auth/connection health + last error (Postiz store) [TIER=]
	@$(PYTHON) bin/social-status.py $(if $(TIER),--tier $(TIER))

# Handle→URN cache tools. The operation is in the target NAME (not a positional
# word) on purpose: a bare `update` goal would collide with the `make update`
# stack target. Args are <channel> then a free-form <entity...> (case-insensitive).
social-cache:        ## Handle→URN cache tools — see social-cache-{list,clean,update}
	@$(PYTHON) bin/social-cache.py

social-cache-list:   ## List cached handle→URN entries (usage: make social-cache-list <channel> [entity...])
	@$(PYTHON) bin/social-cache.py list $(filter-out $@,$(MAKECMDGOALS))

social-cache-clean:  ## Drop matching entries so they re-resolve (usage: make social-cache-clean <channel> <entity...>)
	@$(PYTHON) bin/social-cache.py delete $(filter-out $@,$(MAKECMDGOALS))

social-cache-update: ## Re-resolve matching entries live (usage: make social-cache-update <channel> <entity...>)
	@$(PYTHON) bin/social-cache.py update $(filter-out $@,$(MAKECMDGOALS))

# ---- Facades · Simmer (event-driven product; bin/simmer_poster.py) ------
# No scheduler: the Simmer engine publishes state-change events to Pub/Sub and
# the poster (Cloud Run in prod) consumes them. These targets are for local
# work. See ops/simmer/README.md.
simmer-preflight:   ## Check every GCP + .env dependency for Simmer (green OK / red FAIL). ops/simmer/preflight.sh <product> for others.
	@./ops/simmer/preflight.sh simmer

simmer-e2e:         ## Full local e2e: Pub/Sub emulator + stubs + real Postiz DRAFTs [--keep]
	@./ops/simmer/dev/run-e2e.sh $(if $(KEEP),--keep)

simmer-poster:      ## Run the poster as a local Pub/Sub PULL drain [MODE=draft|now] [DRY=1] [SUB=<subscription>]
	$(PYTHON) bin/simmer_poster.py --pull --mode $(or $(MODE),draft) $(if $(DRY),--dry-run) $(if $(SUB),--sub $(SUB))

simmer-sub-local:   ## Create a PULL subscription on the real facades.ticker-events topic for local validation (DRY=1 to print)
	@DRY=$(DRY) ./ops/simmer/deploy.sh simmer --sub-local

simmer-serve:       ## Run the poster HTTP push server (Cloud Run entrypoint) [MODE=] [DRY=1]
	$(PYTHON) bin/simmer_poster.py --serve --mode $(or $(MODE),draft) $(if $(DRY),--dry-run)

simmer-event:       ## Process one inline event (usage: make simmer-event EVENT='{"product":"simmer",...}') [MODE=] [DRY=1]
	$(PYTHON) bin/simmer_poster.py --event '$(EVENT)' --mode $(or $(MODE),draft) $(if $(DRY),--dry-run)

simmer-deploy:      ## Provision Simmer's Cloud Run + Pub/Sub on GCP (DRY=1 to print) [PART=--sa-only|--snap-only|--poster-only|--pubsub-only|--sub-local]
	@DRY=$(DRY) ./ops/simmer/deploy.sh simmer $(PART)

# ---- Facades · Matrix (event-driven product; bin/matrix_poster.py) ------
# Own topic (facades.matrix-events), own poster/snap containers — NOT a
# --product flag on the Simmer targets above. See docs/matrix_integration.md.
matrix-preflight:   ## Check every GCP + .env dependency for Matrix (green OK / red FAIL)
	@./ops/matrix/preflight.sh matrix

matrix-poster:      ## Run the poster as a local Pub/Sub PULL drain [MODE=draft|now] [DRY=1] [SUB=<subscription>]
	$(PYTHON) bin/matrix_poster.py --pull --mode $(or $(MODE),draft) $(if $(DRY),--dry-run) $(if $(SUB),--sub $(SUB))

matrix-sub-local:   ## Create a PULL subscription on the real facades.matrix-events topic for local validation (DRY=1 to print)
	@DRY=$(DRY) ./ops/matrix/deploy.sh matrix --sub-local

matrix-serve:       ## Run the poster HTTP push server (Cloud Run entrypoint) [MODE=] [DRY=1]
	$(PYTHON) bin/matrix_poster.py --serve --mode $(or $(MODE),draft) $(if $(DRY),--dry-run)

matrix-event:       ## Process one inline event (usage: make matrix-event EVENT='{"product":"matrix",...}') [MODE=] [DRY=1]
	$(PYTHON) bin/matrix_poster.py --event '$(EVENT)' --mode $(or $(MODE),draft) $(if $(DRY),--dry-run)

matrix-deploy:      ## Provision Matrix's Cloud Run + Pub/Sub on GCP (DRY=1 to print) [PART=--sa-only|--snap-only|--poster-only|--pubsub-only|--sub-local]
	@DRY=$(DRY) ./ops/matrix/deploy.sh matrix $(PART)

# ---- Facades · Reflex (event-driven product; bin/reflex_poster.py) ------
# Publishes the finished post Reflex (facades-news-reactor) stores in its own
# Supabase — no compose, no snap. Reflex's topic facades.reflex-signal-posts;
# our sub facades.reflex-signal-posts.postiz. See docs/reflex_integration.md.
reflex-preflight:   ## Check every GCP + .env + news-reactor DB dependency for Reflex (green OK / red FAIL)
	@./ops/reflex/preflight.sh reflex

reflex-poster:      ## Run the poster as a local Pub/Sub PULL drain [MODE=draft|now] [DRY=1] [SUB=<subscription>]
	$(PYTHON) bin/reflex_poster.py --pull --mode $(or $(MODE),draft) $(if $(DRY),--dry-run) $(if $(SUB),--sub $(SUB))

reflex-sub-local:   ## Create a PULL subscription on Reflex's topic for local validation (DRY=1 to print)
	@DRY=$(DRY) ./ops/reflex/deploy.sh reflex --sub-local

reflex-serve:       ## Run the poster HTTP push server (Cloud Run entrypoint) [MODE=] [DRY=1]
	$(PYTHON) bin/reflex_poster.py --serve --mode $(or $(MODE),draft) $(if $(DRY),--dry-run)

reflex-event:       ## Publish one post by id (usage: make reflex-event EVENT='{"post_id":5}') [MODE=draft|now] [DRY=1]
	$(PYTHON) bin/reflex_poster.py --event '$(EVENT)' --mode $(or $(MODE),draft) $(if $(DRY),--dry-run)

reflex-recap:       ## Post the weekly scorecard now (Cloud Scheduler does it Fri 16:30 ET) [MODE=draft|now] [DRY=1]
	$(PYTHON) bin/reflex_poster.py --recap --mode $(or $(MODE),draft) $(if $(DRY),--dry-run)

reflex-deploy:      ## Provision Reflex's Cloud Run + Pub/Sub + recap job on GCP (DRY=1 to print) [PART=--sa-only|--poster-only|--pubsub-only|--recap-only|--sub-local]
	@DRY=$(DRY) ./ops/reflex/deploy.sh reflex $(PART)

reflex-linkedin-key: ## After reconnecting LinkedIn in Postiz: give the cloud the same login (no redeploy)
	@$(PYTHON) ops/reflex/copy_keys.py --apply linkedin

reflex-x-key:       ## Only if X access was reset and reconnected in Postiz: give the cloud the new X keys
	@$(PYTHON) ops/reflex/copy_keys.py --apply x

reflex-youtube-key: ## Only if YouTube says the login ended: sign the Reflex channel in to our app again
	@$(PYTHON) ops/youtube_login.py --handle @reflex_news_trades --store reflex-youtube-login

# ---- Reflex backfill (one-off, 2026-12-18): unposted A/B signals -> LinkedIn --
# A recap, then 6 posts/day (07:00-09:00 ET; day 1 starts now), straight to the
# LinkedIn API. dev-utils/reflex_backfill.py; state in data/reflex_backfill/.
reflex-backfill-preview: ## Print the backfill schedule + every post text (posts nothing)
	@$(PYTHON) dev-utils/reflex_backfill.py --preview

reflex-backfill-up:  ## Plan the backfill (once) and install its 5-min cron tick
	@$(PYTHON) dev-utils/reflex_backfill.py --plan
	@$(PYTHON) dev-utils/reflex_backfill.py --cron-install

reflex-backfill-status: ## Show the backfill schedule, what's posted, cron on/off
	@$(PYTHON) dev-utils/reflex_backfill.py --status

reflex-backfill-logs: ## Tail the backfill cron log
	@tail -n 40 -f data/reflex_backfill/cron.log

reflex-backfill-down: ## Remove the backfill cron tick (plan/state kept)
	@$(PYTHON) dev-utils/reflex_backfill.py --cron-remove

# ---- GTM videos -> Buffer (TikTok, Instagram Reels, YouTube Shorts) ---------
gtm-buffer-check:   ## Show which Buffer accounts are connected (posts nothing)
	@$(PYTHON) bin/gtm_buffer_poster.py

# ---- read-only Postiz access for other repos (ops/gtm/) --------------------
gtm-postiz-ro:      ## Create/rotate GTM's read-only Reflex view login; DSN -> TARGET_ENV (default GTM-platfrom/.env)
	@./ops/gtm/grant_postiz_reflex_ro.sh "$(or $(TARGET_ENV),/mnt/c/soljet_dev/GTM-platfrom/.env)"

# ---- daily scheduler (local cron OR GCP Cloud Scheduler) -----------------
# Backend is chosen by GCP_PROD_SCHEDULER in .env (disabled=local supercronic,
# enabled=GCP Cloud Scheduler + trigger sidecar). ops/scheduler/scheduler-ctl.sh
# dispatches; ops/scheduler/channels.conf is the one schedule both backends read.
scheduler-up:       ## Build & start the daily scheduler (local or GCP per flag)
	@./ops/scheduler/scheduler-ctl.sh up

scheduler-down:     ## Stop & remove the scheduler (local container or GCP jobs)
	@./ops/scheduler/scheduler-ctl.sh down

scheduler-restart:  ## Reload the schedule from channels.conf and restart
	@./ops/scheduler/scheduler-ctl.sh restart

scheduler-logs:     ## Follow the scheduler log (local container or GCP jobs)
	@./ops/scheduler/scheduler-ctl.sh logs

scheduler-run:      ## Fire one daily run NOW (test/manual)
	@./ops/scheduler/scheduler-ctl.sh run

social-pause:       ## Pause channel posting everywhere (usage: make social-pause CHANNEL=x[,linkedin])
	@test -n "$(CHANNEL)" || { echo 'usage: make social-pause CHANNEL=x[,linkedin]'; exit 2; }
	@./ops/scheduler/pause.sh pause "$(CHANNEL)"

social-resume:      ## Resume a paused channel (usage: make social-resume CHANNEL=x[,linkedin])
	@test -n "$(CHANNEL)" || { echo 'usage: make social-resume CHANNEL=x[,linkedin]'; exit 2; }
	@./ops/scheduler/pause.sh resume "$(CHANNEL)"

social-schedule:    ## Show each channel's schedule + paused/active state
	@./ops/scheduler/pause.sh status

scheduler-show:     ## Show the active schedule (local crontab, or decoded GCP jobs)
	@./ops/scheduler/scheduler-ctl.sh show

# ---- tunnel (cloudflared + the GCP scheduler-trigger listener) -----------
# These two come as a pair in GCP mode: cloudflared exposes trigger.arboryx.ai
# publicly, scheduler-trigger is the container behind it that actually receives
# Cloud Scheduler's calls. Local-only — never touches the GCP Cloud Scheduler
# job definitions or the Cloudflare tunnel route itself (that's scheduler-up/
# -down, which call gcloud/cf-provision). Use tunnel-down before migrating this
# stack to another machine; use tunnel-up on the new one.
tunnel-up:      ## Start cloudflared + the scheduler-trigger listener
	docker compose up -d cloudflared
	docker compose --profile scheduler-gcp up -d --build scheduler-trigger

tunnel-check:   ## Verify both are running AND actually reachable (local + public)
	@docker ps --filter "name=^cloudflared$$" --filter status=running -q | grep -q . \
	  && echo "  cloudflared        running" || echo "  cloudflared        NOT running"
	@docker ps --filter "name=^postiz-scheduler-trigger$$" --filter status=running -q | grep -q . \
	  && echo "  scheduler-trigger  running" || echo "  scheduler-trigger  NOT running"
	@docker exec postiz-scheduler-trigger sh -c \
	  'curl -s -o /dev/null -w "  local  /healthz    -> HTTP %{http_code}\n" --max-time 5 http://localhost:$${SCHEDULER_TRIGGER_PORT:-8090}/healthz || true' \
	  2>/dev/null || echo "  local  /healthz    -> unreachable (container not running?)"
	@curl -s -o /dev/null -w "  public /healthz    -> HTTP %{http_code}\n" --max-time 10 \
	  https://trigger.arboryx.ai/healthz || true

tunnel-down:    ## Stop + remove cloudflared and scheduler-trigger (GCP jobs untouched)
	docker compose --profile scheduler-gcp rm -sf scheduler-trigger
	docker compose rm -sf cloudflared

# ---- worktree cleanup ----------------------------------------------------
worktree-clean:     ## Remove a merged worktree, or (no name) return to main + delete branch (usage: make worktree-clean [<name>] [FORCE=1])
	@./bin/worktree-clean.sh "$(filter-out $@,$(MAKECMDGOALS))" "FORCE=$(FORCE)"

# Let args be positional (`make worktree-clean <name>`, `make ship <name>`,
# `make social-cache <op> <channel> <entity...>`): turn the trailing words into
# no-op goals so make doesn't error on them. Scoped to these targets only, so it
# never masks typos in other targets.
_POSGOAL_TARGETS := worktree-clean ship social-cache-list social-cache-clean social-cache-update
ifneq (,$(filter $(_POSGOAL_TARGETS),$(firstword $(MAKECMDGOALS))))
$(if $(filter-out $(_POSGOAL_TARGETS),$(MAKECMDGOALS)),\
     $(eval $(filter-out $(_POSGOAL_TARGETS),$(MAKECMDGOALS)):;@:))
endif

# ---- git workflow (run inside a worktree branch) -------------------------
# Guard: never commit/push/PR straight onto main.
_notmain:
	@test "$$(git rev-parse --abbrev-ref HEAD)" != main \
	  || { echo "refusing: you're on main — switch to a worktree branch"; exit 1; }

# commit/push/pr act on the current branch and refuse on main. `ship` is exempt:
# with no name it cuts its OWN ship/<stamp> branch from main first.
commit push pr: _notmain

commit:     ## Stage all + commit (usage: make commit m="message")
	@test -n "$(m)" || { echo 'usage: make commit m="your message"'; exit 2; }
	git add -A && git commit -m "$(m)"

push:       ## Push the current branch to origin (sets upstream)
	git push -u origin $$(git rev-parse --abbrev-ref HEAD)

pr:         ## Open a PR from the current branch (title/body auto-filled from commits)
	gh pr create --fill --base main --head $$(git rev-parse --abbrev-ref HEAD)

ship:       ## Push + open PR; from main cuts ship/<stamp> for you (usage: make ship m="message" | make ship <name>)
	@./bin/ship.sh "$(filter-out $@,$(MAKECMDGOALS))" "$(m)"

# ---- help ----------------------------------------------------------------
help:           ## Show this list, grouped by category
	@awk 'BEGIN{FS=":.*?## "} \
	  /^# ---- /{ h=$$0; sub(/^# ---- /,"",h); sub(/ -+$$/,"",h); printf "\n\033[1m%s\033[0m\n", h } \
	  /^[a-zA-Z0-9_-]+:.*?## /{ d=$$2; \
	      gsub(/\[[^]]*\]|<[^>]*>|[A-Za-z_]+="[^"]*"/, "\033[38;5;208m&\033[0m", d); \
	      printf "  \033[36m%-19s\033[0m %s\n", $$1, d }' $(MAKEFILE_LIST)

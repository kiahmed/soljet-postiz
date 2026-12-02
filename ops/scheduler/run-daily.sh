#!/usr/bin/env bash
# What the scheduler fires per run: heal the Temporal<->Postiz connectivity first
# (so posts don't queue into a void), then publish. daily.py has its own
# stuck-post safety net, so a non-zero heal isn't fatal.
#
# Called two ways:
#   run-daily.sh                             -> all enabled channels, knobs from env/.env
#   run-daily.sh CHANNEL COUNT DELAY TIER KIND -> one channel (the per-channel
#                                             daily run; both the local crontab
#                                             and the GCP trigger call it this way)
# Any positional arg may be '-' to fall through to the env/.env/default for it.
#
# Knob precedence: positional arg > real env var > .env > built-in default.
#   DAILY_POST_COUNT   cards per run   (default 1)
#   DAILY_POST_DELAY   between cards   (default 90; accepts 90 / 60m / 2h)
#   DAILY_POST_TIER    tier to post    (default arboryx.robotics; REQUIRED —
#                                       `make post` has no "all tiers" mode)
#   DAILY_POST_KIND    card | graph | ripple    (default card — the usual catalyst-card
#                                       post; graph = standalone catalyst-graph
#                                       post, docs/robotics.md)
#
# Cost note: X bills ~$0.20 per post, so COUNT is a money dial.
# Set SCHEDULER_DRY_RUN=1 to print the resolved `make post` line and exit
# (no heal, no posting) — used to test knob resolution without spending.
set -uo pipefail
cd /app 2>/dev/null || cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)" || exit 1

# Positional args (a literal '-' or empty means "not supplied here").
ARG_CHANNEL="${1:-}"; [ "$ARG_CHANNEL" = "-" ] && ARG_CHANNEL=""
ARG_COUNT="${2:-}";   [ "$ARG_COUNT"   = "-" ] && ARG_COUNT=""
ARG_DELAY="${3:-}";   [ "$ARG_DELAY"   = "-" ] && ARG_DELAY=""
ARG_TIER="${4:-}";    [ "$ARG_TIER"    = "-" ] && ARG_TIER=""
ARG_KIND="${5:-}";    [ "$ARG_KIND"    = "-" ] && ARG_KIND=""

# Read one var from .env without sourcing the whole file (values may hold
# spaces/quotes/#, which `source` would mangle or execute).
envget() {
  [ -f ./.env ] || return 0
  grep -E "^$1=" ./.env 2>/dev/null | tail -1 | cut -d= -f2- \
    | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/" -e 's/\r$//'
}

# GCP mode owns the schedule. When GCP_PROD_SCHEDULER=enabled the local cron
# stands down and lets the Cloud Scheduler -> trigger path drive — no need to
# tear down this container. The trigger sets SCHED_VIA_TRIGGER=1 so the run it
# kicks off is exempt from this guard.
if [ -z "${SCHED_VIA_TRIGGER:-}" ]; then
  case "$(envget GCP_PROD_SCHEDULER)" in
    enabled|true|1)
      echo "===== $(date -u +%FT%TZ) local cron standing down: GCP_PROD_SCHEDULER=enabled (GCP trigger drives) ====="
      exit 0 ;;
  esac
fi

COUNT="${ARG_COUNT:-${DAILY_POST_COUNT:-$(envget DAILY_POST_COUNT)}}"; COUNT="${COUNT:-1}"
DELAY="${ARG_DELAY:-${DAILY_POST_DELAY:-$(envget DAILY_POST_DELAY)}}"; DELAY="${DELAY:-90}"
CHANNEL="$ARG_CHANNEL"   # channel is per-run only; no env fallback (all-channels when empty)

# TIER is REQUIRED — `make post` refuses without one (no "all tiers" sweep).
# Precedence: positional arg > DAILY_POST_TIER env > .env > built-in default.
if [ -n "$ARG_TIER" ]; then TIER="$ARG_TIER"
elif [ -n "${DAILY_POST_TIER:-}" ]; then TIER="$DAILY_POST_TIER"
else TIER="$(envget DAILY_POST_TIER)"
     [ -z "$TIER" ] && TIER="arboryx.robotics"   # fallback so a bare fire still targets something
fi
[ -n "$TIER" ] || { echo "[error] no tier resolved — pass one as arg 4 or set DAILY_POST_TIER"; exit 2; }

KIND="${ARG_KIND:-${DAILY_POST_KIND:-$(envget DAILY_POST_KIND)}}"; KIND="${KIND:-card}"
case "$KIND" in card|graph|insights|ripple) : ;; *) echo "[warn] KIND='$KIND' not card|graph|insights|ripple — using card"; KIND=card;; esac

case "$COUNT" in ''|*[!0-9]*) echo "[warn] COUNT='$COUNT' not a number — using 1"; COUNT=1;; esac
case "$DELAY" in ''|*[!0-9smhd]*) echo "[warn] DELAY='$DELAY' not a duration — using 90"; DELAY=90;; esac

# The daily run always drains the OLDEST ready-rendered backlog first.
POST_ARGS=(READY=1 OLDEST=1 COUNT="$COUNT" DELAY="$DELAY" KIND="$KIND")
[ -n "$CHANNEL" ] && POST_ARGS+=(CHANNEL="$CHANNEL")
[ -n "$TIER" ]    && POST_ARGS+=(TIER="$TIER")

if [ "${SCHEDULER_DRY_RUN:-}" = "1" ]; then
  echo "[dry-run] channel=${CHANNEL:-<all enabled>} count=$COUNT delay=$DELAY tier=${TIER} kind=${KIND}"
  if [ "$KIND" = "insights" ]; then echo "[dry-run] make insights-post TIER=${TIER} CHANNEL=${CHANNEL}"
  else echo "[dry-run] make post ${POST_ARGS[*]}"; fi
  exit 0
fi

echo "===== daily run $(date -u +%FT%TZ)  channel=${CHANNEL:-<all>} tier=${TIER} kind=${KIND} ====="
case "${CHANNEL:-all}" in
  linkedin) COSTNOTE="(LinkedIn — free)" ;;
  *)        COSTNOTE="(~\$$(awk "BEGIN{printf \"%.2f\", $COUNT*0.20}") on X)" ;;
esac
echo "[config] COUNT=$COUNT DELAY=$DELAY  $COSTNOTE"
make heal || echo "[warn] heal returned non-zero — continuing; daily.py will flag any stuck posts"
if [ "$KIND" = "insights" ]; then
  # Weekly sector digest: one post per fire, no backlog to drain, so COUNT/
  # DELAY/OLDEST/READY don't apply (bin/graph_stats_post.py).
  INS_ARGS=(TIER="$TIER")
  [ -n "$CHANNEL" ] && INS_ARGS+=(CHANNEL="$CHANNEL")
  make insights-post "${INS_ARGS[@]}"
else
  make post "${POST_ARGS[@]}"
fi
echo "===== end     $(date -u +%FT%TZ) ====="

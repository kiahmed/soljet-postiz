#!/usr/bin/env bash
# Create/refresh the read-only Postiz role for GTM and hand its DSN over.
#   ops/gtm/grant_postiz_reflex_ro.sh <consumer .env path>
# Applies ops/gtm/postiz_reflex_ro.sql, sets a NEW random password (rotation =
# just run it again), and writes POSTIZ_READ_DSN / POSTIZ_MEDIA_BASE into the
# given .env (mode 600). The password is never printed.
# The DSN points at 127.0.0.1:${POSTIZ_RO_PORT:-5433} — postiz-postgres
# publishes 5432 there, localhost only (docker-compose.yaml).
set -euo pipefail
cd "$(dirname "$0")/../.."
target="${1:?usage: $0 <consumer .env path>}"
set -a; . ./.env; set +a
: "${POSTIZ_INTEGRATION_ID_LINKEDIN_REFLEX:?}" "${POSTIZ_INTEGRATION_ID_X_REFLEX:?}"
pg=(docker exec -i postiz-postgres psql -v ON_ERROR_STOP=1 -q -U "${POSTGRES_USER:-postiz-user}" -d "${POSTGRES_DB:-postiz-db-local}")

"${pg[@]}" -v li_id="$POSTIZ_INTEGRATION_ID_LINKEDIN_REFLEX" -v x_id="$POSTIZ_INTEGRATION_ID_X_REFLEX" \
  < ops/gtm/postiz_reflex_ro.sql

pw="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
# Password only ever on stdin (never argv/env: ps and docker inspect show those).
printf "\\set pw '%s'\nalter role gtm_reflex_ro login password :'pw';\n" "$pw" | "${pg[@]}"

dsn="postgresql://gtm_reflex_ro:${pw}@127.0.0.1:${POSTIZ_RO_PORT:-5433}/${POSTGRES_DB:-postiz-db-local}"
media="${FRONTEND_URL%/}/uploads"
touch "$target"; chmod 600 "$target"
GTM_DSN="$dsn" python3 - "$target" "$media" <<'EOF'
import os, sys
path, media = sys.argv[1:]
dsn = os.environ["GTM_DSN"]           # env, not argv: argv is world-readable in ps
keep = [l for l in open(path).read().splitlines()
        if not l.startswith(("POSTIZ_READ_DSN=", "POSTIZ_MEDIA_BASE="))]
keep += [f"POSTIZ_READ_DSN={dsn}", f"POSTIZ_MEDIA_BASE={media}"]
open(path, "w").write("\n".join(keep) + "\n")
EOF
echo "gtm_reflex_ro ready; POSTIZ_READ_DSN + POSTIZ_MEDIA_BASE written to $target"

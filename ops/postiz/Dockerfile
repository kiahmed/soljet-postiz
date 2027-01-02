# The Postiz we run: the original v2.23.0 image plus the patches below, nothing else.
# Build: make postiz-image   Use: POSTIZ_IMAGE=postiz-app:v2.23.0-soljet1 in .env
# Back:  POSTIZ_IMAGE=<the FROM line below>, then docker compose up -d --no-deps postiz
#
# Don't move to a newer upstream image without a database backup: Postiz runs
# `prisma db push --accept-data-loss` on every start.
FROM ghcr.io/gitroomhq/postiz-app@sha256:785f97312f66a347fb96cdccc4ded5a33ced69a672c89a9adc8054e7d6a21dc5

# 1. LinkedIn API version 202601 is retired on 2027-01-15. Upstream uses 202611 since v2.30.1.
#    The build stops if a file doesn't have exactly the 9 places we know.
RUN set -eu; cd /app; \
    d=libraries/nestjs-libraries/src/integrations/social; \
    for f in $d/linkedin.provider.ts $d/linkedin.page.provider.ts \
             apps/backend/dist/$d/linkedin.provider.js apps/backend/dist/$d/linkedin.page.provider.js \
             apps/orchestrator/dist/$d/linkedin.provider.js apps/orchestrator/dist/$d/linkedin.page.provider.js; do \
      [ "$(grep -o "'202601'" "$f" | wc -l)" = 9 ]; \
      sed -i "s/'202601'/'202611'/g" "$f"; \
      [ "$(grep -o "'202611'" "$f" | wc -l)" = 9 ]; \
    done

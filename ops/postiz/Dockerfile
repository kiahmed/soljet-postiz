# Postiz + our TikTok post-screen patch (TikTok Content Sharing Guidelines).
# Built on the exact upstream image we ran unpatched (v2.23.0), pinned by digest:
# the patch is against that source. To move to a newer Postiz, change BASE and
# rebuild; the build fails loudly if the patch no longer applies.
#   make postiz-image
ARG BASE=ghcr.io/gitroomhq/postiz-app@sha256:785f97312f66a347fb96cdccc4ded5a33ced69a672c89a9adc8054e7d6a21dc5
FROM ${BASE}
RUN apt-get update && apt-get install -y --no-install-recommends patch && rm -rf /var/lib/apt/lists/*
COPY tiktok-review.patch /tmp/tiktok-review.patch
RUN patch -p1 --fuzz=0 -d /app < /tmp/tiktok-review.patch && rm /tmp/tiktok-review.patch
# backend = API + validation, orchestrator = the publisher, frontend = the screen
RUN NODE_OPTIONS="--max-old-space-size=4096" pnpm run build

"""Firestore-backed catalyst-card source — the LIVE cards the frontend serves.

Reads the KG's per-sector cards from a Firestore subcollection (e.g.
`CKG-Robotics/catalysts/items`), where each document is one card keyed by
`card_id` with the same schema as the old cards.json export (headline,
subtitle, entities, relationships, date, ...). Reading Firestore live is what
the robotics site itself does, so post text stays in lock-step with the live
per-card pages / og:images — no stale-snapshot drift like the static file had.

`collection` is a full subcollection PATH (odd number of segments), e.g.
"CKG-Robotics/catalysts/items". Used by `factory.build_source` for
`DATA_SOURCE_*_TYPE="firestore_cards"`.
"""
from __future__ import annotations

import re
from datetime import datetime

from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from .base import Source


_EDGE_COUNTS: dict = {}


class FirestoreCards(Source):
    def __init__(self, gcp_project: str, collection: str, stats_doc: str = "", **_):
        # Empty (unset ${GCP_PROJECT}) → fall back to the gcloud ADC default project.
        self.client = firestore.Client(project=gcp_project or None)
        self.collection = collection  # e.g. "CKG-Robotics/catalysts/items"
        # Full doc path to the sector's graph-projection doc, e.g.
        # "CKG-Robotics/graph/sectors/Robotics" (technical_spec.md §2.5) — a
        # SEPARATE doc from `collection` above, holding `stats{}` (see
        # stats()). Optional and unrelated to the card-reading path above;
        # '' (default, unset SECTOR_STATS_DOC) just means stats() is a no-op.
        self.stats_doc = stats_doc or ""

    def _coll(self):
        return self.client.collection(self.collection)

    def list_recent(self, since: datetime, limit: int = 50, **filters) -> list[dict]:
        # Cards carry a `date` string ("YYYY-MM-DD", lexicographically ordered).
        # A single-field range + order on the same field needs no composite index.
        since_str = since.strftime("%Y-%m-%d")
        q = (self._coll()
             .where(filter=FieldFilter("date", ">=", since_str))
             .order_by("date", direction=firestore.Query.DESCENDING)
             .limit(limit))
        return [{**d.to_dict(), "card_id": d.id} for d in q.stream()]

    def get(self, item_id: str) -> dict:
        snap = self._coll().document(item_id).get()
        if not snap.exists:
            raise KeyError(f"card '{item_id}' not in {self.collection}")
        return {**snap.to_dict(), "card_id": snap.id}

    def get_related(self, item_id: str) -> list[dict]:
        """Cards carry their `relationships` inline — return them verbatim."""
        try:
            return list(self.get(item_id).get("relationships") or [])
        except KeyError:
            return []

    def stats(self) -> dict:
        """The sector's `stats{}` (top_chokepoint_entity, fastest_
        accelerating_relationship, ...) from the graph-projection doc at
        `self.stats_doc` — a document OUTSIDE `self.collection`, only read
        if configured (SECTOR_STATS_DOC in tier.config). Never raises: no
        config, a missing doc, or a doc with no `stats` field all degrade to
        {} — recipe_graph_stats() treats that as "nothing to post", the
        same fail-closed contract every other source method here holds."""
        if not self.stats_doc:
            return {}
        try:
            snap = self.client.document(self.stats_doc).get()
        except Exception:  # noqa: BLE001
            return {}
        return (snap.to_dict() or {}).get("stats", {}) if snap.exists else {}

    def graph_edge_counts(self) -> dict[str, int]:
        """{company: edge_count} from the sector graph doc (the same doc as stats/insights):
        node size = connections in the poster-drawn graphs, as on the site. Cached 15 min per
        process; {} when unavailable (the renderer then uses the card's own degree)."""
        import time
        if not self.stats_doc:
            return {}
        hit = _EDGE_COUNTS.get(self.stats_doc)
        if hit and time.time() - hit[0] < 900:
            return hit[1]
        try:
            snap = self.client.document(self.stats_doc).get()
            nodes = (((snap.to_dict() or {}).get("graph") or {}).get("nodes") or []) if snap.exists else []
        except Exception:  # noqa: BLE001
            return {}
        out = {n["id"]: int(n.get("edge_count") or 0) for n in nodes if isinstance(n, dict) and n.get("id")}
        _EDGE_COUNTS[self.stats_doc] = (time.time(), out)
        return out

    def recap_week(self, week: str) -> dict | None:
        """CKG's write-once recap record for an ISO week (`<YYYY-Www>`), at
        `<collection-root>/recaps/weeks/<week>` (root = first segment of the
        stats doc, e.g. CKG-Robotics). None when absent — the recap ships
        only after CKG's deploy, so absence means "post text-only", never an
        error. Never raises."""
        root = (self.stats_doc or "").split("/")[0]
        if not root or not re.fullmatch(r"\d{4}-W\d{2}", week or ""):
            return None
        try:
            snap = self.client.document(f"{root}/recaps/weeks/{week}").get()
        except Exception:  # noqa: BLE001
            return None
        return (snap.to_dict() or None) if snap.exists else None

    def graph_insights(self) -> list[dict]:
        """The sector's `graph_insights[]` (catalyst-knowledge-graph's
        src/detect.py §2.9a) — same graph-projection doc as stats() above
        (catalyst-knowledge-graph's firestore_export.py writes both `stats`
        and `graph_insights` onto that one doc), so this is a second field
        read off a doc we already fetch for stats(), not a new round trip
        pattern. Same fail-closed contract: no stats_doc, a missing doc, or
        a doc with no `graph_insights` field all degrade to []."""
        if not self.stats_doc:
            return []
        try:
            snap = self.client.document(self.stats_doc).get()
        except Exception:  # noqa: BLE001
            return []
        return list((snap.to_dict() or {}).get("graph_insights", [])) if snap.exists else []

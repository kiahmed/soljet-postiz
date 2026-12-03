"""Per-channel company cooldown: `.venv/bin/python tests/test_ripple_cooldown.py`."""
import json, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "bin"))
import daily
from src.lib import posted_log


class T:                                   # the bits of Tier that _ripple_cooled reads
    id = "t"; raw = {"RIPPLE_COOLDOWN_DAYS": "21"}


now = datetime.now(timezone.utc)
rows = {
    "t:ripple": [
        {"posted_at": (now - timedelta(days=2)).isoformat(), "response": json.dumps(
            {"channels": [{"channel": "LinkedIn", "state": "PUBLISHED"}], "keys": ["e:NVIDIA"]})},
        {"posted_at": (now - timedelta(days=30)).isoformat(), "response": json.dumps(
            {"channels": [{"channel": "X", "state": "PUBLISHED"}], "keys": ["e:Tesla"]})},        # too old
        {"posted_at": (now - timedelta(days=1)).isoformat(), "response": json.dumps(
            {"channels": [{"channel": "X", "state": "PUBLISHED"}], "keys": ["e:Figure"]})},
        {"posted_at": (now - timedelta(days=1)).isoformat(), "response": json.dumps({"keys": ["e:Old"]})},  # no channel info
    ]}
posted_log.all_entries = lambda k: rows.get(k, [])
assert daily._ripple_cooled("t:ripple", T, {"LinkedIn"}) == {"e:NVIDIA", "e:Old"}          # LinkedIn: its own + unknown rows
assert daily._ripple_cooled("t:ripple", T, {"X"}) == {"e:Figure", "e:Old"}                  # X: NVIDIA (LinkedIn-only) does NOT cool X
assert daily._ripple_cooled("t:ripple", T) == {"e:NVIDIA", "e:Figure", "e:Old"}             # no channel filter: all recent
print("COOLDOWN TESTS PASS")

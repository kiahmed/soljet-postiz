"""bin/prune.py guards. Plain asserts: `.venv/bin/python tests/test_prune.py`."""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("prune", Path(__file__).resolve().parents[1] / "bin" / "prune.py")
prune = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prune)


def test_upload_file_maps_local_urls():
    assert prune.upload_file("https://x.example/uploads/2026/12/11/ab12.png") == "/uploads/2026/12/11/ab12.png"


def test_upload_file_rejects_anything_else():
    for bad in ("", "https://cdn.example/a.png", "https://x/uploads/../../etc/passwd",
                "https://x/uploads/2026/12/11/a b.png", "https://x/uploads/2026/12/11/sub/a.png",
                "https://x/uploads/2026/12/11/a.png;rm -rf /", "https://x/uploads/2026/12/11/.",
                "https://x/uploads/2026/12/11/.hidden", "https://x/uploads/2026/12/11/a.png\n"):
        assert prune.upload_file(bad) is None


def test_sql_commits_only_on_apply_and_keeps_drafts_and_recurring():
    dry, real = prune.build_sql(14, False), prune.build_sql(14, True)
    assert "rollback;" in dry and "commit;" not in dry
    assert "commit;" in real and "rollback;" not in real
    assert "interval '14 days'" in real
    for t in ('"Sets"', '"Signatures"', "p.content"):
        assert t in real
    assert '"intervalInDays" is null' in real and "state = 'DRAFT'" in real


if __name__ == "__main__":
    for _n, _f in list(globals().items()):
        if _n.startswith("test_"):
            _f()
    print("ok")

# agent/tests/test_kb.py
import pathlib, pytest
from datetime import date, timedelta
from trip_agent.kb import KB

TOUR_OP_KB = pathlib.Path("/Users/mac/.agents/skills/tour-operator/knowledge")

def make_kb(tmp_path):
    return KB(tmp_path / "kb.sqlite")

def test_put_get_fact_roundtrip(tmp_path):
    kb = make_kb(tmp_path)
    kb.put_fact("北京", "poi", "forbidden-city",
                {"ticket": {"entry": 40}}, layer="fact",
                verified_at=date.today().isoformat(), ttl_days=30)
    got = kb.get_facts("北京", "poi", ["forbidden-city"])
    assert got["forbidden-city"].payload["ticket"]["entry"] == 40

def test_ttl_expiry(tmp_path):
    kb = make_kb(tmp_path)
    old = (date.today() - timedelta(days=31)).isoformat()
    kb.put_fact("北京", "poi", "jingshan-park", {"ticket": 2}, layer="fact",
                verified_at=old, ttl_days=30)
    got = kb.get_facts("北京", "poi", ["jingshan-park"])
    assert "jingshan-park" not in got          # 过期不返回
    assert "jingshan-park" in kb.expired_keys  # 但提示需重查

def test_pricing_ttl3_and_insights_fts(tmp_path):
    kb = make_kb(tmp_path)
    kb.put_pricing("北京", "hotel", "hotel-a", {"price": 560},
                   captured_at=(date.today() - timedelta(days=4)).isoformat())
    assert kb.get_pricing("北京", "hotel", "hotel-a") is None
    kb.put_insight("北京", "某网红酒店隔音差，带娃慎选", source="xhs", tags=["hotel"])
    hits = kb.search_insights("北京", "酒店 隔音", limit=5)
    assert any("隔音" in h["text"] for h in hits)

@pytest.mark.skipif(not TOUR_OP_KB.exists(), reason="tour-operator knowledge not on this machine")
def test_import_tour_operator(tmp_path):
    src = TOUR_OP_KB
    db = tmp_path / "kb.sqlite"
    import subprocess, sys
    r = subprocess.run([sys.executable, "-m", "trip_agent.kb",
        "import-tour-operator", "--source", str(src), "--db", str(db)],
        cwd=pathlib.Path(__file__).parent.parent, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    kb = KB(db)
    facts = kb.get_facts("北京", "poi", ["forbidden-city"])
    assert facts["forbidden-city"].layer == "curated"
    assert facts["forbidden-city"].payload["ticket"]["items"][0]["offSeason"] == 40

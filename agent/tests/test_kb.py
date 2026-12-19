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

# ---- 管理面板（M2a 设置抽屉）：list_facts / delete_fact / list_insights / delete_insight ----

def test_list_facts_filter_combos(tmp_path):
    """list_facts 筛选组合：单条件/组合条件命中正确，payload JSON 已解析，
    同 verified_at 段内按 verified_at DESC 排序。"""
    kb = make_kb(tmp_path)
    kb.put_fact("北京", "poi", "a", {"x": 1}, layer="curated",
                verified_at="2026-01-01", ttl_days=None)
    kb.put_fact("北京", "poi", "b", {"x": 2}, layer="fact",
                verified_at="2026-03-01", ttl_days=30)
    kb.put_fact("北京", "parking", "c", {"fee": 10}, layer="fact",
                verified_at="2026-03-01", ttl_days=7)
    kb.put_fact("上海", "poi", "d", {"x": 3}, layer="fact",
                verified_at="2026-02-01", ttl_days=30)
    # 无筛选：全部 4 条，verified_at DESC（03-01 段在前）
    all_rows = kb.list_facts()
    assert len(all_rows) == 4
    assert [r["verified_at"] for r in all_rows] == ["2026-03-01", "2026-03-01", "2026-02-01", "2026-01-01"]
    assert all_rows[0]["payload"] == {"x": 2}  # payload 已从 JSON 解析为 dict
    # dest 单条件
    assert {r["key"] for r in kb.list_facts(dest="上海")} == {"d"}
    # dest+category 组合
    assert {r["key"] for r in kb.list_facts(dest="北京", category="poi")} == {"a", "b"}
    # dest+category+layer 三条件
    rows = kb.list_facts(dest="北京", category="poi", layer="curated")
    assert [r["key"] for r in rows] == ["a"]
    assert rows[0]["ttl_days"] is None
    # layer 单条件
    assert {r["key"] for r in kb.list_facts(layer="fact")} == {"b", "c", "d"}

def test_delete_fact_true_delete(tmp_path):
    """delete_fact 真删：命中 True 且 get_facts 取不到；再删同一行 False。"""
    kb = make_kb(tmp_path)
    kb.put_fact("北京", "poi", "a", {"x": 1}, layer="fact",
                verified_at="2026-01-01", ttl_days=None)
    assert kb.delete_fact("北京", "poi", "a") is True
    assert kb.get_facts("北京", "poi", ["a"]) == {}
    assert kb.list_facts(dest="北京") == []
    assert kb.delete_fact("北京", "poi", "a") is False  # 不存在 → False

def test_list_insights_order_and_dest_filter(tmp_path):
    """list_insights：id DESC 排序（最新在前）、tags JSON 解析、dest 筛选、limit 生效。"""
    kb = make_kb(tmp_path)
    kb.put_insight("北京", "故宫要提前预约", source="manual", tags=["poi"])
    kb.put_insight("全局", "全家不吃辣", source="manual", tags=["diet", "restaurant"])
    kb.put_insight("北京", "长城早去避堵", source="xhs", tags=[])
    rows = kb.list_insights()
    assert [r["id"] for r in rows] == sorted([r["id"] for r in rows], reverse=True)
    assert rows[0]["text"] == "长城早去避堵"  # id DESC 最新在前
    assert rows[1]["tags"] == ["diet", "restaurant"]  # tags 已解析
    assert {r["dest"] for r in kb.list_insights(dest="全局")} == {"全局"}
    assert len(kb.list_insights(limit=2)) == 2

def test_delete_insight_and_empty_results(tmp_path):
    """delete_insight 真删（含 FTS 同步清理）；空库 list 返回空列表；删不存在 False。"""
    kb = make_kb(tmp_path)
    assert kb.list_facts() == [] and kb.list_insights() == []  # 空库空结果
    kb.put_insight("北京", "带娃慎选网红酒店", source="xhs", tags=["hotel"])
    rid = kb.list_insights()[0]["id"]
    assert kb.delete_insight(rid) is True
    assert kb.list_insights() == []
    assert kb.search_insights("北京", "网红酒店", limit=5) == []  # FTS 行已清理
    assert kb.delete_insight(99999) is False  # 不存在 → False

# ---- M2b-1：偏好规则全量注入 rules_for（全局 + 目的地合并，不用 FTS） ----

def test_kb_rules_for_merges_global_and_dest(tmp_path):
    """rules_for：全局规则在前 + 目的地规则；dest=None/空 → 只返回全局规则。
    元素形状同 list_insights（含 id/dest/text/…）。"""
    kb = make_kb(tmp_path)
    kb.put_insight("全局", "全家不吃辣", source="manual", tags=["diet"])
    kb.put_insight("全局", "每天不超过 2 个景点", source="manual", tags=[])
    kb.put_insight("三亚", "避开正午暴晒", source="manual", tags=[])
    rules = kb.rules_for("三亚")
    assert len(rules) == 3
    assert [r["dest"] for r in rules[:2]] == ["全局", "全局"]  # 全局在前
    assert rules[2]["dest"] == "三亚"
    assert {"id", "dest", "text", "source", "tags", "created_at"} <= set(rules[0])
    only_global = kb.rules_for(None)
    assert len(only_global) == 2
    assert all(r["dest"] == "全局" for r in only_global)
    assert kb.rules_for("") == only_global          # 空串视同全局
    assert kb.rules_for("不存在目的地的规则") == only_global  # 无目的地规则仍返回全局

def test_kb_rules_for_dedup_by_id_and_limit(tmp_path):
    """按 id 去重（dest="全局" 时全局/目的地查询命中同一批行不重复）+ 上限 50 条。"""
    kb = make_kb(tmp_path)
    kb.put_insight("全局", "不吃辣", source="manual", tags=[])
    assert len(kb.rules_for("全局")) == 1            # 去重：全局规则不因 dest=全局 重复
    for i in range(55):
        kb.put_insight("全局", f"规则{i}", source="manual", tags=[])
    rules = kb.rules_for(None)
    assert len(rules) == 50                          # 上限 50
    ids = [r["id"] for r in rules]
    assert len(ids) == len(set(ids))                 # 无重复 id

# ---- Task 9：偏好规则写入去重（同一 (dest, text) 不重复新增，保留既有行） ----

def test_put_insight_dedupes_same_dest_and_text(tmp_path):
    """同一 (dest, text) 连续写 2 次 → 只保留 1 条；source/tags 不覆盖既有行。"""
    kb = make_kb(tmp_path)
    kb.put_insight("北京", "故宫要提前预约", source="dialog", tags=[])
    kb.put_insight("北京", "故宫要提前预约", source="manual", tags=["poi"])
    rows = kb.list_insights(dest="北京")
    assert len(rows) == 1
    assert rows[0]["source"] == "dialog" and rows[0]["tags"] == []  # 保留原行
    assert len(kb.rules_for("北京")) == 1

def test_put_insight_dedup_keeps_fts_consistent(tmp_path):
    """去重后 insights 表与 insights_fts 虚表行数一致（无孤儿 FTS 行），检索不重复。"""
    kb = make_kb(tmp_path)
    kb.put_insight("北京", "长城早去避堵", source="xhs", tags=[])
    kb.put_insight("北京", "长城早去避堵", source="xhs", tags=[])
    n_insights = kb.conn.execute("SELECT COUNT(*) FROM insights").fetchone()[0]
    n_fts = kb.conn.execute("SELECT COUNT(*) FROM insights_fts").fetchone()[0]
    assert n_insights == n_fts == 1
    hits = kb.search_insights("北京", "长城 避堵", limit=5)
    assert len(hits) == 1

def test_put_insight_keeps_distinct_texts(tmp_path):
    """同 dest 不同 text、同 text 不同 dest → 均正常保留（仅 (dest,text) 全同才去重）。"""
    kb = make_kb(tmp_path)
    kb.put_insight("北京", "故宫要提前预约", source="manual", tags=[])
    kb.put_insight("北京", "长城早去避堵", source="manual", tags=[])
    kb.put_insight("上海", "故宫要提前预约", source="manual", tags=[])
    assert len(kb.list_insights(dest="北京")) == 2
    assert len(kb.list_insights(dest="上海")) == 1

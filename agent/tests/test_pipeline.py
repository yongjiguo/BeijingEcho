# agent/tests/test_pipeline.py
import json, pathlib
from trip_agent.models import TripRequest
from trip_agent.pipeline import run_pipeline
from trip_agent.kb import KB
from trip_agent.llm import FakeLLM, LLM  # FakeLLM 同 brief；FL(LLM) 需 LLM 本体

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "beijing_trip.json"
REQ = TripRequest("成都", "北京", "2026-12-19", 7, 2, 0, 0, None, [])

def test_end_to_end_with_fakes(tmp_path, monkeypatch):
    events = []
    class FT:  # 同 test_collect.FakeTools
        def search_hotels(self, *a): return [{"name": "酒店A", "price": 500, "score": 4.7}]
        def search_flights(self, *a): return None
        def search_poi(self, city, cat): return None
        def get_forecast(self, city, days): return [{"condition": "sunny", "high": 3, "low": -5}] * days
    class FL(LLM):  # 复用 LLM，_chat monkeypatch 到 FakeLLM（模式同 test_plan）
        pass
    llm = FL(api_key="test")
    monkeypatch.setattr(llm, "_chat",
        lambda s, u, m: FIXTURE.read_text(encoding="utf-8"))
    result = run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm,
                          tmp_path, lambda n, m: events.append((n, m)))  # brief 原文 events.append 与两参事件签名矛盾，最小适配记录元组
    assert result.verify.passed
    assert result.html_path.exists() and result.md_path.exists()
    assert result.md_path.read_text(encoding="utf-8").count("##") >= 5
    assert any(e[0] == "n3" for e in events)      # 事件流有 N3 节点
    assert any(e[0] == "n5" for e in events)

def test_events_cover_n3_n4_n5_in_order(tmp_path, monkeypatch):
    """管线顺序裁决：collect 发 n3；pipeline 在 n4 开始/结束、n5 开始/结束各发事件。"""
    events = []
    class FT:
        def search_hotels(self, *a): return [{"name": "酒店A", "price": 500, "score": 4.7}]
        def search_flights(self, *a): return None
        def search_poi(self, city, cat): return None
        def get_forecast(self, city, days): return [{"condition": "sunny", "high": 3, "low": -5}] * days
    llm = LLM(api_key="test")
    llm._chat = lambda s, u, m: FIXTURE.read_text(encoding="utf-8")  # 实例属性覆盖（模式同 test_plan）
    run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                 lambda n, m: events.append((n, m)))
    nodes = [n for n, _ in events]
    assert nodes[0] == "n3" and "n4" in nodes and "n5" in nodes
    assert nodes.count("n4") == 2 and nodes.count("n5") == 2
    assert nodes.index("n4") > nodes.index("n3") and nodes.index("n5") > nodes.index("n4")

def test_tripdata_json_written_normalized(tmp_path):
    """Task 8 裁决：tripData.json 写 normalize 后的 dict（render_html 原地改写被 json/md/verify 继承）。

    构造：tickets.subtotal 手填 504.005 在 validate EPS(0.01) 容差内放行，
    normalize 按 items 求和精确重算改写为 504 → 落盘 json 必须是重算后的 504。
    """
    class FT:
        def search_hotels(self, *a): return [{"name": "酒店A", "price": 500, "score": 4.7}]
        def search_flights(self, *a): return None
        def search_poi(self, city, cat): return None
        def get_forecast(self, city, days): return [{"condition": "sunny", "high": 3, "low": -5}] * days
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw["budget"]["tickets"]["subtotal"] = 504.005
    llm = LLM(api_key="test")
    llm._chat = lambda s, u, m: json.dumps(raw, ensure_ascii=False)
    result = run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                          lambda n, m: None)
    assert result.trip_data["budget"]["tickets"]["subtotal"] == 504  # normalize 精确重算
    on_disk = json.loads((tmp_path / "tripData.json").read_text(encoding="utf-8"))
    assert on_disk == result.trip_data                               # json = normalize 后 dict
    assert on_disk["budget"]["tickets"]["subtotal"] == 504

def test_load_request_fills_defaults(tmp_path):
    """CLI req.json：TripRequest 九字段 asdict 形状，缺字段给默认值（fields 反射构造）。"""
    from trip_agent.pipeline import load_request
    req_json = tmp_path / "req.json"
    req_json.write_text(json.dumps({
        "origin": "成都", "destination": "北京",
        "start_date": "2026-12-19", "days": 7, "adults": 2,
    }, ensure_ascii=False), encoding="utf-8")
    req = load_request(req_json)
    assert (req.children, req.elders, req.budget, req.preferences) == (0, 0, None, [])

def test_cli_missing_req_file_exits_1(tmp_path, capsys):
    """CLI 退出码：异常 → 1，错误打印到 stderr。"""
    from trip_agent.pipeline import main
    rc = main(["--req", str(tmp_path / "nope.json"), "--out", str(tmp_path / "out")])
    assert rc == 1
    assert capsys.readouterr().err.strip()

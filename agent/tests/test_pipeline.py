# agent/tests/test_pipeline.py
import json, pathlib
from trip_agent.models import TripRequest
from trip_agent.pipeline import run_pipeline
from trip_agent.kb import KB
from trip_agent.llm import FakeLLM, LLM  # FakeLLM 同 brief；FL(LLM) 需 LLM 本体

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "beijing_trip.json"
REQ = TripRequest("成都", "北京", "2026-12-19", 7, 2, 0, 0, None, [])

# 英文翻译响应样稿（fixture 英文化最小版：结构/数值原样，title/theme 英文化）
_EN_TITLE = "Beijing: Ming History & Art in 7 Days"
_EN_THEMES = [
    "Arrival · First Impressions of Beijing",
    "Forbidden City All Day (Ming History Core)",
    "Indoor Museums + Zoo Panda House (Coldest -12°C)",
    "Changling Tomb + Temple of Heaven (Imperial Tombs & Rituals)",
    "Mutianyu Great Wall (Full Day)",
    "National Museum Ming Relics + 798 Contemporary Art",
    "Prince Gong's Mansion · Nanluoguxiang · Houhai · Night Airport Run",
]


def _en_tripdata() -> dict:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw["title"] = _EN_TITLE
    for day, theme in zip(raw["days"], _EN_THEMES):
        day["theme"] = theme
    return raw


class FT:  # 同 test_collect.FakeTools（weather 假件防 wttr.in 真实外呼）
    def search_hotels(self, *a): return [{"name": "酒店A", "price": 500, "score": 4.7}]
    def search_flights(self, *a): return None
    def search_poi(self, city, cat): return None
    def get_forecast(self, city, days): return [{"condition": "sunny", "high": 3, "low": -5}] * days


def _counting_llm(llm: LLM, zh_first: bool = True, zh_text: str | None = None):
    """计数式 _chat：第 1 次返回中文 fixture（N4 编排；zh_text 可替换编排响应文本），其后返回英文翻译样稿。"""
    calls = {"n": 0}
    first = zh_text if zh_text is not None else FIXTURE.read_text(encoding="utf-8")

    def _chat(s, u, m):
        calls["n"] += 1
        if calls["n"] == 1 and zh_first:
            return first
        return json.dumps(_en_tripdata(), ensure_ascii=False)

    llm._chat = _chat
    return calls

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
    """管线顺序裁决：collect 发 n3；pipeline 在 n4 开始/结束、n5 开始/结束各发事件。

    英文版子步骤并入 N5（成功路径 3 个 n5 事件：开始 + 生成英文版… + 完成）。"""
    events = []
    llm = LLM(api_key="test")
    _counting_llm(llm)  # 第 1 次编排响应中文 fixture，其后英文翻译样稿
    run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                 lambda n, m: events.append((n, m)))
    nodes = [n for n, _ in events]
    assert nodes[0] == "n3" and "n4" in nodes and "n5" in nodes
    assert nodes.count("n4") == 2 and nodes.count("n5") == 3
    assert nodes.index("n4") > nodes.index("n3") and nodes.index("n5") > nodes.index("n4")
    assert ("n5", "生成英文版…") in events        # 英文版子步骤事件
    en_idx = nodes.index("n5", 1)                 # 第二个 n5 事件即英文版子步骤
    assert nodes[en_idx] == "n5"


def test_pipeline_generates_english_artifacts(tmp_path):
    """英文版共生成成功路径：en_html_path/en_md_path 非 None 且文件落盘，
    英文 HTML lang=en、英文 md 节名、中文主产物不受影响。"""
    llm = LLM(api_key="test")
    _counting_llm(llm)
    result = run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                          lambda n, m: None)
    assert result.en_html_path is not None and result.en_md_path is not None
    assert result.en_html_path == tmp_path / "plan-en.html"
    assert result.en_md_path == tmp_path / "plan-en.md"
    assert result.en_html_path.exists() and result.en_md_path.exists()
    en_html = result.en_html_path.read_text(encoding="utf-8")
    assert '<html lang="en"' in en_html and _EN_TITLE in en_html
    en_md = result.en_md_path.read_text(encoding="utf-8")
    assert f"# {_EN_TITLE}" in en_md and "## Daily Itinerary" in en_md
    # 中文主产物不受影响
    assert result.html_path.exists() and result.md_path.exists() and result.verify.passed


def test_pipeline_english_failure_keeps_main_artifacts(tmp_path):
    """英文版翻译抛 LLMParseError → 降级跳过（en_* 为 None），中文主产物完好。"""
    llm = LLM(api_key="test")
    calls = {"n": 0}

    def _chat(s, u, m):
        calls["n"] += 1
        if calls["n"] == 1:
            return FIXTURE.read_text(encoding="utf-8")  # N4 编排正常
        return "totally not json {broken"                # 翻译两次解析均失败 → LLMParseError

    llm._chat = _chat
    result = run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                          lambda n, m: None)
    assert result.en_html_path is None and result.en_md_path is None
    assert result.verify.passed
    assert result.html_path.exists() and result.md_path.exists()
    assert not (tmp_path / "plan-en.html").exists()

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
    """CLI req.json：TripRequest asdict 形状（hotel 可选），缺字段给默认值（fields 反射构造）。"""
    from trip_agent.pipeline import load_request
    req_json = tmp_path / "req.json"
    req_json.write_text(json.dumps({
        "origin": "成都", "destination": "北京",
        "start_date": "2026-12-19", "days": 7, "adults": 2,
    }, ensure_ascii=False), encoding="utf-8")
    req = load_request(req_json)
    assert (req.children, req.elders, req.budget, req.preferences) == (0, 0, None, [])

def test_load_request_omits_origin_defaults_none(tmp_path):
    """CLI req.json 省略 origin（本地游）→ load_request 正常构造，origin 为 None。"""
    from trip_agent.pipeline import load_request
    req_json = tmp_path / "req.json"
    req_json.write_text(json.dumps({
        "destination": "北京", "start_date": "2026-12-19", "days": 7, "adults": 2,
    }, ensure_ascii=False), encoding="utf-8")
    req = load_request(req_json)
    assert req.origin is None
    assert (req.children, req.elders, req.budget, req.preferences) == (0, 0, None, [])


def test_load_request_hotel_defaults_none_and_passthrough(tmp_path):
    """酒店为可选要素：req.json 省略 → hotel=None；给出 → 原样透传。"""
    from trip_agent.pipeline import load_request
    omitted = tmp_path / "req_omit.json"
    omitted.write_text(json.dumps({
        "destination": "北京", "start_date": "2026-12-19", "days": 7, "adults": 2,
    }, ensure_ascii=False), encoding="utf-8")
    assert load_request(omitted).hotel is None
    given = tmp_path / "req_hotel.json"
    given.write_text(json.dumps({
        "destination": "北京", "start_date": "2026-12-19", "days": 7, "adults": 2,
        "hotel": "北京王府井希尔顿",
    }, ensure_ascii=False), encoding="utf-8")
    assert load_request(given).hotel == "北京王府井希尔顿"

def test_cli_missing_req_file_exits_1(tmp_path, capsys):
    """CLI 退出码：异常 → 1，错误打印到 stderr。"""
    from trip_agent.pipeline import main
    rc = main(["--req", str(tmp_path / "nope.json"), "--out", str(tmp_path / "out")])
    assert rc == 1
    assert capsys.readouterr().err.strip()

# ---- M2b-1：pipeline 查询偏好规则（rules_for(req.destination)）并注入 build_itinerary ----

def test_pipeline_passes_insights(tmp_path):
    """run_pipeline 查询 kb.rules_for(req.destination)（FakeKB 记录入参），
    返回值经 build_itinerary 进入 LLM user prompt。"""
    class FakeKB(KB):
        def __init__(self, db_path):
            super().__init__(db_path)
            self.rules_calls: list = []

        def rules_for(self, dest):
            self.rules_calls.append(dest)
            return super().rules_for(dest)

    kb = FakeKB(tmp_path / "kb.sqlite")
    llm = LLM(api_key="test")
    _counting_llm(llm)
    run_pipeline(REQ, kb, FT(), llm, tmp_path, lambda n, m: None)
    assert kb.rules_calls == [REQ.destination]     # 入参即 req.destination（北京）


def test_pipeline_injects_kb_rules_into_prompt(tmp_path):
    """KB 内预置全局规则 → run_pipeline 把它渲染进 N4 编排的 user prompt。"""
    kb = KB(tmp_path / "kb.sqlite")
    kb.put_insight("全局", "全家不吃辣", source="manual", tags=["diet"])
    seen: list[str] = []
    llm = LLM(api_key="test")

    def _chat(s, u, m):
        seen.append(u)
        return FIXTURE.read_text(encoding="utf-8")

    llm._chat = _chat
    run_pipeline(REQ, kb, FT(), llm, tmp_path, lambda n, m: None)
    assert any("全家不吃辣（来源：全局）" in u for u in seen)


# ---- M2b Task 2：协作式取消（SSE 断开即停，消灭孤儿管线） ----

import pytest
from trip_agent.cancel import CancelToken, PipelineCancelled


def test_pipeline_cancel_before_n4_stops_llm(tmp_path):
    """取消发生在 N3 之后（n4 事件触发）→ N4 编排的 LLM 零调用（实测 0）。"""
    token = CancelToken()
    events: list = []
    llm = LLM(api_key="test")
    calls = {"n": 0}

    def _chat(s, u, m):                 # 任何 LLM 调用都被计数（本场景应为 0）
        calls["n"] += 1
        return FIXTURE.read_text(encoding="utf-8")

    llm._chat = _chat

    def _ev(node, message):
        events.append((node, message))
        if node == "n4":                # 已进入 N4 节点事件后取消
            token.cancel()

    with pytest.raises(PipelineCancelled):
        run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                     _ev, cancel=token)
    assert token.cancelled
    assert calls["n"] == 0              # N4 编排 LLM 调用次数 = 0
    assert any(n == "n4" for n, _ in events)


def test_pipeline_cancel_no_artifacts(tmp_path):
    """取消发生在 N5 渲染阶段（临时名已写盘）→ workdir 既无 plan.html/
    plan.md/tripData.json 正式产物，也无 .tmp 残留（取消检查未过即清理抛出）。"""
    token = CancelToken()

    def _ev(node, message):
        if node == "n5" and message == "渲染与验收开始":
            token.cancel()

    llm = LLM(api_key="test")
    llm._chat = lambda s, u, m: FIXTURE.read_text(encoding="utf-8")
    with pytest.raises(PipelineCancelled):
        run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                     _ev, cancel=token)
    assert token.cancelled
    for name in ("plan.html", "plan.md", "tripData.json"):
        assert not (tmp_path / name).exists()
    assert list(tmp_path.glob("*.tmp")) == []   # 无 .tmp 残留


def test_pipeline_cancel_none_unchanged(tmp_path):
    """cancel=None（旧调用形态）→ 正常产出全部正式产物，无 .tmp 残留。"""
    llm = LLM(api_key="test")
    _counting_llm(llm)
    result = run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                          lambda n, m: None)
    assert result.html_path == tmp_path / "plan.html"
    assert result.md_path == tmp_path / "plan.md"
    assert result.html_path.exists() and result.md_path.exists()
    assert (tmp_path / "tripData.json").exists()
    assert list(tmp_path.glob("*.tmp")) == []


# ---- 深度模式 Task 2：Enhancements 配置对象与管线贯穿（纯贯穿、零行为变化） ----

def test_enhancements_presets():
    from trip_agent.enhancements import Enhancements, normal_preset, deep_preset
    assert normal_preset() == Enhancements(False, False, False, False, False, False)
    assert deep_preset() == Enhancements(True, True, True, True, True, True)


def test_pipeline_accepts_enhancements_without_behavior_change(tmp_path, monkeypatch):
    """仅贯穿不改行为：declare 自 Task 4 起会写声明（generationMode/reliability），
    故此处关闭；其余四项（appendix/food/xhs_detail/link_check）尚未实现，仍零变化。"""
    import dataclasses
    # 复用本文件 FT 假件与 FL(LLM)+_chat=fixture 的模式
    from trip_agent.pipeline import deep_preset  # pipeline 模块再导出
    class FL(LLM):
        pass
    llm = FL(api_key="test")
    monkeypatch.setattr(llm, "_chat",
        lambda s, u, m: FIXTURE.read_text(encoding="utf-8"))
    events = []
    result = run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                          lambda n, m: events.append((n, m)),
                          enhancements=dataclasses.replace(deep_preset(), declare=False))
    assert result.verify.passed
    assert "generationMode" not in result.trip_data      # 仅贯穿：其余增强项尚未实现


def test_pipeline_deep_n4_substep_events(tmp_path, monkeypatch):
    """2026-12-28 n4 细分（仅深度）：管线发 n4s.distill「精选卡就绪」与 n4s.attempt
    「第 N/M 次编排中…」；普通模式零 n4s.* 事件。"""
    import dataclasses
    from trip_agent.pipeline import deep_preset  # pipeline 模块再导出
    class FL(LLM):
        pass
    llm = FL(api_key="test")
    monkeypatch.setattr(llm, "_chat",
        lambda s, u, m: FIXTURE.read_text(encoding="utf-8"))
    events: list = []
    run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                 lambda n, m: events.append((n, m)),
                 enhancements=dataclasses.replace(deep_preset(), declare=False))
    assert [m for n, m in events if n == "n4s.distill"] == ["精选卡就绪"]
    attempts = [m for n, m in events if n == "n4s.attempt"]
    assert attempts and attempts[0] == "第 1/3 次编排中…"
    events2: list = []
    run_pipeline(REQ, KB(tmp_path / "kb2.sqlite"), FT(), llm, tmp_path,
                 lambda n, m: events2.append((n, m)))
    assert not any(n.startswith("n4s.") for n, _ in events2)   # 普通模式零子步骤


def _run_recording(out_dir: pathlib.Path, zh_text: str | None = None, **kw):
    """跑一遍管线，返回 (PipelineResult, 每次 LLM 调用的 (system, user) 入参)。
    zh_text：第 1 次编排响应文本（缺省中文 fixture）。"""
    seen: list = []
    llm = LLM(api_key="test")
    _counting_llm(llm, zh_text=zh_text)     # 第 1 次编排回中文（fixture 或 zh_text），其后回英文样稿
    inner = llm._chat

    def _chat(s, u, m):
        seen.append((s, u))
        return inner(s, u, m)

    llm._chat = _chat
    result = run_pipeline(REQ, KB(out_dir / "kb.sqlite"), FT(), llm, out_dir,
                          lambda n, m: None, **kw)
    return result, seen


def _strip_appendix(prompt: str) -> str:
    """剔除 deep 编排 user prompt 中「恰一段」附录块（前导 "\\n\\n" + APPENDIX_OPEN…APPENDIX_CLOSE）。

    无附录（附录材料全空）→ 原样返回；边界多于一处 / 不成对 / 位置不在
    精选卡之后、【用户行程请求】之前 → AssertionError。
    """
    from trip_agent.distill import APPENDIX_CLOSE, APPENDIX_OPEN
    assert prompt.count(APPENDIX_OPEN) == prompt.count(APPENDIX_CLOSE) <= 1
    if APPENDIX_OPEN not in prompt:
        return prompt
    start = prompt.index(APPENDIX_OPEN)
    end = prompt.index(APPENDIX_CLOSE) + len(APPENDIX_CLOSE)
    assert start < prompt.index(APPENDIX_CLOSE)                   # OPEN 在 CLOSE 之前
    assert prompt[start - 2:start] == "\n\n"                      # appendix_block = "\n\n" + 附录
    assert prompt[end:end + len("\n\n【用户行程请求】")] == "\n\n【用户行程请求】"  # 紧贴请求段之前
    return prompt[:start - 2] + prompt[end:]


def _link_ok_fixture_text() -> str:
    """衔接合规的编排响应：原 fixture D6「18:00 晚餐 → 19:30 自驾赴机场」缓冲仅 1.5h（< 2h），
    深度模式会触发 E4 衔接重排；把赴机场/值机推迟到 20:15/21:00（航班 00:40 起飞，仍满足
    提前 4 小时到），其余逐字不变——供「深度 = 缺省」对照测试隔离 E4 的重排分支。"""
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    last = raw["days"][-1]["activities"]
    last[-2]["time"], last[-1]["time"] = "20:15", "21:00"
    return json.dumps(raw, ensure_ascii=False)


def test_pipeline_deep_preset_identical_to_default(tmp_path):
    """零行为变化硬标准：deep_preset（全开）与缺省（全关）的编排 prompt、sources 采集落盘
    逐字一致；tripData 与翻译输入仅多出 E7 声明两键（Task 4 起 declare 已实现：
    generationMode/reliability 由代码机械写入、不经 LLM，随数据流动进英文翻译），
    剔除两键后逐字一致。

    Task 7（E1）起编排 user prompt 另有恰一段附录块（APPENDIX_OPEN…APPENDIX_CLOSE，
    UGC 边界内），剔除后与缺省逐字一致。
    Task 8（E4）起深度 system prompt 末尾恰追加 LINK_RULES_BLOCK（普通模式不变），两侧都用
    衔接合规的编排响应（_link_ok_fixture_text），隔离「LINK_CHECK 重排 1 次后降级」分支后
    调用次数不变、tripData 一致（无衔接提示）；衔接重排/降级本身由 test_plan 锁定。
    本文件 FT 假件没有 search_notes/fetch_detail → xhs_details 为空，search_poi 回 None
    → poi_facts 为空，food 为空，但 search_hotels 回 1 家 → 附录只含「酒店详情」一节
    （非空，剔除路径真实生效）；若假件材料全空则附录为 ""、prompt 本就一致，剔除为恒等。"""
    from trip_agent.pipeline import deep_preset
    from trip_agent.plan import LINK_RULES_BLOCK, ORCHESTRATION_SYSTEM
    zh = _link_ok_fixture_text()
    base, base_seen = _run_recording(tmp_path / "base", zh_text=zh)
    deep, deep_seen = _run_recording(tmp_path / "deep", zh_text=zh, enhancements=deep_preset())
    assert base_seen and len(deep_seen) == len(base_seen)
    assert base_seen[0][0] == ORCHESTRATION_SYSTEM                        # 普通 system 不变
    assert deep_seen[0][0] == ORCHESTRATION_SYSTEM + "\n\n" + LINK_RULES_BLOCK  # 深度恰追加衔接规则块
    assert not any("【衔接提示" in t for t in deep.trip_data["tips"])     # 合规数据不降级
    assert base.digest.appendix == "" and deep.digest.appendix   # 普通无附录、深度有附录（酒店节）
    assert _strip_appendix(deep_seen[0][1]) == base_seen[0][1]    # 剔除附录块后编排 user prompt 逐字一致
    en_in = json.loads(deep_seen[1][1])                     # 翻译输入 = tripData JSON，随数据多出声明两键（spec D7）
    assert en_in.pop("generationMode") == "deep"
    assert en_in.pop("reliability") == deep.digest.reliability
    assert en_in == json.loads(base_seen[1][1])             # 剔除两键后翻译输入逐字一致
    assert deep.trip_data["generationMode"] == "deep"        # 深度模式恰多出声明两键
    assert deep.trip_data["reliability"] == deep.digest.reliability
    stripped = {k: v for k, v in deep.trip_data.items()
                if k not in ("generationMode", "reliability")}
    assert stripped == base.trip_data                        # 其余键集合与取值一致
    for name in ("flights", "hotels", "pois", "xhs", "weather"):
        src = pathlib.Path("sources") / f"{name}.json"
        assert (tmp_path / "deep" / src).read_text(encoding="utf-8") == \
               (tmp_path / "base" / src).read_text(encoding="utf-8")  # 采集落盘一致


# ---- 深度模式 Task 4：E7 可靠度声明区 + 深度徽章（机械汇总写入 tripData，不经 LLM） ----

def test_deep_pipeline_declares_mode_and_reliability(tmp_path, monkeypatch):
    """enhancements.declare=True：防御性 validate 之后由代码写 generationMode="deep" 与
    reliability（原样复制 collect 的 bundle.reliability，不经 LLM）；英文版块机械回填，
    英文页内嵌数据的等级值仍是中文键（模板映射依赖它）。"""
    from trip_agent.enhancements import Enhancements
    llm = LLM(api_key="test")
    _counting_llm(llm)                      # 第 1 次编排回中文 fixture，其后回英文样稿
    result = run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                          lambda n, m: None, enhancements=Enhancements(declare=True))
    assert result.trip_data["generationMode"] == "deep"
    assert result.trip_data["reliability"] == result.digest.reliability     # 来自 collect，不经 LLM
    assert set(result.trip_data["reliability"]) == {"flights", "hotels", "poi_facts", "weather", "xhs_notes"}
    assert result.en_html_path is not None
    en_html = result.en_html_path.read_text(encoding="utf-8")
    assert '"generationMode": "deep"' in en_html
    assert '"reliability": {' in en_html                     # 英文页同样带声明（代码回填）
    on_disk = json.loads((tmp_path / "tripData.json").read_text(encoding="utf-8"))
    assert on_disk["reliability"] == result.trip_data["reliability"]  # 随数据落盘


def test_normal_pipeline_has_no_declaration(tmp_path, monkeypatch):
    """普通模式（enhancements 缺省）零行为变化：tripData 键集合不含 generationMode/reliability，
    正式页内嵌数据同样不含（模板声明区/徽章保持 hidden）。"""
    from trip_agent.assets.generate import EMBEDDED_RE
    llm = LLM(api_key="test")
    _counting_llm(llm)
    result = run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                          lambda n, m: None)                                              # enhancements 缺省
    assert "generationMode" not in result.trip_data and "reliability" not in result.trip_data
    embedded = json.loads(EMBEDDED_RE.search(result.html_path.read_text(encoding="utf-8")).group(1))
    assert "generationMode" not in embedded and "reliability" not in embedded


def test_finalize_keeps_declarations_in_english_page(tmp_path, monkeypatch):
    """定版英文页：translate_tripdata 的 LLM 会把等级值译成英文（模板映射依赖中文等级键），
    finalize_review 英文块必须机械回填两键——原值覆盖而非仅补缺，译错的等级值不得残留。"""
    from trip_agent.pipeline import finalize_review
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["generationMode"] = "deep"; data["reliability"] = {"hotels": "参考"}
    (tmp_path / "tripData.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    en_sample = _en_tripdata()
    en_sample["generationMode"] = "deep"; en_sample["reliability"] = {"hotels": "Reference"}  # LLM 译了等级值
    llm = LLM(api_key="test")
    llm._chat = lambda s, u, m: json.dumps(en_sample, ensure_ascii=False)
    out = finalize_review(tmp_path, llm, lambda n, m: None)
    en_html = out.en_html_path.read_text(encoding="utf-8")
    assert '"reliability": {' in en_html and '"参考"' in en_html      # 机械回填：等级值仍是中文键
    assert '"Reference"' not in en_html                                # 原值覆盖：译错的等级值不残留


# ---- 深度模式 Task 3：各环节耗时打点（timing 事件；两种模式都打，作时间账单基线） ----

def test_pipeline_emits_timing_events(tmp_path, monkeypatch):
    """run_pipeline 各环节发 timing 事件（JSON：stage + seconds）。假件同
    test_end_to_end_with_fakes（模块级 FT + _counting_llm：编排回中文 fixture、
    英文翻译回英文样稿，走成功路径）。"""
    events = []
    llm = LLM(api_key="test")
    _counting_llm(llm)
    run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                 lambda n, m: events.append((n, m)))
    timing = [json.loads(m) for n, m in events if n == "timing"]
    stages = {t["stage"] for t in timing}
    assert {"collect", "distill", "validate", "render", "en", "orchestrate.attempt1"} <= stages
    # 采集各路在池任务内计时：跨城行程四路齐全
    assert {"collect.hotels", "collect.weather", "collect.xhs", "collect.flights"} <= stages
    assert all(isinstance(t["seconds"], (int, float)) and t["seconds"] >= 0 for t in timing)
    # 既有事件零变化：timing 是附加事件，n3/n4/n5 首事件、计数不受影响
    nodes = [n for n, _ in events]
    assert nodes[0] == "n3" and nodes.count("n4") == 2 and nodes.count("n5") == 3
    # collect 打点包住整个 collect：落在 collect 内最后一个 n3 事件之后
    collect_at = [i for i, (n, m) in enumerate(events)
                  if n == "timing" and json.loads(m)["stage"] == "collect"][0]
    assert collect_at > max(i for i, n in enumerate(nodes) if n == "n3")


def test_pipeline_timing_covers_en_failure_and_review_render(tmp_path):
    """打点覆盖降级/评审两条路径：英文版翻译失败（降级跳过）仍发 en；评审模式
    （review=True）走评审产物路径也发 render，且不走英文版块（无 en）。"""
    llm = LLM(api_key="test")
    calls = {"n": 0}

    def _chat(s, u, m):
        calls["n"] += 1
        if calls["n"] == 1:
            return FIXTURE.read_text(encoding="utf-8")  # N4 编排正常
        return "totally not json {broken"                # 翻译两次解析均失败 → LLMParseError

    llm._chat = _chat
    events = []
    result = run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path,
                          lambda n, m: events.append((n, m)))
    assert result.en_html_path is None
    stages = {json.loads(m)["stage"] for n, m in events if n == "timing"}
    assert "en" in stages and "render" in stages

    events.clear()
    calls["n"] = 0                                     # 评审跑：首次调用重新回中文 fixture
    run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm, tmp_path / "review",
                 lambda n, m: events.append((n, m)), review=True)
    stages = {json.loads(m)["stage"] for n, m in events if n == "timing"}
    assert "render" in stages and "en" not in stages


def test_timed_emits_even_on_exception_and_silent_when_none():
    """timed 上下文管理器：退出时无论是否异常都发事件；events=None 静默零开销；
    emit_timing 的 seconds 四舍五入到 2 位。"""
    from trip_agent.timing import emit_timing, timed
    events = []
    with pytest.raises(ValueError):
        with timed(lambda n, m: events.append((n, m)), "boom"):
            raise ValueError("x")
    assert [n for n, _ in events] == ["timing"]
    payload = json.loads(events[0][1])
    assert payload["stage"] == "boom" and payload["seconds"] >= 0
    with timed(None, "silent"):
        pass
    assert len(events) == 1
    emit_timing(lambda n, m: events.append((n, m)), "round", 0.123456)
    assert json.loads(events[1][1]) == {"stage": "round", "seconds": 0.12}

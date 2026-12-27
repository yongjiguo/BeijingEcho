# agent/tests/test_chat.py
from trip_agent.chat import chat_turn, ChatTurnResult
from trip_agent.requirement import RequirementState
from trip_agent.llm import LLM, LLMError

def LLM_with(fake_responses):
    import json as _json
    llm = LLM(api_key="test")
    seq = iter(fake_responses)
    llm._chat = lambda s, u, mt: next(seq)
    return llm

def test_n1_system_directs_optional_hotel_question():
    """N1 提示词：八要素（含酒店，可选）；追问轮/确认语各给一次询问机会；patch 键含 hotel。"""
    from trip_agent.chat import N1_SYSTEM
    assert "八要素" in N1_SYSTEM
    assert "酒店" in N1_SYSTEM
    assert "hotel" in N1_SYSTEM            # patch 键清单里必须出现，否则抽取不到
    assert "一次" in N1_SYSTEM             # 明确"只问一次"的边界


def test_multi_element_single_turn():  # Review Focus #1
    llm = LLM_with(['{"reply": "好的，确认一下：12月27日成都出发，两大一小去三亚5天，对吗？", "patch": {"origin": "成都", "destination": "三亚", "days": 5, "adults": 2, "children": 1, "start_date": "2026-12-27"}, "destination_vague": false}'])
    state = RequirementState()
    r = chat_turn(state, [], "下周六带爸妈和娃从成都去三亚玩5天", llm)
    assert r.reply and isinstance(r.patch, dict)
    # patch 未应用前 state 不变，应用后 ready 由控制器负责
    state.apply_patch(r.patch)
    assert state.is_ready() and not r.candidates_needed

def test_destination_vague_triggers_candidates():  # "暖和的地方"
    llm = LLM_with(['{"reply": "想去暖和的地方，我给你几个候选！", "patch": {"origin": "成都", "days": 5, "adults": 2, "start_date": "2026-12-26"}, "destination_vague": true}'])
    state = RequirementState()
    r = chat_turn(state, [], "12月下旬从成都出发，两口子去暖和的地方玩5天", llm)
    assert r.candidates_needed is True
    state.apply_patch(r.patch)
    assert state.missing_core() == ["destination"]

def test_ready_validity_guard():  # Review Focus #2：LLM 谎报 ready
    llm = LLM_with(['{"reply": "齐了！", "patch": {"origin": "成都"}, "destination_vague": false}'])
    state = RequirementState()
    r = chat_turn(state, [], "成都", llm)
    assert state.missing_core() != []  # 控制器以状态机判定为准

def test_prompt_carries_history_and_state(monkeypatch):
    captured = {}
    llm = LLM(api_key="test")
    def fake_chat(system, user, mt):
        captured["user"] = user
        return '{"reply": "ok", "patch": {}, "destination_vague": false}'
    llm._chat = fake_chat
    state = RequirementState(origin="成都")
    chat_turn(state, [{"role": "user", "content": "你好"}, {"role": "assistant", "content": "你好呀"}], "去北京", llm)
    assert "成都" in captured["user"] and "去北京" in captured["user"]
    assert "今天" in captured["user"]  # D1：日期锚点必须注入，否则相对日期无法解析

def test_non_dict_output_returns_parse_fail_reply():  # Task 5 携带裁决修复 #1：非 dict 兜底为解析失败文案
    llm = LLM_with(['null'])  # json.loads → None（非 dict），不得返回空 reply
    state = RequirementState()
    r = chat_turn(state, [], "随便聊聊", llm)
    assert "无法解析" in r.reply
    assert r.patch == {} and r.candidates_needed is False

def test_llm_error_returns_honest_service_failure():  # 兜底文案改造：LLMError 如实透出原因（429 额度样貌）
    llm = LLM(api_key="test")
    def fake_chat(system, user, mt):
        raise LLMError("HTTP 429: quota exceeded")
    llm._chat = fake_chat
    state = RequirementState()
    r = chat_turn(state, [], "去北京玩2天", llm)
    assert "调用失败" in r.reply and "额度" in r.reply
    assert "429" in r.reply  # 真实错误原因截断透出，用户可见问题本质
    assert r.patch == {} and r.candidates_needed is False

def test_llm_parse_error_returns_parse_fail_reply():  # 兜底文案改造：LLMParseError 提示重发
    llm = LLM_with(["这不是JSON", "这不是JSON"])  # 两次解析均失败 → LLMParseError
    state = RequirementState()
    r = chat_turn(state, [], "去北京玩2天", llm)
    assert "无法解析" in r.reply
    assert r.patch == {} and r.candidates_needed is False

def test_vague_string_false_does_not_trigger():  # Task 5 携带裁决修复 #2："false" 字符串不触发 N2
    llm = LLM_with(['{"reply": "ok", "patch": {"origin": "成都"}, "destination_vague": "false"}'])
    state = RequirementState()
    r = chat_turn(state, [], "从成都出发", llm)
    assert r.candidates_needed is False  # bool("false") 曾误判 True

# ---- M2b-1：对话中抽取偏好/否定规则沉淀为 insight_patch ----

def test_chat_extracts_insight_patch():
    """用户否定偏好（"我不吃辣，别推荐川菜"）→ insight_patch 非空，
    text 含关键词"辣"，元素形状含 text + dest。"""
    llm = LLM_with(['{"reply": "好的，记下了", "patch": {}, "destination_vague": false}'])
    state = RequirementState(destination="三亚")
    r = chat_turn(state, [], "我不吃辣，别推荐川菜", llm)
    assert r.insight_patch                       # 非空
    assert any("辣" in item["text"] for item in r.insight_patch)
    assert all({"text", "dest"} <= set(item) for item in r.insight_patch)

def test_chat_no_insight_patch_for_neutral_message():
    """中性叙述（无否定/偏好信号）→ insight_patch 为空列表。"""
    llm = LLM_with(['{"reply": "好的", "patch": {}, "destination_vague": false}'])
    state = RequirementState()
    r = chat_turn(state, [], "我想去北京玩三天", llm)
    assert r.insight_patch == []

def test_chat_insight_patch_survives_llm_error():
    """LLM 失败兜底路径同样回填 insight_patch（规则源自用户话语，不依赖 LLM）。"""
    llm = LLM(api_key="test")
    def fake_chat(system, user, mt):
        raise LLMError("HTTP 429: quota exceeded")
    llm._chat = fake_chat
    state = RequirementState()
    r = chat_turn(state, [], "不要安排辣的餐厅", llm)
    assert r.insight_patch and any("辣" in item["text"] for item in r.insight_patch)

# ---- 修复轮：收紧抽取，消除疑问/中性句误命中，并补召回忌口表达 ----

def test_chat_choice_question_not_extracted():
    """「你要不要去长城？」是正反问（要不要），属询问而非偏好，不得沉淀。"""
    llm = LLM_with(['{"reply": "好", "patch": {}, "destination_vague": false}'])
    state = RequirementState(destination="北京")
    r = chat_turn(state, [], "你要不要去长城？", llm)
    assert r.insight_patch == []

def test_chat_choice_sentence_without_qmark_not_extracted():
    """「要不要安排一天购物」无问号但仍是正反问，不得沉淀。"""
    llm = LLM_with(['{"reply": "好", "patch": {}, "destination_vague": false}'])
    state = RequirementState()
    r = chat_turn(state, [], "要不要安排一天购物", llm)
    assert r.insight_patch == []

def test_chat_anota_like_phrase_not_extracted():
    """「我们喜不喜欢海边都行」含"喜不喜欢"正反问，是中性态度，不得沉淀。"""
    llm = LLM_with(['{"reply": "好", "patch": {}, "destination_vague": false}'])
    state = RequirementState()
    r = chat_turn(state, [], "我们喜不喜欢海边都行", llm)
    assert r.insight_patch == []

def test_chat_recalls_cannot_eat_spicy():
    """补召回：「我不能吃辣」应命中为忌口偏好（不能吃）。"""
    llm = LLM_with(['{"reply": "好", "patch": {}, "destination_vague": false}'])
    state = RequirementState()
    r = chat_turn(state, [], "我不能吃辣", llm)
    assert r.insight_patch and any("辣" in item["text"] for item in r.insight_patch)

def test_chat_recalls_not_too_good_at_spicy():
    """补召回：「不太能吃辣」应命中为忌口偏好（不太能吃）。"""
    llm = LLM_with(['{"reply": "好", "patch": {}, "destination_vague": false}'])
    state = RequirementState()
    r = chat_turn(state, [], "不太能吃辣", llm)
    assert r.insight_patch and any("辣" in item["text"] for item in r.insight_patch)

# ---- Task 10：提问即暂停协议（N1_SYSTEM 预算是可选项 + 核心要素齐后停追问） ----

def test_n1_system_budget_optional_and_stop_asking_when_core_ready():
    """N1_SYSTEM 明确「预算是可选项、不主动追问」，且「核心要素已齐时不再追问可选项」。"""
    from trip_agent.chat import N1_SYSTEM
    assert "预算（可选" in N1_SYSTEM                    # 预算标注为可选
    assert "不要再追问预算" in N1_SYSTEM                 # 核心要素齐后停止追问可选项
    assert "核心要素" in N1_SYSTEM                      # 以核心要素作为停追问判据
    # 既有约定不得破坏：出发地可选、相对日期锚点、patch 键清单、destination_vague
    assert "出发地非必问项" in N1_SYSTEM
    assert "今天：" in N1_SYSTEM
    assert "destination_vague" in N1_SYSTEM
    assert "origin/destination/start_date" in N1_SYSTEM


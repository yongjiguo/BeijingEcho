# agent/tests/test_llm.py
import io
import json
import urllib.error
import urllib.request

import pytest
from trip_agent.llm import DEFAULT_MAX_TOKENS, HTTP_TIMEOUT, FakeLLM, LLM, LLMParseError, strip_fences

def test_orchestration_limits():
    # Fix round 2 裁决：M4 编排需要 thinking(~6368)+tripData 正文(~5000-7000) ≈ 11000-13000
    # completion tokens，8000 必截断；16000 @68.5 tok/s ≈ 234s，120s 必超时，300s 留余量。
    assert HTTP_TIMEOUT == 300
    assert DEFAULT_MAX_TOKENS == 16000

def test_strip_fences():
    assert strip_fences("```json\n{\"a\":1}\n```") == "{\"a\": 1}".replace(" ", "")

def test_complete_json_parses(monkeypatch):
    fake = FakeLLM(["{\"ok\": true}"])
    llm = LLM(api_key="test")
    monkeypatch.setattr(llm, "_chat", lambda system, user, mt: fake.next())
    assert llm.complete_json("sys", "user") == {"ok": True}

def test_retry_once_then_raise(monkeypatch):  # Review Focus #1 的一半：解析层
    fake = FakeLLM(["not json at all", "still not {json"])
    llm = LLM(api_key="test")
    monkeypatch.setattr(llm, "_chat", lambda system, user, mt: fake.next())
    with pytest.raises(Exception):
        llm.complete_json("sys", "user")
    assert fake.used == 2

def test_resend_carries_json_syntax_hint(monkeypatch):
    """语法层加固（2026-12-19）：解析失败后的第二次调用不再“原样重发”。

    实测两次独立失败（`"duration":120分钟"` 缺左引号 / 长输出整段坏）证明
    盲掷式重发的命中率不足——第二次必须带上出错位置、错误类型与出错原文，
    并要求字符串值用双引号。
    """
    bad = '{"a": 1, "b": 2分钟"}'      # 值缺左引号 → JSONDecodeError
    good = '{"a": 1, "b": "2分钟"}'
    seen: list[str] = []
    fake = FakeLLM([bad, good])
    llm = LLM(api_key="test")
    monkeypatch.setattr(llm, "_chat", lambda system, user, mt: (seen.append(user), fake.next())[1])
    assert llm.complete_json("sys", "原始需求") == {"a": 1, "b": "2分钟"}
    assert seen[0] == "原始需求"                     # 首次调用不夹带任何提示
    assert seen[1].startswith("原始需求")             # 原 user 内容保留
    assert "Expecting" in seen[1]                    # 带 json 的错误类型
    assert "2分钟" in seen[1]                        # 带出错位置原文
    assert "双引号" in seen[1]                        # 带明确的修正要求

# ---- 以下为接口契约中上述 brief 用例未覆盖行为的补充锁定（全部不真实外呼） ----

class _FakeResponse:
    def __init__(self, payload: bytes, status: int = 200):
        self._payload = payload
        self.status = status

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

def _capture_urlopen(monkeypatch, content: str = "{\"x\": 1}", status: int = 200):
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["headers"] = {k.lower(): v for k, v in req.header_items()}
        captured["body"] = json.loads(req.data.decode("utf-8"))
        captured["timeout"] = timeout
        payload = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
        return _FakeResponse(payload, status)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return captured

def test_strip_fences_generic_fence():
    assert strip_fences("```\n  {\"b\":2}  \n```") == "{\"b\":2}"

def test_strip_fences_no_fence():
    assert strip_fences("  {\"c\": 3}\n") == "{\"c\": 3}"

def test_env_key_fallback(monkeypatch):
    monkeypatch.setenv("MINIMAX_API_KEY", "env-key")
    assert LLM().api_key == "env-key"

def test_explicit_key_wins(monkeypatch):
    monkeypatch.setenv("MINIMAX_API_KEY", "env-key")
    assert LLM(api_key="explicit").api_key == "explicit"

def test_default_base_url():
    assert LLM(api_key="k").base_url == "https://api.minimax.cn"
    assert LLM(api_key="k", base_url="http://localhost:9999/").base_url == "http://localhost:9999"

def test_key_missing_fails_fast(monkeypatch):
    monkeypatch.delenv("MINIMAX_API_KEY", raising=False)
    with pytest.raises(Exception):
        LLM().complete_json("sys", "user")

def test_chat_posts_contract_and_extracts_content(monkeypatch):
    captured = _capture_urlopen(monkeypatch, content="{\"x\": 1}")
    llm = LLM(api_key="test")
    assert llm._chat("sys", "usr", 512) == "{\"x\": 1}"
    assert captured["url"] == "https://api.minimax.cn/v1/chat/completions"
    assert captured["headers"]["authorization"] == "Bearer test"
    assert captured["headers"]["content-type"] == "application/json"
    assert captured["timeout"] == 300
    assert captured["body"]["model"] == "MiniMax-M3.1-Flash"
    assert "response_format" not in captured["body"]  # MiniMax 端点支持不明确，默认不发
    assert captured["body"]["reasoning_effort"] == "low"  # thinking 不可关闭，压到 low 档防 reasoning 吃满 token 预算
    assert captured["body"]["temperature"] == 0.2  # 降温度降采样方差（原 1.0，见 llm.TEMPERATURE 注释）
    assert captured["body"]["max_completion_tokens"] == 512
    assert captured["body"]["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "usr"},
    ]

def test_chat_http_error_raises_llm_error(monkeypatch):
    llm = LLM(api_key="test")

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"bad key"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(Exception, match="401") as exc_info:
        llm._chat("sys", "usr", 100)
    assert "bad key" in str(exc_info.value)

def test_chat_bad_payload_raises_llm_error(monkeypatch):
    llm = LLM(api_key="test")

    def fake_urlopen(req, timeout=None):
        return _FakeResponse(b"not a json body")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(Exception):
        llm._chat("sys", "usr", 100)

def test_parse_error_message_contains_both_fragments(monkeypatch):
    fake = FakeLLM(["first bad {", "second bad }"])
    llm = LLM(api_key="test")
    monkeypatch.setattr(llm, "_chat", lambda system, user, mt: fake.next())
    with pytest.raises(LLMParseError) as exc_info:
        llm.complete_json("sys", "user")
    msg = str(exc_info.value)
    assert "first bad" in msg and "second bad" in msg
    assert fake.used == 2

def test_complete_json_fence_wrapped_output(monkeypatch):
    fake = FakeLLM(["```json\n{\"ok\": 7}\n```"])
    llm = LLM(api_key="test")
    monkeypatch.setattr(llm, "_chat", lambda system, user, mt: fake.next())
    assert llm.complete_json("sys", "user") == {"ok": 7}
    assert fake.used == 1  # 剥围栏后首次即成功，不重发

# ---- 括号兜底（2026-12-19 根因：days→hotels 边界偶发多吐一个 `}`） ----
# 实测 7 次真实输出中 4 次尾部为 `..."}}]}],` 而非 `..."}}]}],`（多一个 `}`），
# pos 恒为 6125——整段 ~6.5KB 输出作废并触发 LLMParseError → 评审提交 503。
# 该手误是单字符级的，故在"两次解析都失败"后做确定性有界最小编辑，能救回就不抛错。

def test_complete_json_repairs_extra_closing_brace(monkeypatch):
    """days→hotels 边界多一个 `}`：对称夹具，两次输出都坏也救回，不再抛 LLMParseError。"""
    bad = '{"days":[{"activities":[{"a":1}]}}],"hotels":[]}'
    fake = FakeLLM([bad, bad])
    llm = LLM(api_key="test")
    monkeypatch.setattr(llm, "_chat", lambda system, user, mt: fake.next())
    assert llm.complete_json("sys", "user") == {
        "days": [{"activities": [{"a": 1}]}], "hotels": []}
    assert fake.used == 2

def test_complete_json_repairs_missing_closing_brackets(monkeypatch):
    """截断形态（`{` / `[` 未闭合）→ 按未闭合栈补齐右括号救回。"""
    bad = '{"a": [1, 2'
    fake = FakeLLM([bad, bad])
    llm = LLM(api_key="test")
    monkeypatch.setattr(llm, "_chat", lambda system, user, mt: fake.next())
    assert llm.complete_json("sys", "user") == {"a": [1, 2]}
    assert fake.used == 2

def test_repair_json_returns_none_when_unfixable():
    """有界最小编辑救不回的坏文本 → None（调用方仍抛 LLMParseError）。"""
    import json as _json
    from trip_agent.llm import repair_json
    text = "not json at all"
    try:
        _json.loads(text)
        raise AssertionError("夹具本身就不是坏 JSON")
    except _json.JSONDecodeError as exc:
        assert repair_json(text, exc) is None

# ---- token 用量记录（M1 审查欠账补齐：last_usage 单次 + total_usage 累计） ----

def test_usage_recorded_and_accumulates_across_calls(monkeypatch):
    """真实 _chat 路径解析响应 usage：last_usage 记单次，total_usage 两次调用累计。"""
    payload = json.dumps({
        "choices": [{"message": {"content": "{\"ok\": 1}"}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130},
    }).encode("utf-8")
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResponse(payload))
    llm = LLM(api_key="test")
    assert llm.complete_json("sys", "usr") == {"ok": 1}
    assert llm.last_usage == {"prompt_tokens": 100, "completion_tokens": 30,
                              "total_tokens": 130}
    assert llm.total_usage == {"prompt_tokens": 100, "completion_tokens": 30,
                               "total_tokens": 130}
    llm.complete_json("sys", "usr")  # 第二次调用验证累加
    assert llm.total_usage == {"prompt_tokens": 200, "completion_tokens": 60,
                               "total_tokens": 260}
    assert llm.last_usage == {"prompt_tokens": 100, "completion_tokens": 30,
                              "total_tokens": 130}  # last 仍是单次值

def test_usage_missing_defaults_zero(monkeypatch):
    """响应无 usage 键：last_usage/total_usage 全 0，不炸；构造时初始值同口径。"""
    assert LLM(api_key="test").total_usage == {"prompt_tokens": 0,
                                               "completion_tokens": 0,
                                               "total_tokens": 0}
    payload = json.dumps({"choices": [{"message": {"content": "{\"ok\": 1}"}}]}).encode("utf-8")
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResponse(payload))
    llm = LLM(api_key="test")
    assert llm.complete_json("sys", "usr") == {"ok": 1}
    assert llm.last_usage == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    assert llm.total_usage == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

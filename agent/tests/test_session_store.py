# agent/tests/test_session_store.py
from trip_agent.session_store import SessionStore
from trip_agent.requirement import RequirementState

def test_message_roundtrip_and_order(tmp_path):
    st = SessionStore(tmp_path / "s.sqlite")
    sid = st.create_session()
    st.add_message(sid, "user", "你好")
    st.add_message(sid, "assistant", "你好呀")
    msgs = st.recent_messages(sid, limit=6)
    assert [m["content"] for m in msgs] == ["你好", "你好呀"]

def test_state_persistence(tmp_path):  # Review Focus #4 隔离基础
    st = SessionStore(tmp_path / "s.sqlite")
    s1, s2 = st.create_session(), st.create_session()
    state = RequirementState(origin="成都", destination="三亚")
    st.save_state(s1, state)
    assert st.get_state(s1).destination == "三亚"
    assert st.get_state(s2).destination is None  # 会话隔离

def test_plan_dir(tmp_path):
    st = SessionStore(tmp_path / "s.sqlite")
    sid = st.create_session()
    assert st.get_plan_dir(sid) is None
    st.set_plan_dir(sid, "beijing-2d")
    assert st.get_plan_dir(sid) == "beijing-2d"

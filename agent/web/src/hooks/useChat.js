import { useCallback, useRef, useState } from "react";
import { chatStream, planStream } from "../api/client";

/**
 * 对话状态机 hook：管理 SSE 六事件（message/state/candidates/progress/result/
 * error）与消息列表、busy 标志。行为对齐既有 index.html 的 onEvent 分发。
 */
export function useChat() {
  const [messages, setMessages] = useState([]);
  const [requirement, setRequirement] = useState(null);
  const [missing, setMissing] = useState([]);
  const [candidates, setCandidates] = useState(null);
  const [progress, setProgress] = useState([]);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const sessionIdRef = useRef(null);

  const onEvent = useCallback((ev, data) => {
    if (!ev) return;
    if (ev === "message") {
      if (data && data.role === "user") {
        setMessages((m) => [...m, { role: "user", text: data.text }]);
      } else {
        setMessages((m) => [...m, { role: "assistant", text: data ? data.text : "" }]);
      }
    } else if (ev === "state") {
      if (data && data.session_id) sessionIdRef.current = data.session_id;
      setRequirement(data ? data.requirement : null);
      setMissing(data && Array.isArray(data.missing) ? data.missing : []);
    } else if (ev === "candidates") {
      setCandidates(data || null);
    } else if (ev === "progress") {
      setProgress((p) => [...p, { node: data ? data.node : "", message: data ? data.message : "" }]);
    } else if (ev === "result") {
      setResult(data || null);
    } else if (ev === "error") {
      setError(data && data.message ? data.message : "未知错误");
    }
  }, []);

  const runStream = useCallback(
    async (starter) => {
      if (busy) return;
      setError(null);
      setBusy(true);
      try {
        await starter(onEvent);
      } catch (err) {
        setError("连接异常：" + err);
      } finally {
        setBusy(false);
      }
    },
    [busy, onEvent]
  );

  /** 发送一条用户消息：本地回显 + POST /api/chat。 */
  const send = useCallback(
    (text) => {
      const msg = (text || "").trim();
      if (!msg || busy) return;
      setMessages((m) => [...m, { role: "user", text: msg }]);
      runStream((onEventFn) =>
        chatStream({ sessionId: sessionIdRef.current, message: msg }, onEventFn)
      );
    },
    [busy, runStream]
  );

  /** 起规划：POST /api/plan（可选 destination_choice 回填目的地）。 */
  const startPlan = useCallback(
    (destinationChoice) => {
      if (busy || !sessionIdRef.current) return;
      runStream((onEventFn) =>
        planStream({ sessionId: sessionIdRef.current, destinationChoice }, onEventFn)
      );
    },
    [busy, runStream]
  );

  return {
    messages,
    requirement,
    missing,
    candidates,
    progress,
    result,
    error,
    busy,
    send,
    startPlan,
    sessionId: sessionIdRef.current,
  };
}

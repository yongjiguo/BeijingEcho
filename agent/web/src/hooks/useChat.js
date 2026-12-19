import { useCallback, useRef, useState } from "react";
import { chatStream, planStream } from "../api/client";

/**
 * 对话状态机 hook：把 SSE 六事件（message/state/candidates/progress/result/
 * error）消费为一串有序「区块」（blocks），逐项对齐旧页 index.html 的
 * onEvent 分发（932-948）与各 render* 的 append 行为（DOM 只追加不重排）。
 * 时间线为单例块（首条 progress 创建、后续原地更新，同旧 ensureTimeline）。
 */
export function useChat() {
  const [blocks, setBlocks] = useState([]);
  const [busy, setBusy] = useState(false);
  const [typing, setTyping] = useState(false);
  const sessionIdRef = useRef(null);
  const busyRef = useRef(false);
  const ctaShownRef = useRef(false);

  const appendBlocks = useCallback((...items) => {
    setBlocks((prev) => [...prev, ...items]);
  }, []);

  // progress → 复用单一 timeline 块；同组旧消息折叠只留最新。
  const upsertTimeline = useCallback((node, message) => {
    setBlocks((prev) => {
      const idx = prev.findIndex((b) => b.type === "timeline");
      if (idx === -1) {
        return [
          ...prev,
          { type: "timeline", steps: [{ node, message }], current: node, finished: false },
        ];
      }
      const copy = prev.slice();
      const tl = copy[idx];
      const steps = tl.steps.slice();
      const found = steps.find((s) => s.node === node);
      if (found) found.message = message;
      else steps.push({ node, message });
      copy[idx] = { ...tl, steps, current: node, finished: false };
      return copy;
    });
  }, []);

  const finishTimeline = useCallback(() => {
    setBlocks((prev) =>
      prev.map((b) => (b.type === "timeline" ? { ...b, finished: true } : b))
    );
  }, []);

  const onEvent = useCallback(
    (ev, data) => {
      if (!ev) return;
      setTyping(false);
      if (ev === "message") {
        const role = data && data.role === "user" ? "user" : "assistant";
        appendBlocks({ type: "message", role, text: data ? data.text : "" });
      } else if (ev === "state") {
        if (data && data.session_id) sessionIdRef.current = data.session_id;
        const missing = data && Array.isArray(data.missing) ? data.missing : [];
        appendBlocks({
          type: "requirement",
          requirement: data ? data.requirement : null,
          missing,
        });
        // 要素齐（missing=[]）且未自动开工 → 显示「开始规划」CTA（同旧 showPlanCta，仅一次）
        if (missing.length === 0 && !ctaShownRef.current) {
          ctaShownRef.current = true;
          appendBlocks({ type: "cta" });
        }
      } else if (ev === "candidates") {
        const reply = data && data.reply;
        if (reply) appendBlocks({ type: "message", role: "assistant", text: reply });
        appendBlocks({ type: "candidates", candidates: (data && data.candidates) || [] });
      } else if (ev === "progress") {
        upsertTimeline(data ? data.node : "", data ? data.message : "");
      } else if (ev === "result") {
        finishTimeline();
        appendBlocks(
          {
            type: "result",
            planUrl: data ? data.plan_url : "",
            summary: data ? data.summary : "",
            detail: data ? data.detail : null,
          },
          { type: "preview", planUrl: data ? data.plan_url : "" }
        );
      } else if (ev === "error") {
        appendBlocks({ type: "error", message: data && data.message ? data.message : "未知错误" });
      }
    },
    [appendBlocks, upsertTimeline, finishTimeline]
  );

  const runStream = useCallback(
    async (starter) => {
      if (busyRef.current) return;
      busyRef.current = true;
      setBusy(true);
      setTyping(true);
      try {
        await starter(onEvent);
      } catch (err) {
        onEvent("error", { message: "连接异常：" + err });
      } finally {
        busyRef.current = false;
        setBusy(false);
        setTyping(false);
      }
    },
    [onEvent]
  );

  /** 发送一条用户消息：本地回显 + POST /api/chat。 */
  const send = useCallback(
    (text) => {
      const msg = (text || "").trim();
      if (!msg || busyRef.current) return;
      appendBlocks({ type: "message", role: "user", text: msg });
      runStream((ev) => chatStream({ sessionId: sessionIdRef.current, message: msg }, ev));
    },
    [appendBlocks, runStream]
  );

  /** 起规划：POST /api/plan（choice 非空时回显用户选择并作为 destination_choice）。 */
  const startPlan = useCallback(
    (choice) => {
      if (busyRef.current) return;
      if (choice) appendBlocks({ type: "message", role: "user", text: "选择目的地：" + choice });
      runStream((ev) =>
        planStream({ sessionId: sessionIdRef.current, destinationChoice: choice }, ev)
      );
    },
    [appendBlocks, runStream]
  );

  return { blocks, busy, typing, send, startPlan, sessionId: sessionIdRef.current };
}

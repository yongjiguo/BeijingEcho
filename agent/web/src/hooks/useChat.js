import { useCallback, useRef, useState } from "react";
import { chatStream, planStream } from "../api/client";

/**
 * 对话状态机 hook：把 SSE 六事件（message/state/candidates/progress/result/
 * error）消费为一串有序「区块」（blocks），逐项对齐旧页 index.html 的
 * onEvent 分发（932-948）与各 render* 的 append 行为（DOM 只追加不重排）。
 * 时间线为单例块（首条 progress 创建、后续原地更新，同旧 ensureTimeline）。
 *
 * 并发流改造（Step 3）：planning 流与 chat 流各自持有独立的忙标志与打字标志，
 * 互不耦合——规划进行中仍可发送 chat（走 POST /api/chat），两条流的事件都
 * 追加到同一 blocks；时间线/结果卡等既有区块只被本流相关事件原地更新，
 * 不会被另一条流的事件清空或覆盖。同一路流仍各自互斥（chat 不可并发 chat、
 * planning 不可并发 planning），确保不重复起流。
 */
export function useChat() {
  const [blocks, setBlocks] = useState([]);
  const [planning, setPlanning] = useState(false); // planning 流进行中
  const [chatting, setChatting] = useState(false); // chat 流进行中
  const [planTyping, setPlanTyping] = useState(false);
  const [chatTyping, setChatTyping] = useState(false);
  const sessionIdRef = useRef(null);
  const planBusyRef = useRef(false); // planning 流互斥
  const chatBusyRef = useRef(false); // chat 流互斥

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
        // 要素齐（missing=[]）→ 本轮消息下方显示「开始规划」CTA。用户反馈：服务层
        // 文案写「点击下方按钮」，按钮就必须在其下方，且**全程只保留最新一个**（不累积）。
        // 故先移除已有 cta 再在末尾追加一个——CTA 始终紧跟最新确认文案。
        if (missing.length === 0) {
          setBlocks((prev) => [...prev.filter((b) => b.type !== "cta"), { type: "cta" }]);
        }
      } else if (ev === "candidates") {
        const reply = data && data.reply;
        if (reply) appendBlocks({ type: "message", role: "assistant", text: reply });
        appendBlocks({ type: "candidates", candidates: (data && data.candidates) || [] });
      } else if (ev === "progress") {
        // 规划已开工 → 移除「开始规划」CTA（不再需要，且避免旧按钮残留）。
        setBlocks((prev) => prev.filter((b) => b.type !== "cta"));
        upsertTimeline(data ? data.node : "", data ? data.message : "");
      } else if (ev === "result") {
        finishTimeline();
        const detail = data ? data.detail : null;
        appendBlocks(
          {
            type: "result",
            planUrl: data ? data.plan_url : "",
            summary: data ? data.summary : "",
            detail,
          },
          {
            type: "preview",
            planUrl: data ? data.plan_url : "",
            // 英文产物链接（无则 null）：预览卡据此启用/禁用「English」切换钮
            enUrl: detail ? detail.en_plan_url || null : null,
          }
        );
      } else if (ev === "error") {
        appendBlocks({
          type: "error",
          message: data && data.message ? data.message : "未知错误",
          usage: data && data.usage ? data.usage : null,
        });
      }
    },
    [appendBlocks, upsertTimeline, finishTimeline]
  );

  /**
   * 通用流运行器：每路流自带 busyRef/setBusy/setTyping 三件套，状态互不影响。
   * 首个事件或流结束即关闭该路打字标志（对齐旧页任一事件 removeTyping）。
   */
  const runStream = useCallback(
    async (starter, { busyRef, setBusy, setTyping }) => {
      busyRef.current = true;
      setBusy(true);
      setTyping(true);
      let gotEvent = false;
      const handle = (ev, data) => {
        if (!gotEvent) {
          gotEvent = true;
          setTyping(false);
        }
        onEvent(ev, data);
      };
      try {
        await starter(handle);
      } catch (err) {
        handle("error", { message: "连接异常：" + err });
      } finally {
        busyRef.current = false;
        setBusy(false);
        setTyping(false);
      }
    },
    [onEvent]
  );

  /**
   * 发送一条用户消息：本地回显 + POST /api/chat。
   * 仅受 chat 流自身互斥约束，规划进行中亦可发送（不与 planning 流耦合）。
   */
  const send = useCallback(
    (text) => {
      const msg = (text || "").trim();
      if (!msg || chatBusyRef.current) return;
      appendBlocks({ type: "message", role: "user", text: msg });
      runStream(
        (ev) => chatStream({ sessionId: sessionIdRef.current, message: msg }, ev),
        { busyRef: chatBusyRef, setBusy: setChatting, setTyping: setChatTyping }
      );
    },
    [appendBlocks, runStream]
  );

  /** 起规划：POST /api/plan（choice 非空时回显用户选择并作为 destination_choice）。 */
  const startPlan = useCallback(
    (choice) => {
      if (planBusyRef.current) return;
      if (choice) appendBlocks({ type: "message", role: "user", text: "选择目的地：" + choice });
      runStream(
        (ev) => planStream({ sessionId: sessionIdRef.current, destinationChoice: choice }, ev),
        { busyRef: planBusyRef, setBusy: setPlanning, setTyping: setPlanTyping }
      );
    },
    [appendBlocks, runStream]
  );

  return {
    blocks,
    planning,
    chatting,
    typing: planTyping || chatTyping,
    send,
    startPlan,
    sessionId: sessionIdRef.current,
  };
}

import { useCallback, useEffect, useRef, useState } from "react";
import { chatStream, planStream, fetchSession, requestTextSummary } from "../api/client";

// 「当前任务」= 当前会话 id（会话 = 一个任务，2026-12-20 用户确认口径）。
// 落 localStorage：这是数据隔离的一半——刷新后回到同一任务，而不是像旧版
// 只放在内存 ref 里、刷新即丢（丢了会新建会话，旧任务的产物变成孤儿）。
const SESSION_LS_KEY = "tripAgent:session";

function readStoredSession() {
  try {
    return localStorage.getItem(SESSION_LS_KEY) || null;
  } catch (err) {
    return null; // 隐私模式等读失败：退化为「无当前任务」
  }
}

function storeSession(sid) {
  try {
    if (sid) localStorage.setItem(SESSION_LS_KEY, sid);
    else localStorage.removeItem(SESSION_LS_KEY);
  } catch (err) {
    /* 写失败不影响主流程 */
  }
}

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
  // 「文字摘要」（2026-12-24）：要素齐后 CTA 第一阶段是「文字摘要」，出完摘要才切到
  // 第二阶段的「开始规划」——summaryDone 即当前是否已出过摘要（重放时由接口补给）。
  const [summarizing, setSummarizing] = useState(false);
  const [summaryDone, setSummaryDone] = useState(false);
  // 当前任务（会话）id：初值取 localStorage（刷新回到同一任务）；拿到服务端
  // session_id 后写回 state 与 localStorage。
  const [sessionId, setSessionId] = useState(() => readStoredSession());
  // 当前任务名（2026-12-26）：顶栏标识当前对话用——后端口径「用户重命名 > 目的地 >
  // 首条用户消息前16字 > 未命名行程」，/api/sessions/{id} 与列表接口都已带 title。
  // 空串 = 无会话/新任务 → 顶栏回落显示品牌副标题「AI 旅行规划」。
  const [sessionTitle, setSessionTitle] = useState("");
  const sessionIdRef = useRef(sessionId);
  const planBusyRef = useRef(false); // planning 流互斥
  const chatBusyRef = useRef(false); // chat 流互斥
  const summaryBusyRef = useRef(false); // 文字摘要请求互斥（防连点重复烧 token）
  const summaryDoneRef = useRef(false); // summaryDone 镜像（SSE 回调里读，避免闭包过期）
  const reviewSeqRef = useRef(0); // 评审块自增 id（定版回填时用于定位替换）
  const loadSessionRef = useRef(null); // planning 轮询回调里重放用（避免自引用依赖）
  const chatStaleRef = useRef(false); // chat 404 会话失效标记（自愈重发 2026-12-29）
  const sendRef = useRef(null); // 最新 send 引用（404 自愈自动重发用，避免 useCallback 自引用）

  const appendBlocks = useCallback((...items) => {
    setBlocks((prev) => [...prev, ...items]);
  }, []);

  // progress → 复用单一 timeline 块；同组旧消息折叠只留最新。
  // 子步骤前缀 → 父步骤聚合（2026-12-28）：collect.* 归 n3（采集各路）、n4s.* 归 n4
  // （编排细分：精选卡/编排尝试/衔接复检）。子步骤不占 5 步计数，current 保持父节点。
  const upsertTimeline = useCallback((node, message) => {
    setBlocks((prev) => {
      const idx = prev.findIndex((b) => b.type === "timeline");
      const SUB_PARENTS = {
        "collect.": ["n3", "多源信息采集"],
        "n4s.": ["n4", "智能行程编排"],
      };
      const sub = typeof node === "string"
        ? Object.entries(SUB_PARENTS).find(([pfx]) => node.startsWith(pfx))
        : null;
      if (idx === -1) {
        const tl = sub
          ? {
              type: "timeline",
              steps: [{ node: sub[1][0], message: sub[1][1], subs: [{ node, message }] }],
              current: sub[1][0],
              finished: false,
            }
          : { type: "timeline", steps: [{ node, message }], current: node, finished: false };
        return [...prev, tl];
      }
      const copy = prev.slice();
      const tl = copy[idx];
      const steps = tl.steps.slice();
      if (sub) {
        const [pfx, [parent, label]] = sub;
        const ni = steps.findIndex((s) => s.node === parent);
        const base = ni >= 0 ? steps[ni] : { node: parent, message: label };
        const parentStep = { ...base, subs: (base.subs || []).slice() };
        const found = parentStep.subs.find((s) => s.node === node);
        if (found) found.message = message;
        else parentStep.subs.push({ node, message });
        steps[ni >= 0 ? ni : steps.length] = parentStep;
      } else {
        const found = steps.find((s) => s.node === node);
        if (found) found.message = message;
        else steps.push({ node, message });
      }
      copy[idx] = { ...tl, steps, current: sub ? sub[1][0] : node, finished: false };
      return copy;
    });
  }, []);

  const finishTimeline = useCallback(() => {
    setBlocks((prev) =>
      prev.map((b) => (b.type === "timeline" ? { ...b, finished: true } : b))
    );
  }, []);

  /**
   * 文字摘要：要素齐后 CTA 第一阶段点它 → POST /api/summary（真调模型，非流式）。
   * 成功后把摘要作为一条助手消息追加到对话（服务端也存了 role="summary" 的历史消息，
   * 故刷新/重放都不丢），把 CTA 挪到末尾（按钮保持在摘要下方）并切到第二阶段
   * 「开始规划」；失败追加错误卡（含原因）。
   * 定义在 onEvent 之前：state 分支在"用户修正要素"时也要调用它自动重生成摘要。
   */
  const makeSummary = useCallback(async () => {
    const sid = sessionIdRef.current;
    if (!sid || summaryBusyRef.current) return false;
    summaryBusyRef.current = true;
    setSummarizing(true);
    try {
      const res = await requestTextSummary(sid);
      // variant: "summary" → 文字摘要气泡（蓝色明显边框，styles.css .summary-msg），
      // 与普通助手回复区分——摘要是「确认后开工」的依据物（2026-12-25 用户口径）。
      appendBlocks({
        type: "message", role: "assistant",
        text: (res && res.text) || "", variant: "summary",
      });
      // 摘要已出（2026-12-24 用户要求）：「开始规划」按钮必须显示在摘要下方；
      // 同时移除「新的摘要正在生成…」动效块（动效立即消失，沿用"只保留最新一个
      // CTA"的既有口径）。
      setBlocks((prev) => [
        ...prev.filter((b) => b.type !== "cta" && b.type !== "summaryLoading"),
        { type: "cta" },
      ]);
      setSummaryDone(true);
      summaryDoneRef.current = true;
      return true;
    } catch (err) {
      appendBlocks({
        type: "error",
        message: "文字摘要生成失败：" + ((err && err.message) || err),
        usage: null,
      });
      // 自动重生成路径（动效块顶替了按钮）失败：恢复「开始规划」按钮到末尾；
      // 阶段一路径（按钮还在原地显示"文字摘要"）不额外补按钮，避免重复。
      setBlocks((prev) => {
        const rest = prev.filter((b) => b.type !== "summaryLoading");
        if (summaryDoneRef.current && !rest.some((b) => b.type === "cta")) {
          return [...rest, { type: "cta" }];
        }
        return rest;
      });
      return false;
    } finally {
      summaryBusyRef.current = false;
      setSummarizing(false);
    }
  }, [appendBlocks]);

  const onEvent = useCallback(
    (ev, data, kind = "chat") => {
      if (!ev) return;
      if (ev === "message") {
        const role = data && data.role === "user" ? "user" : "assistant";
        appendBlocks({ type: "message", role, text: data ? data.text : "" });
      } else if (ev === "state") {
        if (data && data.session_id) {
          // 会话 id 变化（新会话刚建/换会话）→ 异步拉一次详情刷新顶栏任务名：
          // 此时后端已按「目的地 > 首条消息前16字」生成 title。仅在 id 变化时拉，
          // 同会话的要素更新（state 每轮都发）不重复请求。
          const changed = data.session_id !== sessionIdRef.current;
          sessionIdRef.current = data.session_id;
          setSessionId(data.session_id);
          storeSession(data.session_id);
          if (changed) {
            void fetchSession(data.session_id)
              .then((d) => setSessionTitle((d && d.title) || ""))
              .catch(() => {});
          }
        }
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
          // 已出过摘要 + 模型判定本轮在修改行程内容（is_modification，2026-12-24
          // 用户口径）→ 自动重生成摘要。重生成期间**不显示按钮**：用「新的摘要正在
          // 生成…」动效块占位，新摘要到达时动效块被移除（立即消失）、按钮回摘要下方。
          const regen = summaryDoneRef.current && data.is_modification
                        && !summaryBusyRef.current;
          setBlocks((prev) => {
            // 重生成进行中又收到 state（用户连发修正）：保持动效、不出现按钮
            if (prev.some((b) => b.type === "summaryLoading")) {
              return prev.filter((b) => b.type !== "cta");
            }
            const rest = prev.filter((b) => b.type !== "cta");
            return regen ? [...rest, { type: "summaryLoading" }]
                         : [...rest, { type: "cta" }];
          });
          if (regen) void makeSummary();
        }
      } else if (ev === "candidates") {
        const reply = data && data.reply;
        if (reply) appendBlocks({ type: "message", role: "assistant", text: reply });
        appendBlocks({ type: "candidates", candidates: (data && data.candidates) || [], dropped: (data && data.dropped) || [] });
      } else if (ev === "progress") {
        // 规划已开工 → 移除「开始规划」CTA（不再需要，且避免旧按钮残留）。
        setBlocks((prev) => prev.filter((b) => b.type !== "cta"));
        upsertTimeline(data ? data.node : "", data ? data.message : "");
      } else if (ev === "result") {
        finishTimeline();
        // 深度占位块收尾（深度模式 Task 10）：起流前追加的 live 占位（「深度思考中」）
        // 在产物到达时移除，评审卡/结果卡紧接时间线之后。
        setBlocks((prev) => prev.filter((b) => !(b.type === "planning" && b.live)));
        const detail = data ? data.detail : null;
        const reviewUrl = data ? data.review_url : "";
        // 评审闭环：规划完先在对话里出「评审块」（iframe 嵌评审页 + 三按钮），
        // 不出正式页预览；用户点「最终定版」后由 finalizeReview 把评审块换成
        // 结果卡 + 预览卡（定稿后最终结果也回到对话）。
        if (data && data.review && reviewUrl) {
          const id = "rv" + (++reviewSeqRef.current);
          appendBlocks({
            type: "review",
            id,
            reviewUrl,
            planUrl: data.plan_url || "",
            summary: data ? data.summary : "",
            detail,
          });
        } else {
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
            // detail/summary 随预览块携带（2026-12-25）：预览卡底部复制动作的数据源
            detail,
            summary: data ? data.summary : "",
          }
          );
        }
      } else if (ev === "error") {
        // 会话失效自愈（2026-12-29）：登录切换/存量迁移后，本地缓存的 session_id
        // 已不属于当前身份，chat 404「任务不存在」。清掉失效引用（本地引用 +
        // localStorage + 顶栏标题），本错误卡不展示——send 层检测标记后自动以
        // 全新会话重发同一条消息，用户无感知。
        if (kind === "chat" && data && data.status === 404 && sessionIdRef.current) {
          sessionIdRef.current = null;
          setSessionId(null);
          storeSession(null);
          setSessionTitle("");
          chatStaleRef.current = true;
          return;
        }
        // plan 流 404（2026-12-29）：同样清失效会话。plan 强依赖 session_id 无法
        // 全自动自愈，错误卡文案给出准确引导（先发消息重建会话，再点开始规划）。
        if (kind === "plan" && data && data.status === 404 && sessionIdRef.current) {
          sessionIdRef.current = null;
          setSessionId(null);
          storeSession(null);
          setSessionTitle("");
          data = { ...data, message: "会话已失效，请重新发送消息后再开始规划" };
        }
        // 深度占位块收尾（深度模式 Task 10）：流失败同样移除 live 占位，错误卡不挂在
        // 「深度思考中」下方误导用户。
        setBlocks((prev) => prev.filter((b) => !(b.type === "planning" && b.live)));
        appendBlocks({
          type: "error",
          message: data && data.message ? data.message : "未知错误",
          usage: data && data.usage ? data.usage : null,
        });
        // 规划流失败恢复按钮（2026-12-25 修）：progress 已把 CTA 移除，error 收尾
        // 后若无恢复路径，错误卡「点击开始规划再试一次」的引导就指向不存在的按钮
        // （对照 makeSummary 失败恢复的既有口径）。恢复到末尾=最新内容下方；
        // busy 拒绝路径（无 progress）CTA 仍在，filter+append 只会把它挪到错误卡
        // 下方，仍全程只保留一个。chat 流失败不动 CTA（要素未齐本就无按钮）。
        if (kind === "plan") {
          setBlocks((prev) => [...prev.filter((b) => b.type !== "cta"), { type: "cta" }]);
        }
      }
    },
    [appendBlocks, upsertTimeline, finishTimeline, makeSummary]
  );

  /**
   * 通用流运行器：每路流自带 busyRef/setBusy/setTyping 三件套，状态互不影响。
   * kind（"chat" | "plan"）随事件透传给 onEvent——error 分支据此只对规划流做
   * CTA 恢复（2026-12-25 修）。
   * 首个事件或流结束即关闭该路打字标志（对齐旧页任一事件 removeTyping）。
   */
  const runStream = useCallback(
    async (starter, { busyRef, setBusy, setTyping, kind = "chat" }) => {
      busyRef.current = true;
      setBusy(true);
      setTyping(true);
      let gotEvent = false;
      const handle = (ev, data) => {
        if (!gotEvent) {
          gotEvent = true;
          setTyping(false);
        }
        onEvent(ev, data, kind);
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
    async (text, retry = false) => {
      const msg = (text || "").trim();
      if (!msg || chatBusyRef.current) return;
      if (!retry) appendBlocks({ type: "message", role: "user", text: msg });
      await runStream(
        (ev) => chatStream({ sessionId: sessionIdRef.current, message: msg }, ev),
        { busyRef: chatBusyRef, setBusy: setChatting, setTyping: setChatTyping, kind: "chat" }
      );
      // 404 自愈（2026-12-29 修时序）：标记在流内 error 事件（异步）里置位，旧版
      // 同步检查永远看不到——首试 404 后静默死路，下一条消息还会被误删气泡+重发。
      // 改为 await 首试结束后再查标记：用户气泡保留（重发同文后端历史一致，界面
      // 无闪烁），以全新会话自动续发；retry 标记防循环，重试再失败则正常出错误卡。
      if (chatStaleRef.current && !retry) {
        chatStaleRef.current = false;
        sendRef.current(text, true);
      }
    },
    [appendBlocks, runStream]
  );
  sendRef.current = send;

  /**
   * 起规划：POST /api/plan（choice 非空时回显用户选择并作为 destination_choice）。
   * depth === "deep"（深度模式 Task 10）：请求体带 depth="deep" 触发深度生成，起流前
   * 先追加一张 live 深度占位块（「深度思考中」）——深度规划耗时 2-4 分钟，不等首个
   * progress 就给出即时反馈；result/error 到达时移除。普通路径（候选卡 onPick、CTA
   * 主钮）depth 为 undefined，请求体与行为零变化。
   */
  const startPlan = useCallback(
    (choice, depth, theme) => {
      if (planBusyRef.current) return;
      if (choice) appendBlocks({ type: "message", role: "user", text: "选择目的地：" + choice });
      if (depth === "deep") appendBlocks({ type: "planning", deep: true, live: true });
      runStream(
        (ev) => planStream(
          { sessionId: sessionIdRef.current, destinationChoice: choice, depth, theme }, ev
        ),
        { busyRef: planBusyRef, setBusy: setPlanning, setTyping: setPlanTyping, kind: "plan" }
      );
    },
    [appendBlocks, runStream]
  );

  /**
   * 评审定版回填：把指定评审块替换为「结果卡 + 预览卡」（定稿后最终结果回到对话）。
   * payload: { planUrl, enPlanUrl }（由评审页 iframe postMessage 上报）。
   */
  const finalizeReview = useCallback((id, payload) => {
    setBlocks((prev) => {
      const out = [];
      for (const b of prev) {
        if (b.type === "review" && b.id === id) {
          const planUrl = (payload && payload.planUrl) || b.planUrl;
          const enPlanUrl = (payload && payload.enPlanUrl) || null;
          // 2026-12-26 修：优先用定版响应携带的最新行程数据——修订改过时间/预算后
          // 评审卡上的旧快照不再被复用；响应缺字段时退回评审块旧值兜底
          const detail = payload && payload.detail
            ? { ...payload.detail }
            : { ...(b.detail || {}) };
          if (enPlanUrl) detail.en_plan_url = enPlanUrl;
          out.push({
            type: "result",
            planUrl,
            summary: (payload && payload.summary) || b.summary,
            detail,
          });
          out.push({
            type: "preview",
            planUrl,
            enUrl: enPlanUrl,
            // detail/summary 随预览块携带（2026-12-25）：预览卡底部复制动作的数据源
            detail,
            summary: (payload && payload.summary) || b.summary,
          });
        } else {
          out.push(b);
        }
      }
      return out;
    });
  }, []);

  /**
   * 开新任务：清空当前会话 id 与对话区块（下一次发送会自动让服务端建新会话）。
   * 已有流在跑时不动（避免把进行中的任务半途丢掉）。
   */
  const newSession = useCallback(() => {
    if (planBusyRef.current || chatBusyRef.current) return false;
    sessionIdRef.current = null;
    setSessionId(null);
    storeSession(null);
    setSessionTitle(""); // 新任务：顶栏回落到品牌副标题
    setBlocks([]);
    setSummaryDone(false); // 新任务：CTA 回到第一阶段「文字摘要」
    summaryDoneRef.current = false;
    return true;
  }, []);

  /**
   * 切换到历史任务：拉 /api/sessions/{id}，把对话、要素栏与产物卡重放出来。
   *
   * 「完整重放」的口径（2026-12-20 用户选择，2026-12-24 扩充）：消息全量还原成对话块，
   * 随后还原需求要素块（要素栏 + 要素齐时的「开始规划」按钮，与原实时 SSE 的
   * message → state 顺序一致），末尾按计划目录还原评审卡（未定版）或结果卡 + 预览卡
   * （已定版）。真正没持久化、无法还原的只有 timeline 时间线与候选卡——它们只活在 SSE 里。
   *
   * 要素块的数据来自接口补给的 requirement / missing（2026-12-24 修）：需求状态一直存在
   * requirement_state 表里，但详情接口原先没吐，前端也没重建，导致刷新后要素栏与开工
   * 按钮整块消失（用户实测反馈）。
   *
   * 结果卡六字段与英文入口都靠接口补给的 detail / en_plan_url（2026-12-21 修）：
   * 之前这里把两者写死成 null，导致重放出来的结果卡是空壳、预览卡的 English 永远灰禁
   * ——而英文页在磁盘上其实是存在的。detail.en_plan_url 与预览卡 enUrl 同源，
   * 与实时定版路径（finalizeReview）保持一致的形状。
   */
  const loadSession = useCallback(async (sid) => {
    if (!sid || planBusyRef.current || chatBusyRef.current) return false;
    const data = await fetchSession(sid);
    const next = [];
    for (const m of (data && data.messages) || []) {
      next.push({
        type: "message",
        role: m.role === "user" ? "user" : "assistant",
        text: m.content || "",
        // DB role="summary" 的消息 = 文字摘要 → 蓝色明显边框（与实时路径同视觉）
        ...(m.role === "summary" ? { variant: "summary" } : {}),
      });
    }
    // 需求要素块：值全为空的（0 / "" / null / 空数组）视为未填，避免渲染出一个空壳卡片
    const requirement = (data && data.requirement) || null;
    const missing = (data && data.missing) || [];
    if (requirement) {
      const filled = Object.values(requirement).some((v) =>
        Array.isArray(v) ? v.length > 0 : (typeof v === "number" ? v > 0 : !!v));
      if (filled || missing.length) next.push({ type: "requirement", requirement, missing });
      // 规划进行中（2026-12-25 修"刷新后误显示开始规划按钮"）：后端 planning=true
      //（worker 在跑）→ 占位卡替代开工按钮——原口径要素齐 + 无 plan_dir 就还原 CTA，
      // 点击必然撞 BUSY 锁（实测截图连点 5 次全拒）。轮询详情接口，planning 转 false
      //（worker 收尾放锁、plan_dir 已落库）后整卡重放，产物块自然接上。
      // deep（深度模式 Task 10）：planning_depth === "deep" 时还原「深度思考中」文案，
      // 而非普通占位——刷新后用户仍知道当前跑的是深度规划。
      if (data && data.planning) {
        next.push({ type: "planning", deep: data.planning_depth === "deep" });
      } else if (missing.length === 0) {
        next.push({ type: "cta" });
      }
    }
    const dir = data && data.plan_dir;
    const enUrl = (data && data.en_plan_url) || null;
    if (data && data.finalized && dir) {
      const planUrl = data.plan_url || "/t/" + dir;
      const detail = { ...((data && data.detail) || {}) };
      if (enUrl) detail.en_plan_url = enUrl;
      next.push({ type: "result", planUrl, summary: data.summary || "", detail });
      next.push({
        type: "preview",
        planUrl,
        enUrl,
        // detail/summary 随预览块携带（2026-12-25）：预览卡底部复制动作的数据源
        detail,
        summary: data.summary || "",
      });
    } else if (data && data.review_url) {
      next.push({
        type: "review",
        id: "rv" + (++reviewSeqRef.current),
        reviewUrl: data.review_url,
        planUrl: data.plan_url || "",
        summary: "",
        // 携带后端重建的 detail（2026-12-25 修）：此前写死 null → 重放未定版会话点
        // 「最终定版」时 finalizeReview 展开得空对象，预览卡复制钮复制空文本。
        // 评审中会话的 tripData.json 已在盘上（评审页渲染即产出），后端详情接口能重建。
        detail: (data && data.detail) || null,
      });
    }
    sessionIdRef.current = sid;
    setSessionId(sid);
    storeSession(sid);
    setSessionTitle((data && data.title) || ""); // 顶栏任务名（切换/刷新/重放统一从这里来）
    setBlocks(next);
    // 已出过文字摘要的任务：CTA 直接进第二阶段「开始规划」（摘要本身在 messages 里，
    // 上面已按助手气泡还原）
    setSummaryDone(!!(data && data.text_summary_done));
    summaryDoneRef.current = !!(data && data.text_summary_done);
    // planning 轮询（2026-12-25 修）：worker 在跑期间每 3s 探一次详情接口，转 false
    // 后重放当前会话（loadSessionRef 避免自引用依赖）；期间用户切走（session 变更）
    // 则只停轮询不重放。任务被删/网络断：静默停轮询。
    if (data && data.planning) {
      void (async () => {
        for (;;) {
          await new Promise((r) => setTimeout(r, 3000));
          let d;
          try {
            d = await fetchSession(sid);
          } catch (err) {
            return;
          }
          if (!d || !d.planning) {
            if (sessionIdRef.current === sid && loadSessionRef.current) {
              await loadSessionRef.current(sid);
            }
            return;
          }
        }
      })();
    }
    return true;
  }, []);
  // loadSession 已定义 → 供 planning 轮询回调重放当前会话（避免 useCallback 自引用）
  loadSessionRef.current = loadSession;

  // 首次挂载：localStorage 里有当前任务就自动重放它——「刷新回到同一任务」。
  // 任务已被删/数据坏掉时静默留空（loadSession 内部会抛，这里吞掉不影响首屏）。
  useEffect(() => {
    const stored = readStoredSession();
    if (stored) loadSession(stored).catch(() => {});
    // 只在挂载时跑一次（loadSession 是稳定引用）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return {
    blocks,
    planning,
    chatting,
    typing: planTyping || chatTyping,
    send,
    startPlan,
    makeSummary,
    summarizing,
    summaryDone,
    finalizeReview,
    newSession,
    loadSession,
    sessionId,
    sessionTitle,
    setSessionTitle,
  };
}

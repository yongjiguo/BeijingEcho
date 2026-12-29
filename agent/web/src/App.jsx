import { useCallback, useEffect, useRef, useState } from "react";
import { useChat } from "./hooks/useChat";
import { useIdentity } from "./hooks/useIdentity";
import { renameSession, fetchSessions } from "./api/client";
import AdminDashboard from "./components/AdminDashboard";
import TopBar from "./components/TopBar";
import MessageList from "./components/MessageList";
import TypingIndicator from "./components/TypingIndicator";
import RequirementBar from "./components/RequirementBar";
import CandidateGrid from "./components/CandidateGrid";
import StepTimeline from "./components/StepTimeline";
import ResultCard from "./components/ResultCard";
import PreviewCard from "./components/PreviewCard";
import ReviewCard from "./components/ReviewCard";
import PlanCta from "./components/PlanCta";
import SummaryLoading from "./components/SummaryLoading";
import PlanningBlock from "./components/PlanningBlock";
import ErrorCard from "./components/ErrorCard";
import Composer from "./components/Composer";
import Welcome from "./components/Welcome";
import KbDrawer from "./components/KbDrawer";
import TaskDrawer from "./components/TaskDrawer";

// 区块 → 组件映射（逐项对齐旧页 index.html 的 append-only 渲染流）。消息块复用
// MessageList（单行渲染），与其它卡块按事件顺序交错排列，保持旧页时序。
// ctx 携带预览语言状态（预览卡「中文 / English」页内切换用）。
function renderBlock(b, i, ctx) {
  const { onPick, onStartPlan, previewLang, setPreviewLang,
          onReviewFinalized, onSummary, summarizing, summaryDone, identity } = ctx;
  switch (b.type) {
    case "message":
      return <MessageList key={i} messages={[b]} identity={identity} />;
    case "requirement":
      return <RequirementBar key={i} requirement={b.requirement} missing={b.missing} />;
    case "candidates":
      return <CandidateGrid key={i} candidates={b.candidates} dropped={b.dropped} onPick={onPick} />;
    case "timeline":
      return (
        <StepTimeline key={i} steps={b.steps} current={b.current} finished={b.finished} />
      );
    case "result":
      return (
        <ResultCard
          key={i}
          planUrl={b.planUrl}
          summary={b.summary}
          detail={b.detail}
        />
      );
    case "preview":
      return (
        <PreviewCard
          key={i}
          planUrl={b.planUrl}
          enUrl={b.enUrl}
          lang={previewLang}
          onLangChange={setPreviewLang}
          detail={b.detail}
        />
      );
    case "review":
      return (
        <ReviewCard
          key={i}
          id={b.id}
          reviewUrl={b.reviewUrl}
          onFinalized={onReviewFinalized}
          detail={b.detail}
        />
      );
    case "cta":
      return (
        <PlanCta
            key={i}
            onStart={onStartPlan}
            onSummary={onSummary}
          summarizing={summarizing}
          summaryDone={summaryDone}
          role={ctx.role}
        />
      );
    case "summaryLoading":
      // 自动重生成摘要期间的占位动效（替代按钮），新摘要到达时该块被移除
      return <SummaryLoading key={i} />;
    case "planning":
      // 规划进行中的占位卡：刷新恢复时后端 planning=true 替代开工按钮（轮询结束后重放）；
      // 深度生成起流前的 live 占位（deep=true，result/error 到达时移除）同走本卡。
      return <PlanningBlock key={i} deep={!!b.deep} />;
    case "error":
      return (
        <div key={i}>
          <ErrorCard message={b.message} usage={b.usage} />
          {/* 429 配额引导（用户系统 2026-12-28）：游客附注册转化入口 */}
          {b.status === 429 && (
            <div className="quota-guide">
              今日额度已用完（{b.used}/{b.limit}）。
              <a href="/login">注册/登录</a>解锁深度模式与永久保存。
            </div>
          )}
          {b.status === 401 && (
            <div className="quota-guide">
              需要<a href="/login">登录</a>后才能使用该功能。
            </div>
          )}
        </div>
      );
    default:
      return null;
  }
}

export default function App() {
  const { blocks, planning, chatting, typing, send, startPlan, finalizeReview,
          newSession, loadSession, sessionId, makeSummary, summarizing, summaryDone,
          sessionTitle, setSessionTitle } = useChat();
  const { identity, refresh: refreshIdentity, logout } = useIdentity();
  // 生成结束后拉最新配额（2026-12-29）：确认生成/开始规划都扣数，以 planning
  // true→false 为结束信号（chat 对话不扣数不触发；语音转写靠面板打开时兜底刷新）。
  const prevPlanningRef = useRef(false);
  useEffect(() => {
    if (prevPlanningRef.current && !planning) refreshIdentity();
    prevPlanningRef.current = planning;
  }, [planning, refreshIdentity]);
  const role = (identity && identity.role) || "guest";
  const [adminOpen, setAdminOpen] = useState(false);
  const [kbOpen, setKbOpen] = useState(false);
  const [taskOpen, setTaskOpen] = useState(false);
  // 抽屉顶层大 tab（2026-12-27 B+C 指南嵌入）："kb" | "guide"。受控提升到 App：
  // 齿轮打开默认知识库 tab；欢迎区引导卡经 onOpenGuide 打开抽屉并直达指南 tab。
  const [kbTab, setKbTab] = useState("kb");
  // 预览语言（"zh" | "en"）：控制预览卡 iframe src；结果卡「English Version」与
  // 预览卡「中文 / English」均经此状态页内切换（不再开新标签页）。
  const [previewLang, setPreviewLang] = useState("zh");
  // 空状态示例 chip → 填入输入框（交给 Composer 消费后清空）
  const [prefill, setPrefill] = useState("");
  const mainRef = useRef(null);

  // 追加区块/打字指示器时滚动到底（同旧 scrollBottom）。
  useEffect(() => {
    const el = mainRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [blocks, typing]);

  // 结果卡「English Version」已改为新标签直接打开英文页（2026-12-25 第二轮，
  // ResultCard 内部 <a target=_blank>），不再需要页内切换回调；previewLang 仍由
  // 预览卡自身的「中文 / English」钮消费。

  // 发起新任务（顶栏 + 按钮）：清空当前会话与对话，下一次发送由服务端建新会话。
  // 有流在跑时 useChat.newSession 会拒绝（返回 false），此时不关抽屉、不误清屏。
  const onNewTask = useCallback(() => {
    if (newSession()) setTaskOpen(false);
  }, [newSession]);

  // 顶栏齿轮打开知识库抽屉：每次都回到「知识库」大 tab（2026-12-27 定稿口径）。
  const onOpenKb = useCallback(() => {
    setKbTab("kb");
    setKbOpen(true);
  }, []);

  // 欢迎区「使用指南」引导卡：打开抽屉并直达「使用指南」tab（右滑滑出，不跳新页）。
  const onOpenGuide = useCallback(() => {
    setKbTab("guide");
    setKbOpen(true);
  }, []);

  // 切换到历史任务：拉详情重放对话 + 产物卡，并收起抽屉。
  const onPickTask = useCallback(
    async (sid) => {
      try {
        await loadSession(sid);
        setTaskOpen(false);
      } catch (err) {
        /* 拉取失败时保持抽屉打开，列表自身的错误条会提示 */
      }
    },
    [loadSession]
  );

  // 任务列表每次拉取后同步顶栏任务名（2026-12-26）：重命名当前会话后列表数据里
  // 就是新名字，立即反映到顶栏，不用等刷新/切换。当前会话不在列表（已移除）→ 置空。
  const handleTitles = useCallback(
    (tasks) => {
      if (!sessionId) return;
      const cur = (tasks || []).find((t) => t.session_id === sessionId);
      setSessionTitle(cur ? cur.title : "");
    },
    [sessionId, setSessionTitle]
  );

  // 顶栏对话名点击编辑（2026-12-26 用户需求）：保存调重命名接口后立即重拉列表——
  // 空串=清除自定义名回落 plan: 默认名，本地直接采用接口合成结果，与抽屉重命名口径一致。
  const onRenameTitle = useCallback(
    async (title) => {
      if (!sessionId) return;
      try {
        await renameSession(sessionId, (title || "").trim());
        const list = await fetchSessions();
        handleTitles(list);
      } catch (err) {
        /* 保存失败静默：顶栏保持旧名；抽屉打开时其自身错误条会提示 */
      }
    },
    [sessionId, handleTitles]
  );

  // 终稿定版回调（2026-12-26 用户需求）：评审块换成结果卡+预览卡后，自动滚动到
  // 本次生成的结果卡顶部（「行程规划完成」顶格，用户截图认可的回位点）。定位目标
  // 用 .result-card 而非 .preview-card：结果卡是纯 DOM 渲染即时、高度稳定，且位于
  // 预览卡上方——预览卡 iframe 渐进撑高不会改变其位置，120ms 单次定位即准不漂移
  // （首版定位 preview 卡实测漂移：iframe 骨架→加载完撑高，把视口位置顶走）。
  const onReviewFinalized = useCallback(
    (id, payload) => {
      finalizeReview(id, payload);
      setTimeout(() => {
        const cards = mainRef.current
          ? mainRef.current.querySelectorAll(".result-card")
          : [];
        const el = cards[cards.length - 1];
        if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 120);
    },
    [finalizeReview]
  );

  const ctx = {
    onPick: startPlan,
    // CTA 主钮 onStart() / 深度钮 onStart("deep")：depth 透传给 startPlan（深度模式 Task 10）
    onStartPlan: (depth, theme) => startPlan(null, depth, theme),
    previewLang,
    setPreviewLang,
    // 评审页点「最终定版」→ 把评审块换成结果卡 + 预览卡（定稿后结果回到对话）
    onReviewFinalized,
    // 要素齐后 CTA 第一阶段「文字摘要」→ 生成文字行程方案；出完切第二阶段「开始规划」
    onSummary: makeSummary,
    summarizing,
    summaryDone,
    // 游客深度置灰（用户系统 2026-12-28）
    role,
    // 对话用户头像复用身份圆钮（2026-12-28 用户口径）：identity 透传 MessageList
    identity,
  };

  return (
    <div className="app-shell">
      <TopBar
        busy={planning || chatting}
        sessionTitle={sessionTitle}
        canRename={!!sessionId}
        onRenameTitle={onRenameTitle}
        onOpenKb={role === "admin" ? onOpenKb : undefined}
        onOpenTasks={() => setTaskOpen(true)}
        onNewTask={onNewTask}
        identity={identity}
        onIdentityRefresh={refreshIdentity}
        onLogout={logout}
        onOpenAdmin={() => setAdminOpen(true)}
      />
      <main className="app-main" id="main" ref={mainRef}>
        <div className="shell" id="shell">
          {blocks.length === 0 && !typing && (
            <Welcome onPick={setPrefill} onOpenGuide={onOpenGuide} />
          )}
          {blocks.map((b, i) => renderBlock(b, i, ctx))}
          {typing && <TypingIndicator />}
        </div>
      </main>
      <Composer
        onSend={send}
        busy={chatting}
        planning={planning}
        prefill={prefill}
        onPrefillUsed={() => setPrefill("")}
      />
      <KbDrawer open={kbOpen} tab={kbTab} onTabChange={setKbTab} onClose={() => setKbOpen(false)} />
      <TaskDrawer
        open={taskOpen}
        onClose={() => setTaskOpen(false)}
        currentId={sessionId}
        onPick={onPickTask}
        refreshKey={sessionId}
        onTitlesChanged={handleTitles}
      />
      {/* 管理后台全屏覆盖层（用户系统 2026-12-28 Task 10）：仅 admin 角色可开 */}
      {adminOpen && role === "admin" && (
        <AdminDashboard onClose={() => setAdminOpen(false)} />
      )}
    </div>
  );
}

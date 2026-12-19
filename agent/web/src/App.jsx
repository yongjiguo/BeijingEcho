import { useCallback, useEffect, useRef, useState } from "react";
import { useChat } from "./hooks/useChat";
import TopBar from "./components/TopBar";
import MessageList from "./components/MessageList";
import TypingIndicator from "./components/TypingIndicator";
import RequirementBar from "./components/RequirementBar";
import CandidateGrid from "./components/CandidateGrid";
import StepTimeline from "./components/StepTimeline";
import ResultCard from "./components/ResultCard";
import PreviewCard from "./components/PreviewCard";
import PlanCta from "./components/PlanCta";
import ErrorCard from "./components/ErrorCard";
import Composer from "./components/Composer";
import KbDrawer from "./components/KbDrawer";

// 区块 → 组件映射（逐项对齐旧页 index.html 的 append-only 渲染流）。消息块复用
// MessageList（单行渲染），与其它卡块按事件顺序交错排列，保持旧页时序。
// ctx 携带预览语言状态与页内切换回调（Task 10：English Version 改为页内切换）。
function renderBlock(b, i, ctx) {
  const { onPick, onStartPlan, previewLang, setPreviewLang, onShowEnglish } = ctx;
  switch (b.type) {
    case "message":
      return <MessageList key={i} messages={[b]} />;
    case "requirement":
      return <RequirementBar key={i} requirement={b.requirement} missing={b.missing} />;
    case "candidates":
      return <CandidateGrid key={i} candidates={b.candidates} onPick={onPick} />;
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
          onShowEnglish={onShowEnglish}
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
        />
      );
    case "cta":
      return <PlanCta key={i} onStart={onStartPlan} />;
    case "error":
      return <ErrorCard key={i} message={b.message} usage={b.usage} />;
    default:
      return null;
  }
}

export default function App() {
  const { blocks, planning, chatting, typing, send, startPlan } = useChat();
  const [kbOpen, setKbOpen] = useState(false);
  // 预览语言（"zh" | "en"）：控制预览卡 iframe src；结果卡「English Version」与
  // 预览卡「中文 / English」均经此状态页内切换（不再开新标签页）。
  const [previewLang, setPreviewLang] = useState("zh");
  const mainRef = useRef(null);

  // 追加区块/打字指示器时滚动到底（同旧 scrollBottom）。
  useEffect(() => {
    const el = mainRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [blocks, typing]);

  // 结果卡「English Version」→ 切换预览语言为 en 并滚动到预览卡（页内切换）。
  const onShowEnglish = useCallback(() => {
    setPreviewLang("en");
    requestAnimationFrame(() => {
      const el = document.querySelector(".preview-card");
      if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }, []);

  const ctx = {
    onPick: startPlan,
    onStartPlan: () => startPlan(null),
    previewLang,
    setPreviewLang,
    onShowEnglish,
  };

  return (
    <div className="app-shell">
      <TopBar busy={planning || chatting} onOpenKb={() => setKbOpen(true)} />
      <main className="app-main" id="main" ref={mainRef}>
        <div className="shell" id="shell">
          {blocks.map((b, i) => renderBlock(b, i, ctx))}
          {typing && <TypingIndicator />}
        </div>
      </main>
      <Composer onSend={send} busy={chatting} planning={planning} />
      <KbDrawer open={kbOpen} onClose={() => setKbOpen(false)} />
    </div>
  );
}

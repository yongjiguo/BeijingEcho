import { useEffect, useRef, useState } from "react";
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
function renderBlock(b, i, onPick, onStartPlan) {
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
      return <ResultCard key={i} planUrl={b.planUrl} summary={b.summary} detail={b.detail} />;
    case "preview":
      return <PreviewCard key={i} planUrl={b.planUrl} />;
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
  const mainRef = useRef(null);

  // 追加区块/打字指示器时滚动到底（同旧 scrollBottom）。
  useEffect(() => {
    const el = mainRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [blocks, typing]);

  return (
    <div className="app-shell">
      <TopBar busy={planning || chatting} onOpenKb={() => setKbOpen(true)} />
      <main className="app-main" id="main" ref={mainRef}>
        <div className="shell" id="shell">
          {blocks.map((b, i) => renderBlock(b, i, startPlan, () => startPlan(null)))}
          {typing && <TypingIndicator />}
        </div>
      </main>
      <Composer onSend={send} busy={chatting} planning={planning} />
      <KbDrawer open={kbOpen} onClose={() => setKbOpen(false)} />
    </div>
  );
}

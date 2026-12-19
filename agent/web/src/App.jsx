import { useChat } from "./hooks/useChat";
import MessageList from "./components/MessageList";
import Composer from "./components/Composer";
import RequirementBar from "./components/RequirementBar";

export default function App() {
  const { messages, requirement, missing, error, busy, send } = useChat();

  return (
    <div className="flex h-full flex-col bg-slate-50 text-slate-800">
      <header className="sticky top-0 z-10 flex-shrink-0 border-b border-slate-200 bg-white shadow-sm">
        <div className="mx-auto flex w-full max-w-3xl items-center justify-between gap-3 px-4 py-3">
          <div className="flex items-baseline gap-2">
            <span className="text-base font-bold">🧭 行程管家</span>
            <span className="text-xs text-slate-500">AI 旅行规划</span>
          </div>
          <div className="flex items-center gap-1.5 text-xs text-slate-500">
            <span
              className={
                "h-2 w-2 rounded-full " +
                (busy ? "animate-pulse bg-amber-500" : "bg-emerald-500")
              }
            />
            {busy ? "生成中…" : "在线"}
          </div>
        </div>
      </header>

      <main className="flex-1 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-3 px-4 py-5">
          {messages.length === 0 && (
            <div className="rounded-xl border border-dashed border-slate-200 bg-white px-4 py-6 text-center text-sm text-slate-500">
              你好，我是你的行程管家。告诉我出发地、目的地、日期和人数，我来帮你规划～
            </div>
          )}
          <MessageList messages={messages} />
          {error && (
            <div className="rounded-xl bg-red-50 px-3.5 py-2.5 text-sm text-red-700">
              出了点问题：{error}
            </div>
          )}
        </div>
      </main>

      <footer className="flex-shrink-0 border-t border-slate-200 bg-white">
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-2.5 px-4 py-3">
          <RequirementBar requirement={requirement} missing={missing} />
          <Composer onSend={send} busy={busy} />
        </div>
      </footer>
    </div>
  );
}

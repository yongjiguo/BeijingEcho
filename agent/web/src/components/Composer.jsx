import { useState } from "react";

// 输入栏：多行输入 + 发送按钮（Enter 发送，Shift+Enter 换行）。
export default function Composer({ onSend, busy }) {
  const [text, setText] = useState("");

  const submit = () => {
    const value = text.trim();
    if (!value || busy) return;
    onSend(value);
    setText("");
  };

  const onKeyDown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submit();
    }
  };

  return (
    <div className="flex items-end gap-2">
      <textarea
        rows={1}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={onKeyDown}
        placeholder="说说你的旅行计划，比如「12月26号从成都去北京玩两天，两个人」"
        className="max-h-32 flex-1 resize-none rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-sm text-slate-800 outline-none focus:border-brand focus:bg-white"
      />
      <button
        type="button"
        onClick={submit}
        disabled={busy || !text.trim()}
        className="h-10 flex-shrink-0 rounded-xl bg-brand px-5 text-sm font-medium text-white transition-colors hover:bg-brand-dark disabled:cursor-not-allowed disabled:opacity-50"
      >
        发送
      </button>
    </div>
  );
}

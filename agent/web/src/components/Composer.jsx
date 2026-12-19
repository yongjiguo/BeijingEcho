// 输入栏：单行输入 + 发送按钮。锚定旧页 index.html 458-465 / #chat-input / #send-btn
// 与 sendChat（997-1003）：Enter 发送。
// Step 3：规划进行中（planning）输入框与发送按钮保持可用（走 /api/chat，不打断规划），
// 仅 chat 流自身进行中（busy）时才禁用；planning 时在输入区上方给出明确提示。
import { useState } from "react";

export default function Composer({ onSend, busy, planning }) {
  const [text, setText] = useState("");

  const submit = () => {
    const value = text.trim();
    if (!value || busy) return;
    setText("");
    onSend(value);
  };

  return (
    <footer className="inputbar">
      {planning && <div className="plan-hint">⏳ 正在生成行程，你可以继续补充需求</div>}
      <div className="inputbar-inner">
        <input
          id="chat-input"
          type="text"
          autoComplete="off"
          autoFocus
          placeholder="例如：12月26号从成都去北京玩两天，两个人"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") submit();
          }}
        />
        <button id="send-btn" disabled={busy} onClick={submit}>
          {busy ? "发送中…" : "✈ 发送"}
        </button>
      </div>
    </footer>
  );
}

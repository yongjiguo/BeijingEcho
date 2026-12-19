// 输入栏：单行输入 + 发送按钮。锚定旧页 index.html 458-465 / #chat-input / #send-btn
// 与 sendChat（997-1003）：Enter 发送；busy 期间禁用发送（Step 2 保持与旧页一致）。
import { useState } from "react";

export default function Composer({ onSend, busy }) {
  const [text, setText] = useState("");

  const submit = () => {
    const value = text.trim();
    if (!value || busy) return;
    setText("");
    onSend(value);
  };

  return (
    <footer className="inputbar">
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
          {busy ? "规划中…" : "✈ 发送"}
        </button>
      </div>
    </footer>
  );
}

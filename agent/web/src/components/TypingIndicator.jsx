// 打字指示器：三点动画 + "思考中…"。锚定旧页 index.html showTyping（583-603）。
import AgentAvatar from "./AgentAvatar";

export default function TypingIndicator() {
  return (
    <div className="row">
      <div className="avatar"><AgentAvatar size={30} /></div>
      <div className="bubble assistant">
        <span className="typing-dots">
          <span />
          <span />
          <span />
        </span>
        <span className="typing-text">思考中…</span>
      </div>
    </div>
  );
}

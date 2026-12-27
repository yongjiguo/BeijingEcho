// 消息气泡列表：user 靠右（蓝底白字 + 使用者头像）/ assistant 靠左（白卡 + 智能体头像）。
// 锚定旧页 index.html addUserMsg/addAssistantMsg（609-631）与 .row/.bubble 样式。
import AgentAvatar from "./AgentAvatar";
import UserAvatar from "./UserAvatar";

export default function MessageList({ messages }) {
  return (
    <>
      {messages.map((m, i) => {
        const isUser = m.role === "user";
        // variant: "summary" → 文字摘要气泡（蓝色明显边框，styles.css .summary-msg）
        const bubbleCls = isUser ? "user"
          : (m.variant === "summary" ? "assistant summary-msg" : "assistant");
        return (
          <div key={i} className={"row" + (isUser ? " user" : "")}>
            {!isUser && <div className="avatar"><AgentAvatar size={30} /></div>}
            <div className={"bubble " + bubbleCls}>{m.text}</div>
            {isUser && <div className="avatar"><UserAvatar size={30} /></div>}
          </div>
        );
      })}
    </>
  );
}

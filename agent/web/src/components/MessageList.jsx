// 消息气泡列表：user 靠右（身份圆钮头像）/ assistant 靠左（白卡 + 智能体头像）。
// 锚定旧页 index.html addUserMsg/addAssistantMsg（609-631）与 .row/.bubble 样式。
// 用户头像（2026-12-28 用户口径）：弃用导游插画，复用顶栏身份圆钮同款
// （orb-* 配色 + orbCharOf 字符，useIdentity 同源导出），30px 与助手头像同尺寸。
import AgentAvatar from "./AgentAvatar";
import { orbCharOf } from "../hooks/useIdentity";

export default function MessageList({ messages, identity }) {
  const role = (identity && identity.role) || "guest";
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
            {isUser && (
              <div className={"avatar orb-" + role} title={identity && identity.username}>
                {orbCharOf(identity)}
              </div>
            )}
          </div>
        );
      })}
    </>
  );
}

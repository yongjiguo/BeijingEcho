// 消息气泡列表：user 靠右（青绿）/ assistant 靠左（白卡 + 头像）。
// 锚定旧页 index.html addUserMsg/addAssistantMsg（609-631）与 .row/.bubble 样式。
export default function MessageList({ messages }) {
  return (
    <>
      {messages.map((m, i) => {
        const isUser = m.role === "user";
        return (
          <div key={i} className={"row" + (isUser ? " user" : "")}>
            {!isUser && <div className="avatar">🧭</div>}
            <div className={"bubble " + (isUser ? "user" : "assistant")}>{m.text}</div>
          </div>
        );
      })}
    </>
  );
}

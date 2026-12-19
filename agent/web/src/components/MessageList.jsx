// 消息气泡列表：用户消息靠右（青绿），助手消息靠左（白卡 + 头像）。
export default function MessageList({ messages }) {
  return (
    <div className="flex flex-col gap-3">
      {messages.map((m, i) => {
        const isUser = m.role === "user";
        return (
          <div
            key={i}
            className={
              "chat-row flex items-end gap-2 " + (isUser ? "justify-end" : "justify-start")
            }
          >
            {!isUser && (
              <div className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-full bg-teal-100 text-base shadow-sm">
                🧭
              </div>
            )}
            <div
              className={
                "max-w-[76%] whitespace-pre-wrap break-words rounded-2xl px-3.5 py-2.5 text-sm shadow-sm " +
                (isUser
                  ? "rounded-br-md bg-brand text-white"
                  : "rounded-bl-md bg-white text-slate-800")
              }
            >
              {m.text}
            </div>
          </div>
        );
      })}
    </div>
  );
}

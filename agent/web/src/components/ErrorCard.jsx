// 错误卡：红底提示 + 重试提示。锚定旧页 index.html renderError（633-644）。
export default function ErrorCard({ message }) {
  return (
    <div className="error-card">
      {"出了点问题：" + (message || "未知错误")}
      <span className="retry-hint">请重试：重新发送消息，或点击「🚀 开始规划」再试一次</span>
    </div>
  );
}

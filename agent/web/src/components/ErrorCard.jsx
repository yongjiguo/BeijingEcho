// 错误卡：红底提示 + 重试提示（+ 可选 usage）。锚定旧页 index.html renderError（633-644）。
// Step 3：error 事件若带 usage（失败也透出已烧 token 量）一并低调展示。
function fmtUsage(u) {
  if (!u || u.total_tokens == null) return "";
  const n = (v) => (typeof v === "number" ? v.toLocaleString("zh-CN") : v);
  return `本次消耗 token：${n(u.total_tokens)}（输入 ${n(u.prompt_tokens)} / 输出 ${n(u.completion_tokens)}）`;
}

export default function ErrorCard({ message, usage }) {
  const usageText = fmtUsage(usage);
  return (
    <div className="error-card">
      {"出了点问题：" + (message || "未知错误")}
      <span className="retry-hint">请重试：重新发送消息，或点击「生成行程页面初稿」再试一次</span>
      {usageText && <span className="usage-note">{usageText}</span>}
    </div>
  );
}

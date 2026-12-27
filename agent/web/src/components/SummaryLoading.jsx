// 「新的摘要正在生成…」动效块（2026-12-24 用户口径）：
// 已出过摘要后用户修正行程 → 自动重生成期间**不显示任何按钮**，用本动效占位；
// 新摘要追加进对话时此块被移除（动效立即消失），「开始规划」按钮回到摘要下方。
// 三点波浪动画由 .summary-loading .dots 样式驱动（styles.css）。
import AgentAvatar from "./AgentAvatar";

export default function SummaryLoading() {
  return (
    <div className="row">
      <div className="avatar"><AgentAvatar size={30} /></div>
      <div className="bubble assistant summary-loading">
        新的摘要正在生成
        <span className="dots" aria-hidden="true"><i /><i /><i /></span>
      </div>
    </div>
  );
}

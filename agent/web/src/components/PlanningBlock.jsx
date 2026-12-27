// 「行程规划进行中」占位卡（2026-12-25 修"刷新后误显示开始规划按钮"）：
// 刷新恢复会话时若后端 planning=true（worker 在跑），要素块下方以本占位卡替代
// 开工按钮——原口径还原出的按钮点击必然撞 BUSY 锁。前端每 3s 轮询详情接口，
// planning 转 false（worker 收尾放锁、plan_dir 已落库）后整卡重放，产物自然接上。
// 动效复用 .summary-loading .dots 三点波浪样式（styles.css）。
import AgentAvatar from "./AgentAvatar";

export default function PlanningBlock() {
  return (
    <div className="row">
      <div className="avatar"><AgentAvatar size={30} /></div>
      <div className="bubble assistant summary-loading">
        行程规划进行中，完成后自动刷新
        <span className="dots" aria-hidden="true"><i /><i /><i /></span>
      </div>
    </div>
  );
}

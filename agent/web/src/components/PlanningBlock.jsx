// 「行程规划进行中」占位卡（2026-12-25 修"刷新后误显示开始规划按钮"）：
// 刷新恢复会话时若后端 planning=true（worker 在跑），要素块下方以本占位卡替代
// 开工按钮——原口径还原出的按钮点击必然撞 BUSY 锁。前端每 3s 轮询详情接口，
// planning 转 false（worker 收尾放锁、plan_dir 已落库）后整卡重放，产物自然接上。
// 动效复用 .summary-loading .dots 三点波浪样式（styles.css）。
//
// deep（深度模式 Task 10）：深度生成时文案切为「深度思考中…」并加 planning-deep 类
// （气泡前缀脑 emoji）——两条路径都带 deep：实时点「深度生成初稿」起流前的 live 占位
// （result/error 移除），以及刷新恢复时 planning_depth === "deep" 的重放占位。
import AgentAvatar from "./AgentAvatar";

export default function PlanningBlock({ deep }) {
  return (
    <div className="row">
      <div className="avatar"><AgentAvatar size={30} /></div>
      <div className={"bubble assistant summary-loading" + (deep ? " planning-deep" : "")}>
        {deep
          ? "深度思考中，更全面的行程约 2-4 分钟，完成后自动刷新"
          : "行程规划进行中，完成后自动刷新"}
        <span className="dots" aria-hidden="true"><i /><i /><i /></span>
      </div>
    </div>
  );
}

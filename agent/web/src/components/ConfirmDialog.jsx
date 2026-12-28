// 应用内确认弹层（通用组件，2026-12-28 用户口径）：登出/解绑邮箱/封禁用户/
// 删偏好规则/删事实统一走本弹层——项目规范不用浏览器原生 window.confirm
// （成因见 TaskDrawer.jsx 顶部注释：原生框会被连击/回车误应答，且样式不可控）。
// 样式复用 .confirm-mask 系（styles.css，z-index 220：盖身份面板 210/管理后台
// 150/抽屉 100）；点遮罩或「取消」关闭，「确定」按钮文案按操作定制。
export default function ConfirmDialog({ title, note, okText = "确定", onOk, onCancel }) {
  return (
    <div className="confirm-mask" onClick={onCancel}>
      <div className="confirm-box" onClick={(e) => e.stopPropagation()}>
        <div className="confirm-title">{title}</div>
        {note && <div className="confirm-note">{note}</div>}
        <div className="confirm-acts">
          <button type="button" className="confirm-cancel" onClick={onCancel}>取消</button>
          <button type="button" className="confirm-ok" onClick={onOk}>{okText}</button>
        </div>
      </div>
    </div>
  );
}

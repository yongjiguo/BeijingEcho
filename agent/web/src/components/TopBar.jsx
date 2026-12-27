// 顶栏：返回主页 + 品牌 + 连接状态（就绪/规划中）+ 任务入口/新建任务 + 知识库入口。
// 锚定旧页 index.html 443-454（.topbar/.brand/.conn/.kb-gear）。
// 品牌图标（2026-12-26）：罗盘 Icon → 智能体头像 travel_agent_avatar.svg。
// 对话名点击编辑（2026-12-26 用户需求）：点顶栏胶囊徽章原位变输入框——Enter/失焦
// 保存（空串=清除自定义名回落 plan: 默认名）、Esc 取消；无会话（「AI 旅行规划」
// 纯文字态）不可编辑。保存走 App.onRenameTitle（与任务抽屉重命名同接口同口径）。
import { useRef, useState } from "react";
import Icon from "./Icon";
import AgentAvatar from "./AgentAvatar";

export default function TopBar({ busy, sessionTitle, canRename, onRenameTitle, onOpenKb, onOpenTasks, onNewTask }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const editingRef = useRef(false);

  const startEdit = () => {
    if (!canRename) return;
    setDraft(sessionTitle || "");
    editingRef.current = true;
    setEditing(true);
  };
  // 提交（Enter / 失焦共用）：editingRef 防卸载竞态——Enter 提交后 input 卸载触发
  // 的 blur 不再二次提交。
  const commit = () => {
    if (!editingRef.current) return;
    editingRef.current = false;
    setEditing(false);
    const t = draft.trim();
    if (onRenameTitle && t !== (sessionTitle || "")) onRenameTitle(t);
  };
  const cancel = () => {
    editingRef.current = false;
    setEditing(false);
  };

  return (
    <header className="topbar">
      <div className="topbar-inner">
        <div className="topbar-left">
          <a
            className="back-home"
            href="https://echo.joeytech.fun"
            title="返回主页"
            aria-label="返回主页"
          >
            <Icon name="arrowLeft" size={17} />
          </a>
          <div className={"brand" + (sessionTitle ? " has-task" : "")}>
          <span className="brand-title">
            <AgentAvatar size={23} />
            行程管家
          </span>
        </div>
        </div>
        {/* 对话名中间区（2026-12-26 用户需求）：对话名从 .brand 拆出独立成区——
            在「行程管家」与右侧按钮组之间水平居中，左右 padding 与两方留距不紧贴，
            超长对话名在中间区内 ellipsis（topbar-center flex:1+min-width:0）。 */}
        <div className="topbar-center">
          {editing ? (
            <input
              className="brand-sub has-session brand-sub-editing"
              value={draft}
              maxLength={60}
              aria-label="重命名对话"
              autoFocus
              onFocus={(e) => e.target.select()}
              onChange={(e) => setDraft(e.target.value)}
              onBlur={commit}
              onKeyDown={(e) => {
                if (e.key === "Enter") commit();
                if (e.key === "Escape") cancel();
              }}
            />
          ) : (
            <span
              className={"brand-sub" + (sessionTitle ? " has-session brand-sub-editable" : "")}
              title={sessionTitle
                ? `${sessionTitle}${canRename ? "（点击可重命名）" : ""}`
                : "AI 旅行规划"}
              onClick={startEdit}
            >
              {sessionTitle || "AI 旅行规划"}
            </span>
          )}
        </div>
        <div className="topbar-right">
          <button
            type="button"
            className="kb-gear"
            id="task-btn"
            onClick={onOpenTasks}
            title="任务列表"
            aria-label="任务列表"
          >
            <Icon name="list" size={18} />
          </button>
          <button
            type="button"
            className="new-task"
            id="new-task-btn"
            onClick={onNewTask}
            title="发起新任务"
            aria-label="发起新任务"
          >
            <Icon name="plus" size={16} />
            <span>新任务</span>
          </button>
          <div className={"conn" + (busy ? " busy" : "") + (sessionTitle ? " conn-tight" : "")} id="conn" role="status" aria-live="polite">
            <span className="dot" aria-hidden="true" />
            <span id="conn-text">{busy ? "规划中" : "就绪"}</span>
          </div>
          <button
            type="button"
            className="kb-gear"
            id="kb-btn"
            onClick={onOpenKb}
            title="设置与指南"
            aria-label="设置与指南"
          >
            <Icon name="settings" size={18} />
          </button>
        </div>
      </div>
    </header>
  );
}

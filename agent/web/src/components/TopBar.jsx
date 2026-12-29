// 顶栏：返回主页 + 品牌 + 连接状态（就绪/规划中）+ 任务入口/新建任务 + 知识库入口。
// 锚定旧页 index.html 443-454（.topbar/.brand/.conn/.kb-gear）。
// 品牌图标（2026-12-26）：罗盘 Icon → 智能体头像 travel_agent_avatar.svg。
// 对话名点击编辑（2026-12-26 用户需求）：点顶栏胶囊徽章原位变输入框——Enter/失焦
// 保存（空串=清除自定义名回落 plan: 默认名）、Esc 取消；无会话（「AI 旅行规划」
// 纯文字态）不可编辑。保存走 App.onRenameTitle（与任务抽屉重命名同接口同口径）。
//
// 身份栏（用户系统 2026-12-28）：桌面（≥768px）横排全量（.id-bar-full）；移动端
// 收纳为单个圆形身份钮（.id-orb：游客灰「游」/ 用户蓝首字 / 管理员金「A」），点开
// 底部滑出面板（.id-sheet）按角色显示额度明细与全部操作——2026-12-28 用户实测
// 反馈手机端横排放不下，重设计定稿方案 A。移动端同时隐藏返回主页钮与就绪状态
// （对话区时间线已承载规划反馈）。
import { useEffect, useRef, useState } from "react";
import Icon from "./Icon";
import AgentAvatar from "./AgentAvatar";
import ConfirmDialog from "./ConfirmDialog";
import { bindEmail, unbindEmail } from "../api/client";

export default function TopBar({ busy, sessionTitle, canRename, onRenameTitle, onOpenKb, onOpenTasks, onNewTask, identity, onIdentityRefresh, onOpenAdmin, onLogout }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const editingRef = useRef(false);
  const [sheetOpen, setSheetOpen] = useState(false); // 移动端身份面板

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

  // 邮箱绑定/解绑（注册用户）：绑定成功提示查收邮件并刷新身份（深度额度即时 +1）。
  // 解绑走应用内确认弹层（2026-12-28 用户口径：弃原生 window.confirm）。
  const [idMsg, setIdMsg] = useState("");
  // 确认弹层（2026-12-28 用户口径）：null | "logout"（登出）| "unbind"（解绑邮箱）。
  // 登出为新增二次确认——两处入口（桌面文字栏 / 身份面板）统一先弹层再执行。
  const [pendingConfirm, setPendingConfirm] = useState(null);
  const doBind = async () => {
    const email = window.prompt("输入要绑定的邮箱，验证后深度模式每日额度 +1：");
    if (!email) return;
    try {
      await bindEmail(email);
      setIdMsg("验证邮件已发送，请查收并点击链接");
      if (onIdentityRefresh) onIdentityRefresh();
    } catch (err) {
      setIdMsg(err.message);
    }
  };
  const askUnbind = () => setPendingConfirm("unbind");
  const doUnbind = async () => {
    setPendingConfirm(null);
    try {
      await unbindEmail();
      setIdMsg("已解绑，深度额度回落为基础值");
      if (onIdentityRefresh) onIdentityRefresh();
    } catch (err) {
      setIdMsg(err.message);
    }
  };
  const askLogout = () => setPendingConfirm("logout");
  const doLogout = async () => {
    setPendingConfirm(null);
    if (onLogout) await onLogout();
    setSheetOpen(false); // 登出后收回面板，顶栏身份钮即时变回「游」
  };

  // 面板打开时 Esc 关闭（与抽屉交互一致）
  useEffect(() => {
    if (!sheetOpen) return;
    const onKey = (e) => {
      if (e.key === "Escape") setSheetOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [sheetOpen]);

  const q = (identity && identity.quota) || {};
  const role = identity && identity.role;
  // 身份钮/面板头像字：游客「游」、管理员「A」、注册用户取用户名首字
  const orbChar = role === "guest" ? "游" : role === "admin" ? "A" : ((identity && identity.username) || "用")[0];

  // 身份面板内的操作统一先收面板再触发（管理后台是全屏覆盖层，不收会叠在被面板上）
  const closeSheet = () => setSheetOpen(false);

  return (
    <>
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
          {/* 桌面横排身份栏（≥768px 全量展示；与身份钮并存，2026-12-28 用户口径） */}
          {identity && (
            <div className="identity-bar id-bar-full" role="status">
              {role === "guest" && (
                <>
                  <span className="id-quota" title="游客每日标准生成额度">
                    游客 · 标准 {q.std_used || 0}/{q.std_limit ?? 3}
                  </span>
                  <a className="id-link" href="/login">注册/登录</a>
                </>
              )}
              {(role === "user" || role === "admin") && (
                <>
                  {/* admin 限额为 null（后端 /api/auth/me）→ 显示「不限」而非 0/3
                      （admin 永不计数，0/3 曾被误读为计数器坏了，2026-12-29） */}
                  <span className="id-quota" title={role === "admin"
                    ? "管理员不受生成额度限制"
                    : `标准 ${q.std_limit} 次/天；深度 ${q.deep_limit ?? 3} 次/天`}>
                    {identity.username} · {role === "admin"
                      ? "生成不限次"
                      : `标 ${q.std_used || 0}/${q.std_limit ?? 3} · 深 ${q.deep_used || 0}/${q.deep_limit ?? 3}`}
                  </span>
                  {role === "user" && !identity.email_verified && (
                    <button type="button" className="id-link" onClick={doBind}
                            title="验证邮箱后深度模式每日额度 +1">
                      绑定邮箱深度+1
                    </button>
                  )}
                  {role === "user" && identity.email_verified && (
                    <>
                      <span className="id-badge" title="已验证绑定邮箱，深度额度含 +1 加成">
                        已验证邮箱 +1
                      </span>
                      <button type="button" className="id-link" onClick={askUnbind}>解绑</button>
                    </>
                  )}
                  {role === "admin" && onOpenAdmin && (
                    <button type="button" className="id-link" onClick={onOpenAdmin}>
                      管理后台
                    </button>
                  )}
                  <button type="button" className="id-link" onClick={askLogout}>登出</button>
                </>
              )}
              {idMsg && <span className="id-msg">{idMsg}</span>}
            </div>
          )}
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
          {/* 身份圆钮（2026-12-28 用户口径）：横幅最右端，28px 视觉等效行程管家
              品牌图标（满幅插画视觉重量大，字符圆钮放大补偿，见 styles.css）；
              全端显示，点击弹出身份面板（额度明细/绑定邮箱/登出）；对话中用户
              消息头像复用同款样式（MessageList orb-* 同源）。 */}
          {identity && (
            <button
              type="button"
              className={"id-orb orb-" + role}
              aria-label="账户"
              title="账户"
              onClick={() => {
                setSheetOpen(true);
                // 打开面板即拉最新配额（2026-12-29）：identity 只在页面加载时拉过
                // 一次，生成行程后数字不变曾让用户误读「没计数」——打开即刷新
                if (onIdentityRefresh) onIdentityRefresh();
              }}
            >
              {orbChar}
            </button>
          )}
        </div>
      </div>
    </header>

      {/* 移动端底部身份面板（方案 A 定稿 2026-12-28）：点遮罩/Esc 关闭。
          必须渲染在 <header> 之外——.topbar 带 backdrop-filter，会成为后代
          fixed 元素的包含块（CSS 规范），面板若在其内则"全屏遮罩"被裁成 54px
          顶栏高度（本机实测踩中）。Fragment 包裹使面板挂在顶层。 */}
      {sheetOpen && identity && (
        <div className="id-sheet-mask" onClick={closeSheet}>
          <div className="id-sheet" onClick={(e) => e.stopPropagation()}>
            <div className="id-sheet-head">
              <span className={"id-orb-lg orb-" + role}>{orbChar}</span>
              <div className="id-sheet-who">
                <div className="id-sheet-name">
                  {role === "guest" ? "游客身份" : (identity.username || "用户")}
                  {role === "admin" && <span className="id-sheet-badge">管理员</span>}
                </div>
                <div className="id-sheet-role">
                  {role === "guest" ? "未注册 · 数据仅保存在本浏览器" : "已登录"}
                </div>
              </div>
            </div>
            <div className="id-sheet-quota">
              <div className="idq-row">
                <span>标准生成</span>
                <b>{role === "admin" ? "不限" : `${q.std_used || 0} / ${q.std_limit ?? 3}`}</b>
              </div>
              {(role === "user" || role === "admin") && (
                <div className="idq-row">
                  <span>深度生成</span>
                  <b>{role === "admin" ? "不限" : `${q.deep_used || 0} / ${q.deep_limit ?? 3}`}</b>
                </div>
              )}
              {role === "guest" && (
                <div className="idq-note">注册解锁深度模式，行程不再随浏览器丢失</div>
              )}
              {role === "user" && identity.email_verified && (
                <div className="idq-note">已验证绑定邮箱 · 深度额度含 +1 加成</div>
              )}
              {role === "admin" && (
                <div className="idq-note">管理员不受生成额度限制</div>
              )}
              {idMsg && <div className="idq-note idq-msg">{idMsg}</div>}
            </div>
            <div className="id-sheet-acts">
              {role === "guest" && (
                <a className="id-sheet-btn primary" href="/login" onClick={closeSheet}>
                  注册 / 登录
                </a>
              )}
              {role === "user" && !identity.email_verified && (
                <button type="button" className="id-sheet-btn primary" onClick={doBind}>
                  绑定邮箱 · 深度 +1
                </button>
              )}
              {role === "user" && identity.email_verified && (
                <button type="button" className="id-sheet-btn" onClick={askUnbind}>
                  解绑邮箱
                </button>
              )}
              {role === "admin" && onOpenAdmin && (
                <button type="button" className="id-sheet-btn" onClick={() => { closeSheet(); onOpenAdmin(); }}>
                  管理后台
                </button>
              )}
              {(role === "user" || role === "admin") && (
                <button type="button" className="id-sheet-btn danger" onClick={askLogout}>
                  登出
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* 登出 / 解绑邮箱二次确认（2026-12-28 用户口径）：应用内弹层（ConfirmDialog
          通用组件），z-index 220 盖过身份面板（210）——面板内发起时弹层在最上层；
          同样渲染在 <header> 之外（backdrop-filter 包含块问题，见上）。 */}
      {pendingConfirm && (
        <ConfirmDialog
          title={pendingConfirm === "logout" ? "确定退出登录吗？" : "确定解绑邮箱吗？"}
          note={pendingConfirm === "logout"
            ? "退出后回到游客身份，需重新登录才能继续使用深度额度与云端行程。"
            : "解绑后深度模式每日额度将回落（-1），确定解绑？"}
          okText={pendingConfirm === "logout" ? "退出登录" : "解绑"}
          onOk={pendingConfirm === "logout" ? doLogout : doUnbind}
          onCancel={() => setPendingConfirm(null)}
        />
      )}
    </>
  );
}

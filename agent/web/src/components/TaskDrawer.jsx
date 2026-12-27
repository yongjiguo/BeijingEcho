// 任务列表抽屉（顶栏「任务」→ 从左侧滑出）：会话 = 一个任务（2026-12-20 口径）。
//
// 每条显示四项基础信息（标题 / 状态徽章 / 最后活动时间 / 最后一条消息摘要），并提供
// 两个管理动作：重命名、从列表移除。「移除」调 DELETE /api/sessions/{id}，是非破坏性
// 软删除——只从列表消失，磁盘上的行程产物与行程页面保留，故二次确认文案要讲清这点。
//
// 移除确认用**应用内弹层**，不用 window.confirm（2026-12-22 改）：原生确认框在部分宿主
// 环境里会被自动以「确认」应答，也会被双击的第二下/回车打到它的默认按钮上，用户会看到
// 「框刚出现，任务就已经被删了」。页内弹层不依赖浏览器对话框行为，且弹层里只有「取消 /
// 确认移除」两个显式按钮——触发弹层的那一下点击（含 300ms 内的连击）一律不计为确认。
import { useCallback, useEffect, useRef, useState } from "react";
import Icon from "./Icon";
import { deleteSession, fetchSessions, renameSession } from "../api/client";

// 弹层「武装」窗口：打开后这段时间内的确认点击一律忽略——专防触发它的那一下（双击第二下
// 或回车）落到确认按钮上。300ms 远短于人的有效二次点击间隔。
const CONFIRM_ARM_MS = 300;

// 后端 updated_at 形如 "2026-12-20T12:38:04"（datetime.isoformat）→ 两行 "12-20" / "12:38"
// （2026-12-22 改：原来是一行 "12-20 12:38"，改用 \n 分隔，配合 .task-time 的
//  white-space: pre-line 渲染成两行，与右侧两行摘要的高度对齐，也更省横向空间。）
function fmtTime(s) {
  if (!s) return "";
  const d = new Date(String(s).replace(" ", "T"));
  if (Number.isNaN(d.getTime())) return String(s).slice(0, 16).replace("T", "\n");
  const p = (n) => (n < 10 ? "0" + n : "" + n);
  return `${p(d.getMonth() + 1)}-${p(d.getDate())}\n${p(d.getHours())}:${p(d.getMinutes())}`;
}

const STATUS_CLASS = {
  chatting: "s-chat",
  planning: "s-plan",
  review: "s-review",
  finalized: "s-done",
};

export default function TaskDrawer({ open, onClose, currentId, onPick, refreshKey, onTitlesChanged }) {
  const [tasks, setTasks] = useState([]);
  const [error, setError] = useState("");
  const [renameId, setRenameId] = useState(null);
  const [draft, setDraft] = useState("");
  const [pendingDelete, setPendingDelete] = useState(null); // 待确认移除的任务
  const armedAtRef = useRef(0); // 弹层「武装」时刻（见 CONFIRM_ARM_MS）

  const load = useCallback(async () => {
    try {
      const list = await fetchSessions();
      setTasks(list);
      setError("");
      // 通知宿主最新任务列表（2026-12-26）：App 据此把「当前会话」的标题同步到
      // 顶栏——重命名当前任务后立即反映，无需刷新/切换。
      if (onTitlesChanged) onTitlesChanged(list);
    } catch (err) {
      setError((err && err.message) || String(err));
    }
  }, [onTitlesChanged]);

  // 打开时拉取；refreshKey（当前任务 id）变化时也刷新——新任务拿到 session_id 后
  // 列表要立刻出现该条。抽屉关闭时清掉未决的移除确认（避免下次打开时残留）。
  useEffect(() => {
    if (open) load();
    else setPendingDelete(null);
  }, [open, load, refreshKey]);

  // 弹层打开时：Esc = 取消（Enter 故意不绑定确认，避免误触即删）
  useEffect(() => {
    if (!pendingDelete) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") setPendingDelete(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pendingDelete]);

  // 点垃圾桶 → 只打开确认弹层，不碰接口
  const askDelete = (t) => {
    armedAtRef.current = Date.now();
    setPendingDelete(t);
  };

  // 弹层里点「确认移除」→ 才真删（并吃掉开层那一下的余波）
  const confirmDelete = async () => {
    const t = pendingDelete;
    if (!t) return;
    if (Date.now() - armedAtRef.current < CONFIRM_ARM_MS) return;
    setPendingDelete(null);
    try {
      await deleteSession(t.session_id);
      await load();
    } catch (err) {
      setError((err && err.message) || String(err));
    }
  };

  const startRename = (t) => {
    setRenameId(t.session_id);
    setDraft(t.custom_title || t.title);
  };

  const commitRename = async (t) => {
    try {
      await renameSession(t.session_id, draft.trim());
      setRenameId(null);
      await load();
    } catch (err) {
      setError((err && err.message) || String(err));
    }
  };

  return (
    <>
      <div className={"kb-mask" + (open ? " open" : "")} id="task-mask" onClick={onClose} />
      <aside className={"task-drawer" + (open ? " open" : "")} id="task-drawer" aria-label="任务列表">
        <div className="kb-head">
          <span className="kb-title">
            <Icon name="list" size={16} />
            {/* 主副两级（2026-12-26 用户定）：「历史对话」主标题粗体大字，
                「双击切换」操作提示小字弱化不抢视觉 */}
            <span className="kb-title-main">历史对话</span>
            <span className="kb-title-sub">「双击切换」</span>
          </span>
          <button className="kb-close" onClick={onClose} title="关闭" aria-label="关闭任务列表">
            <Icon name="close" size={14} />
          </button>
        </div>
        <div className={"kb-error" + (error ? " show" : "")}>{error}</div>
        <div className="task-list">
          {tasks.length === 0 && (
            <div className="task-empty">还没有任务。发一条消息就会开始一个新任务。</div>
          )}
          {tasks.map((t) => (
            <div
              key={t.session_id}
              className={"task-item" + (t.session_id === currentId ? " active" : "")}
              onClick={() => t.session_id !== currentId && onPick(t.session_id)}
            >
              {renameId === t.session_id ? (
                <div className="task-rename">
                  <input
                    value={draft}
                    autoFocus
                    maxLength={60}
                    onChange={(e) => setDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") commitRename(t);
                      if (e.key === "Escape") setRenameId(null);
                    }}
                  />
                  <button title="确定" onClick={() => commitRename(t)}>
                    <Icon name="tick" size={15} />
                  </button>
                  <button title="取消" onClick={() => setRenameId(null)}>
                    <Icon name="close" size={15} />
                  </button>
                </div>
              ) : (
                <>
                  <div className="task-row1">
                    <span className="task-title">{t.title}</span>
                    <span className={"task-badge " + (STATUS_CLASS[t.status] || "")}>
                      {t.status_label}
                    </span>
                  </div>
                  <div className="task-row2">
                    <span className="task-time">{fmtTime(t.updated_at)}</span>
                    {t.last_message && <span className="task-snippet">{t.last_message}</span>}
                  </div>
                </>
              )}
              {/* 编辑态隐藏编辑/删除钮（2026-12-26 用户口径）：输入框+确定/取消已够用，
                  两个悬浮钮与输入框挤在一行互相遮挡 */}
              {renameId !== t.session_id && (
                <div className="task-acts" onClick={(e) => e.stopPropagation()}>
                  <button title="重命名" onClick={() => startRename(t)}>
                    <Icon name="pencil" size={14} />
                  </button>
                  <button title="从列表移除" onClick={() => askDelete(t)}>
                    <Icon name="trash" size={14} />
                  </button>
                </div>
              )}
            </div>
          ))}
        </div>
      </aside>

      {pendingDelete && (
        <div
          className="confirm-mask"
          id="confirm-mask"
          onClick={() => setPendingDelete(null)}
        >
          <div
            className="confirm-box"
            role="dialog"
            aria-modal="true"
            aria-label="确认移除任务"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="confirm-title">从任务列表移除「{pendingDelete.title}」？</div>
            <div className="confirm-note">
              只从列表移除，磁盘上的行程产物与行程页面会保留。
            </div>
            <div className="confirm-acts">
              <button
                type="button"
                className="confirm-cancel"
                onClick={() => setPendingDelete(null)}
              >
                取消
              </button>
              <button type="button" className="confirm-ok" onClick={confirmDelete}>
                确认移除
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

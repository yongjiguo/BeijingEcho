// 管理后台（用户系统 2026-12-28 Task 10）：全屏覆盖层，四区 tab 切换——
//   统计（当日运营五卡）/ 用户（搜索+分页+封禁/重置密码/删除）/ 审计（选用户→
//   会话列表→消息详情）/ 配置（六键表单，逐键 PUT 保存）。
// 仅 admin 可打开（App.jsx gating），接口 403 由后端 _need_admin 兜底。
// 删除用户是破坏性动作（连带物理删除其全部会话数据），二次确认用应用内弹层——
// 不用 window.confirm（成因见 TaskDrawer.jsx 顶部注释：原生确认框会被连击/回车误应答）。
import { useCallback, useEffect, useRef, useState } from "react";
import Icon from "./Icon";
import { adminApi } from "../api/client";
import ConfirmDialog from "./ConfirmDialog";

// 弹层「武装」窗口：打开后这段时间内的确认点击一律忽略（同 TaskDrawer，防触发
// 它的那一下双击/回车落到确认按钮上——删除用户不可逆，宁可多一道保险）。
const CONFIRM_ARM_MS = 300;

// 六个配置键的中文标签（键名与 admin_api.CONFIG_KEYS 一致，顺序即表单顺序）
const CONFIG_LABELS = {
  guest_daily_std_limit: "游客每日标准生成额度",
  guest_daily_ip_limit: "游客每日 IP 生成额度",
  user_daily_std_limit: "注册用户每日标准额度",
  user_daily_deep_limit: "注册用户每日深度额度（基础）",
  user_daily_deep_limit_email_bonus: "邮箱验证深度加成（+N）",
  registration_open: "开放注册（true / false）",
};

// "2026-12-28T14:30:05" → "2026-12-28 14:30"（表格与列表通用的时间压缩格式）
const fmt = (s) => (s ? String(s).replace("T", " ").slice(0, 16) : "—");

const PAGE_SIZE = 20; // 与后端 list_users per_page 默认值一致

export default function AdminDashboard({ onClose }) {
  const [tab, setTab] = useState("stats");
  const [error, setError] = useState("");

  // ---- 统计区 ----
  const [stats, setStats] = useState(null);

  // ---- 用户区 ----
  const [users, setUsers] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [q, setQ] = useState(""); // 搜索草稿（回车才提交到 loadUsers）
  const [activeQ, setActiveQ] = useState("");
  const [busyId, setBusyId] = useState(null); // 行级操作进行中（防重复点击）
  const [rowMsg, setRowMsg] = useState("");
  const [resetId, setResetId] = useState(null); // 行内展开「重置密码」表单
  const [resetPw, setResetPw] = useState("");
  const [pendingDelete, setPendingDelete] = useState(null); // 删除确认弹层
  const [pendingBan, setPendingBan] = useState(null); // 封禁确认弹层（2026-12-28 用户口径）
  const armedAtRef = useRef(0);

  // ---- 审计区 ----
  const [auditUser, setAuditUser] = useState(null);
  const [auditSessions, setAuditSessions] = useState(null);
  const [auditDetail, setAuditDetail] = useState(null); // {session, messages, state}

  // ---- 配置区 ----
  const [cfg, setCfg] = useState(null); // {key: value} 六键
  const [cfgMsg, setCfgMsg] = useState("");

  // 统一错误壳：接口失败落到顶部错误条，不中断整页
  const wrap = useCallback(async (fn) => {
    try {
      setError("");
      return await fn();
    } catch (err) {
      setError((err && err.message) || String(err));
      return null;
    }
  }, []);

  const loadStats = useCallback(async () => {
    const d = await wrap(() => adminApi.stats());
    if (d) setStats(d);
  }, [wrap]);

  const loadUsers = useCallback(
    async (p = page, query = activeQ) => {
      const d = await wrap(() => adminApi.users(p, query));
      if (d) {
        setUsers(d.users || []);
        setTotal(d.total || 0);
        setPage(d.page || p);
      }
    },
    [wrap, page, activeQ]
  );

  // 配置加载：GET 返回 {key: value} 六键平铺
  const loadConfig = useCallback(async () => {
    const d = await wrap(() => adminApi.getConfig());
    if (d) setCfg(d);
  }, [wrap]);

  // tab 首次激活时拉数据（users 在审计区也要用，切换 tab 不清空已拉数据）
  useEffect(() => {
    if (tab === "stats") loadStats();
    else if (tab === "users") loadUsers();
    else if (tab === "audit" && users.length === 0) loadUsers(1, "");
    else if (tab === "config" && cfg === null) loadConfig();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab]);

  // Escape 关闭整页（与抽屉交互一致）
  useEffect(() => {
    const onKey = (e) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  // ---- 用户区动作 ----

  // 封禁/解封开关（封禁立即生效：该用户下次请求即被踢回 403）。
  // 封禁走确认弹层（2026-12-28 用户口径：影响他人账号的破坏性操作），
  // 解封为恢复性操作直接执行。
  const askBan = (u) => {
    if (u.status === "banned") {
      doBan(u);
      return;
    }
    armedAtRef.current = Date.now();
    setPendingBan(u);
  };
  const confirmBan = async () => {
    const u = pendingBan;
    if (!u) return;
    if (Date.now() - armedAtRef.current < CONFIRM_ARM_MS) return;
    setPendingBan(null);
    await doBan(u);
  };
  const doBan = async (u) => {
    setBusyId(u.id);
    setRowMsg("");
    const banned = u.status !== "banned";
    const d = await wrap(() => adminApi.ban(u.id, banned));
    setBusyId(null);
    if (d) {
      setRowMsg(`${u.username} 已${banned ? "封禁" : "解封"}`);
      await loadUsers();
    }
  };

  // 重置密码（行内表单提交）：后端同时写 password_changed_at → 该用户全部旧登录下线
  const doReset = async (u) => {
    setBusyId(u.id);
    setRowMsg("");
    const d = await wrap(() => adminApi.resetPw(u.id, resetPw));
    setBusyId(null);
    if (d) {
      setResetId(null);
      setResetPw("");
      setRowMsg(`${u.username} 的密码已重置，其所有登录已下线`);
    }
  };

  // 删除用户：先开确认弹层（武装），确认后才调 DELETE（连带物理删除其全部会话）
  const askDelete = (u) => {
    armedAtRef.current = Date.now();
    setPendingDelete(u);
  };
  const confirmDelete = async () => {
    const u = pendingDelete;
    if (!u) return;
    if (Date.now() - armedAtRef.current < CONFIRM_ARM_MS) return;
    setPendingDelete(null);
    setBusyId(u.id);
    setRowMsg("");
    const d = await wrap(() => adminApi.deleteUser(u.id));
    setBusyId(null);
    if (d) {
      setRowMsg(`${u.username} 已删除（含其全部会话数据）`);
      await loadUsers();
    }
  };

  // ---- 审计区动作 ----
  const pickAuditUser = async (u) => {
    setAuditUser(u);
    setAuditDetail(null);
    setAuditSessions(null);
    const d = await wrap(() => adminApi.userSessions(u.id));
    if (d) setAuditSessions(d.sessions || []);
  };
  const openAuditSession = async (s) => {
    setAuditDetail(null);
    const d = await wrap(() => adminApi.session(s.session_id));
    if (d) setAuditDetail(d);
  };

  // ---- 配置区动作 ----
  const saveConfigKey = async (key) => {
    setCfgMsg("");
    const d = await wrap(() => adminApi.setConfig(key, cfg[key] ?? ""));
    if (d) setCfgMsg(`已保存：${CONFIG_LABELS[key] || key} = ${cfg[key]}`);
  };

  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <div className="admin-mask" role="dialog" aria-label="管理后台">
      <div className="admin-panel">
        <div className="admin-head">
          <span className="admin-title">管理后台</span>
          <button type="button" className="kb-close" onClick={onClose} aria-label="关闭管理后台">
            <Icon name="close" size={16} />
          </button>
        </div>
        <div className="admin-tabs" role="tablist">
          {[
            ["stats", "统计"],
            ["users", "用户管理"],
            ["audit", "会话审计"],
            ["config", "系统配置"],
          ].map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={tab === key}
              className={"admin-tab" + (tab === key ? " active" : "")}
              onClick={() => setTab(key)}
            >
              {label}
            </button>
          ))}
        </div>
        {error && <div className="admin-error">{error}</div>}
        <div className="admin-body">
          {/* ---- 区一：统计卡片 ---- */}
          {tab === "stats" && (
            <div className="stat-grid">
              {stats === null ? (
                <div className="admin-empty">加载中…</div>
              ) : (
                <>
                  <div className="stat-card">
                    <div className="stat-num">{stats.user_count}</div>
                    <div className="stat-label">注册用户总数</div>
                  </div>
                  <div className="stat-card warn">
                    <div className="stat-num">{stats.banned_count}</div>
                    <div className="stat-label">封禁中</div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-num">{stats.guest_today}</div>
                    <div className="stat-label">今日活跃游客</div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-num">{stats.std_gen}</div>
                    <div className="stat-label">今日标准生成</div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-num">{stats.deep_gen}</div>
                    <div className="stat-label">今日深度生成</div>
                  </div>
                </>
              )}
            </div>
          )}

          {/* ---- 区二：用户表 ---- */}
          {tab === "users" && (
            <div>
              <div className="admin-toolbar">
                <input
                  className="admin-search"
                  value={q}
                  placeholder="搜索用户名或邮箱…（回车搜索）"
                  onChange={(e) => setQ(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      setActiveQ(q.trim());
                      loadUsers(1, q.trim());
                    }
                  }}
                />
                {rowMsg && <span className="admin-msg">{rowMsg}</span>}
              </div>
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>用户名</th>
                    <th>角色</th>
                    <th>状态</th>
                    <th>邮箱</th>
                    <th>创建时间</th>
                    <th>最近登录</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {users.map((u) => (
                    <tr key={u.id} className={u.status === "banned" ? "row-banned" : ""}>
                      <td>{u.id}</td>
                      <td className="cell-strong">{u.username}</td>
                      <td>{u.role === "admin" ? "管理员" : "用户"}</td>
                      <td>
                        <span className={"u-status " + (u.status === "banned" ? "s-banned" : "s-active")}>
                          {u.status === "banned" ? "已封禁" : "正常"}
                        </span>
                      </td>
                      <td className="cell-email">
                        {u.email || "—"}
                        {u.email_verified ? <span className="u-verified">已验证</span> : null}
                      </td>
                      <td>{fmt(u.created_at)}</td>
                      <td>{fmt(u.last_login_at)}</td>
                      <td className="cell-acts">
                        {u.role !== "admin" && (
                          <>
                            <button type="button" className="adm-btn" disabled={busyId === u.id}
                                    onClick={() => askBan(u)}>
                              {u.status === "banned" ? "解封" : "封禁"}
                            </button>
                            <button type="button" className="adm-btn"
                                    onClick={() => {
                                      setResetId(resetId === u.id ? null : u.id);
                                      setResetPw("");
                                    }}>
                              重置密码
                            </button>
                            <button type="button" className="adm-btn danger" disabled={busyId === u.id}
                                    onClick={() => askDelete(u)}>
                              删除
                            </button>
                          </>
                        )}
                      </td>
                    </tr>
                  ))}
                  {users.length === 0 && (
                    <tr>
                      <td colSpan={8} className="admin-empty">无匹配用户</td>
                    </tr>
                  )}
                </tbody>
              </table>
              {/* 行内重置密码表单：插在表格下方（单行展开，不撑破表格布局） */}
              {resetId !== null && (
                <div className="reset-row">
                  <span>为用户 #{resetId} 设置新密码（至少 8 位）：</span>
                  <input
                    className="admin-search"
                    type="password"
                    value={resetPw}
                    autoFocus
                    onChange={(e) => setResetPw(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && resetPw.length >= 8) doReset(users.find((x) => x.id === resetId));
                    }}
                  />
                  <button type="button" className="adm-btn primary"
                          disabled={resetPw.length < 8 || busyId === resetId}
                          onClick={() => doReset(users.find((x) => x.id === resetId))}>
                    确认重置
                  </button>
                  <button type="button" className="adm-btn" onClick={() => setResetId(null)}>取消</button>
                </div>
              )}
              <div className="admin-pager">
                <button type="button" className="adm-btn" disabled={page <= 1}
                        onClick={() => loadUsers(page - 1)}>上一页</button>
                <span>第 {page} / {pages} 页 · 共 {total} 人</span>
                <button type="button" className="adm-btn" disabled={page >= pages}
                        onClick={() => loadUsers(page + 1)}>下一页</button>
              </div>
            </div>
          )}

          {/* ---- 区三：审计（选用户 → 会话列表 → 消息详情） ---- */}
          {tab === "audit" && (
            <div className="audit-grid">
              <div className="audit-col">
                <div className="audit-label">1. 选择用户</div>
                <select
                  className="admin-search"
                  value={auditUser ? auditUser.id : ""}
                  onChange={(e) => {
                    const u = users.find((x) => x.id === Number(e.target.value));
                    if (u) pickAuditUser(u);
                  }}
                >
                  <option value="">— 选择要审计的用户 —</option>
                  {users.map((u) => (
                    <option key={u.id} value={u.id}>
                      #{u.id} {u.username}
                    </option>
                  ))}
                </select>
                <div className="audit-label">2. 会话列表{auditUser ? `（${auditUser.username}）` : ""}</div>
                {auditUser === null ? (
                  <div className="admin-empty">先选择用户</div>
                ) : auditSessions === null ? (
                  <div className="admin-empty">加载中…</div>
                ) : auditSessions.length === 0 ? (
                  <div className="admin-empty">该用户暂无会话</div>
                ) : (
                  <div className="audit-sessions">
                    {auditSessions.map((s) => (
                      <button
                        key={s.session_id}
                        type="button"
                        className={"audit-session" + (auditDetail && auditDetail.session.session_id === s.session_id ? " active" : "")}
                        onClick={() => openAuditSession(s)}
                      >
                        <span className="audit-s-title">{s.title || s.destination || s.session_id}</span>
                        <span className="audit-s-time">{fmt(s.updated_at)}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <div className="audit-col audit-detail">
                <div className="audit-label">3. 消息详情</div>
                {auditDetail === null ? (
                  <div className="admin-empty">点击左侧会话查看完整对话</div>
                ) : (
                  <div className="audit-msgs">
                    {auditDetail.messages.map((m, i) => (
                      <div key={i} className={"audit-msg role-" + m.role}>
                        <span className="audit-msg-role">{m.role === "user" ? "用户" : "助手"}</span>
                        <span className="audit-msg-content">{m.content}</span>
                      </div>
                    ))}
                    {auditDetail.messages.length === 0 && (
                      <div className="admin-empty">该会话无消息记录</div>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* ---- 区四：配置表单（六键，逐键保存） ---- */}
          {tab === "config" && (
            <div className="cfg-form">
              {cfg === null ? (
                <div className="admin-empty">加载中…</div>
              ) : (
                <>
                  {Object.keys(CONFIG_LABELS).map((key) => (
                    <div className="cfg-row" key={key}>
                      <label htmlFor={"cfg-" + key}>{CONFIG_LABELS[key]}</label>
                      <input
                        id={"cfg-" + key}
                        className="admin-search"
                        value={cfg[key] ?? ""}
                        onChange={(e) => setCfg({ ...cfg, [key]: e.target.value })}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") saveConfigKey(key);
                        }}
                      />
                      <button type="button" className="adm-btn primary" onClick={() => saveConfigKey(key)}>
                        保存
                      </button>
                    </div>
                  ))}
                  {cfgMsg && <div className="admin-msg cfg-msg">{cfgMsg}</div>}
                  <p className="cfg-note">
                    修改即时生效（配额接口每次实时读库）；额度调大不影响已消耗次数，只提高当日上限。
                  </p>
                </>
              )}
            </div>
          )}
        </div>
      </div>

      {/* 删除确认弹层（z-index 220 高于管理面板 150）：破坏性动作显式二次确认 */}
      {pendingDelete && (
        <div className="confirm-mask" onClick={() => setPendingDelete(null)}>
          <div className="confirm-box" onClick={(e) => e.stopPropagation()}>
            <div className="confirm-title">确认删除用户「{pendingDelete.username}」？</div>
            <div className="confirm-note">
              该操作不可恢复：用户的账号将被物理删除，其会话将一并删除（含全部对话记录与磁盘产物）。
              已生成的分享链接将不再受归属校验保护（存量链接仍可打开，属规格 §16 预期取舍）。
            </div>
            <div className="confirm-acts">
              <button type="button" className="confirm-cancel" onClick={() => setPendingDelete(null)}>
                取消
              </button>
              <button type="button" className="confirm-ok" onClick={confirmDelete}>
                确认删除
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 封禁确认弹层（2026-12-28 用户口径，ConfirmDialog 通用组件）：封禁立即
          生效影响他人账号，显式二次确认；解封不走弹层（恢复性操作）。 */}
      {pendingBan && (
        <ConfirmDialog
          title={`确认封禁用户「${pendingBan.username}」？`}
          note="封禁立即生效：该用户将被踢下线且无法登录与生成行程；可随时解封恢复。"
          okText="封禁"
          onOk={confirmBan}
          onCancel={() => setPendingBan(null)}
        />
      )}
    </div>
  );
}

// API client：对话/规划 SSE 流式请求 + 知识库请求封装 + 产物 URL 拼接。
//
// SSE 解析行为基准对齐既有 agent/api/static/index.html 的
// postStream / readSSE / handleBlock / onEvent（约 930-1010 行）：
// fetch + body.getReader() + "\n\n" 分帧 + event:/data: 解析 + JSON.parse。

/**
 * 解析单个 SSE 帧块（已按 "\n\n" 切分），返回 { event, data } 或 null。
 * 逐行识别 "event: " / "data: " 前缀（与旧实现同口径）。
 */
export function handleBlock(block) {
  let ev = null;
  let data = null;
  for (const line of block.split("\n")) {
    if (line.startsWith("event: ")) ev = line.slice(7);
    else if (line.startsWith("data: ")) data = line.slice(6);
  }
  if (!ev) return null;
  let payload = null;
  try {
    payload = data ? JSON.parse(data) : null;
  } catch (err) {
    payload = null;
  }
  return { event: ev, data: payload };
}

/**
 * 读取 text/event-stream 响应体，逐帧回调 onEvent(event, data)。
 * 与旧 readSSE 等价：TextDecoder 流式解码 + "\n\n" 分帧。
 */
export async function readSSE(resp, onEvent) {
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const chunk = await reader.read();
    if (chunk.done) break;
    buf += decoder.decode(chunk.value, { stream: true });
    let idx;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      const parsed = handleBlock(block);
      if (parsed) onEvent(parsed.event, parsed.data);
    }
  }
}

/**
 * POST JSON 并以 SSE 流式消费响应；非 2xx 时合成一条 error 事件。
 * 与旧 postStream 等价（旧版 busy 管理在 UI 层，这里交给调用方）。
 */
export async function postStream(url, payload, onEvent) {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!resp.ok) {
    // 用户系统（2026-12-28）：429 附 {detail,used,limit}，401/403 附 detail——
    // 解析 JSON 错误体透传，供 UI 做配额引导/登录跳转，不再只给 HTTP 状态码。
    let data = { message: "请求失败：HTTP " + resp.status };
    try {
      const body = await resp.json();
      if (body && body.detail) {
        data = { message: typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail),
                 status: resp.status, used: body.used, limit: body.limit };
      }
    } catch (err) { /* 非 JSON 错误体，保留 HTTP 状态提示 */ }
    onEvent("error", data);
    return;
  }
  await readSSE(resp, onEvent);
}

// ---- 用户系统（2026-12-28）：身份 / 注册登录 / 邮箱绑定 / 管理端 ----

/** GET /api/auth/me → {role, username?, email?, email_verified?, quota{...}}。 */
export async function fetchMe() {
  const resp = await fetch("/api/auth/me");
  if (!resp.ok) throw new Error("身份加载失败：HTTP " + resp.status);
  return resp.json();
}

/** 注册（成功即自动登录：响应 Set-Cookie）。 */
export async function authRegister(username, password) {
  return authPost("/api/auth/register", { username, password });
}

/** 登录（account = 用户名或已验证邮箱）。 */
export async function authLogin(account, password) {
  return authPost("/api/auth/login", { account, password });
}

async function authPost(url, body) {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  let data = {};
  try { data = await resp.json(); } catch (err) { data = {}; }
  if (!resp.ok) {
    const err = new Error((data && data.detail) || ("HTTP " + resp.status));
    err.status = resp.status;
    throw err;
  }
  return data;
}

/** 登出：清双 cookie，退回游客态。 */
export async function authLogout() {
  await fetch("/api/auth/logout", { method: "POST" });
}

/** 绑定邮箱（登录态）：后端发验证邮件；SMTP 未配置 → 503。 */
export async function bindEmail(email) {
  const resp = await fetch("/api/auth/email", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email }),
  });
  let data = {};
  try { data = await resp.json(); } catch (err) { data = {}; }
  if (!resp.ok) {
    const err = new Error((data && data.detail) || ("HTTP " + resp.status));
    err.status = resp.status;
    throw err;
  }
  return data;
}

/** 解绑邮箱：深度额度回落基础值。 */
export async function unbindEmail() {
  const resp = await fetch("/api/auth/email/unbind", { method: "POST" });
  if (!resp.ok) throw new Error("解绑失败：HTTP " + resp.status);
  return resp.json();
}

/** 忘记密码：无论邮箱是否存在统一成功文案（防枚举）。 */
export async function forgotPassword(email) {
  const resp = await fetch("/api/auth/forgot-password", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email }),
  });
  let data = {};
  try { data = await resp.json(); } catch (err) { data = {}; }
  if (!resp.ok) {
    const err = new Error((data && data.detail) || ("HTTP " + resp.status));
    err.status = resp.status;
    throw err;
  }
  return data;
}

/** 重置密码（令牌来自邮件链接）。 */
export async function resetPassword(token, newPassword) {
  return authPost("/api/auth/reset-password", { token, new_password: newPassword });
}

// ---- 管理端（/api/admin/*，全部要求 admin 角色） ----

async function adminFetch(url, opts) {
  const resp = await fetch(url, opts);
  let data = {};
  try { data = await resp.json(); } catch (err) { data = {}; }
  if (!resp.ok) {
    const err = new Error((data && data.detail) || ("HTTP " + resp.status));
    err.status = resp.status;
    throw err;
  }
  return data;
}

export const adminApi = {
  users: (page = 1, q = "") =>
    adminFetch(`/api/admin/users?page=${page}&q=${encodeURIComponent(q)}`),
  ban: (id, banned) =>
    adminFetch(`/api/admin/users/${id}/ban`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ banned }),
    }),
  resetPw: (id, newPassword) =>
    adminFetch(`/api/admin/users/${id}/reset-password`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ new_password: newPassword }),
    }),
  deleteUser: (id) =>
    adminFetch(`/api/admin/users/${id}`, { method: "DELETE" }),
  stats: () => adminFetch("/api/admin/stats"),
  userSessions: (id) => adminFetch(`/api/admin/users/${id}/sessions`),
  session: (sid) => adminFetch(`/api/admin/sessions/${sid}`),
  getConfig: () => adminFetch("/api/admin/config"),
  setConfig: (key, value) =>
    adminFetch("/api/admin/config", {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key, value }),
    }),
};

/**
 * POST /api/chat：body { session_id?, message }，SSE 流。
 * SSE 事件：message / state / candidates / progress / result / error。
 */
export async function chatStream({ sessionId, message }, onEvent) {
  return postStream("/api/chat", { session_id: sessionId, message }, onEvent);
}

/**
 * POST /api/plan：body { session_id, destination_choice?, depth?, theme? }，SSE 流。
 * depth（深度模式 Task 10）：仅深度生成为 "deep" 才带该键，普通路径请求体不变。
 * theme（2026-12-28 模板可选）：仅随深度请求携带（五枚举之一）；普通模式后端锁 classic。
 */
export async function planStream({ sessionId, destinationChoice, depth, theme }, onEvent) {
  const payload = { session_id: sessionId };
  if (destinationChoice) payload.destination_choice = destinationChoice;
  if (depth) payload.depth = depth;
  if (depth === "deep" && theme) payload.theme = theme;
  return postStream("/api/plan", payload, onEvent);
}

/**
 * POST /api/summary：要素齐后点「文字摘要」→ 一次非流式请求，成功返回 { ok, text }。
 * 失败抛出含 FastAPI detail 的 Error（要素未齐 422 / 模型失败 503），供 UI 直接提示。
 */
export async function requestTextSummary(sessionId) {
  const resp = await fetch("/api/summary", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId }),
  });
  let body = {};
  try {
    body = await resp.json();
  } catch (err) {
    body = {};
  }
  if (!resp.ok) throw new Error((body && body.detail) || ("HTTP " + resp.status));
  return body;
}

// ---- 任务（会话 = 一个任务）：列表 / 详情 / 删除 / 重命名 ----
//
// 「会话 = 一个任务」是 2026-12-20 用户确认的口径：任务列表即会话列表。
// 删除是软删除（只从列表移除，磁盘产物与行程页面保留），故为非破坏性。

/** GET /api/sessions → [{session_id,title,status,status_label,...}]，失败抛 Error。 */
export async function fetchSessions() {
  const resp = await fetch("/api/sessions");
  if (!resp.ok) throw new Error("加载任务列表失败：HTTP " + resp.status);
  const data = await resp.json();
  return (data && data.sessions) || [];
}

/** GET /api/sessions/{id} → 详情（含 messages 全量、review_url、plan_url）。 */
export async function fetchSession(sessionId) {
  const resp = await fetch("/api/sessions/" + encodeURIComponent(sessionId));
  if (!resp.ok) throw new Error("加载任务失败：HTTP " + resp.status);
  return resp.json();
}

/** DELETE /api/sessions/{id} → 从任务列表移除（软删除）。 */
export async function deleteSession(sessionId) {
  const resp = await fetch("/api/sessions/" + encodeURIComponent(sessionId), {
    method: "DELETE",
  });
  if (!resp.ok) throw new Error("删除失败：HTTP " + resp.status);
  return resp.json();
}

/** POST /api/sessions/{id}/title → 重命名（title 传空串即回到自动标题）。 */
export async function renameSession(sessionId, title) {
  const resp = await fetch("/api/sessions/" + encodeURIComponent(sessionId) + "/title", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
  if (!resp.ok) throw new Error("重命名失败：HTTP " + resp.status);
  return resp.json();
}

// ---- 产物路由 URL 拼接（GET /t/{dir}、/t/{dir}/plan.md、/t/{dir}/plan-en.html） ----

export function planUrl(dir) {
  return "/t/" + dir;
}

export function planMdUrl(dir) {
  return "/t/" + dir + "/plan.md";
}

export function planEnUrl(dir) {
  return "/t/" + dir + "/plan-en.html";
}

/**
 * 知识库请求统一封装：失败抛出含 FastAPI detail 的 Error（供 UI 提示）。
 */
export async function kbFetch(url, opts) {
  const resp = await fetch(url, opts);
  if (!resp.ok) {
    let detail = "请求失败：HTTP " + resp.status;
    try {
      const body = await resp.json();
      if (body && body.detail) detail = body.detail;
    } catch (err) {
      // 非 JSON 错误体，保留 HTTP 状态提示
    }
    throw new Error(detail);
  }
  return resp.json();
}

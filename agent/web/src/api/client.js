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
    onEvent("error", { message: "请求失败：HTTP " + resp.status });
    return;
  }
  await readSSE(resp, onEvent);
}

/**
 * POST /api/chat：body { session_id?, message }，SSE 流。
 * SSE 事件：message / state / candidates / progress / result / error。
 */
export async function chatStream({ sessionId, message }, onEvent) {
  return postStream("/api/chat", { session_id: sessionId, message }, onEvent);
}

/**
 * POST /api/plan：body { session_id, destination_choice? }，SSE 流。
 */
export async function planStream({ sessionId, destinationChoice }, onEvent) {
  const payload = { session_id: sessionId };
  if (destinationChoice) payload.destination_choice = destinationChoice;
  return postStream("/api/plan", payload, onEvent);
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

// 偏好规则 tab：表单（偏好内容/目的地/标签 + 添加）+ 规则卡列表（含删除）。
// 锚定旧页 index.html 501-513（DOM）与 loadKbInsights/addInsight/deleteKbInsight（1213-1284）。
// 删除确认（2026-12-28 用户口径）：弃原生 window.confirm，改应用内弹层 ConfirmDialog。
import { useCallback, useEffect, useState } from "react";
import ConfirmDialog from "../ConfirmDialog";

export default function InsightsTab({ open, openTick, kbFetch, showError }) {
  const [text, setText] = useState("");
  const [dest, setDest] = useState("");
  const [tags, setTags] = useState("");
  const [rows, setRows] = useState([]);
  const [adding, setAdding] = useState(false);
  const [pendingDelete, setPendingDelete] = useState(null); // 待删规则 id

  const loadInsights = useCallback(async () => {
    const data = await kbFetch("/api/kb/insights");
    if (data) setRows(data);
  }, [kbFetch]);

  useEffect(() => {
    if (!open) return;
    loadInsights();
  }, [open, openTick, loadInsights]);

  const addInsight = async () => {
    const t = text.trim();
    if (!t) {
      showError("请先输入偏好内容");
      return;
    }
    // 目的地留空则由后端兜底为「全局」（POST 契约 dest 可选）；中英文逗号均可分隔标签
    const d = dest.trim();
    const tagList = tags
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean);
    setAdding(true);
    const data = await kbFetch("/api/kb/insights", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dest: d, text: t, tags: tagList }),
    });
    setAdding(false);
    if (!data) return;
    setText("");
    setDest("");
    setTags("");
    loadInsights();
  };

  const deleteInsight = async (id) => {
    const data = await kbFetch("/api/kb/insights/" + id, { method: "DELETE" });
    if (!data) return;
    loadInsights();
  };

  return (
    <>
      <div className="kb-form">
        <input
          id="kb-insight-text"
          type="text"
          placeholder="一句话偏好，如：全家不吃辣，餐厅避开川菜"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <input
          id="kb-insight-dest"
          type="text"
          placeholder="目的地（留空 = 全局），如：三亚"
          value={dest}
          onChange={(e) => setDest(e.target.value)}
        />
        <div className="kb-form-row">
          <input
            id="kb-insight-tags"
            type="text"
            placeholder="标签（逗号分隔），如：diet,restaurant"
            value={tags}
            onChange={(e) => setTags(e.target.value)}
          />
          <button className="kb-add-btn" id="kb-insight-add" disabled={adding} onClick={addInsight}>
            添加
          </button>
        </div>
      </div>
      <div id="kb-insights-list">
        {rows.length === 0 ? (
          <div className="kb-empty">暂无偏好规则，添加一条试试</div>
        ) : (
          rows.map((r) => (
            <div key={r.id} className="kb-ins-card">
              <div className="kb-ins-text">{r.text}</div>
              <div className="kb-ins-meta">
                <span className="kb-tag">{r.dest}</span>
                {(r.tags || []).map((t, i) => (
                  <span key={i} className="kb-tag">
                    {t}
                  </span>
                ))}
                <span className="kb-time">{(r.created_at || "").replace("T", " ")}</span>
                <button
                  className="kb-mini-btn kb-del"
                  onClick={() => setPendingDelete(r.id)}
                >
                  删除
                </button>
              </div>
            </div>
          ))
        )}
      </div>
      {pendingDelete !== null && (
        <ConfirmDialog
          title="确定删除这条偏好规则吗？"
          note="删除后生成行程时将不再应用该偏好。"
          okText="删除"
          onOk={() => {
            const id = pendingDelete;
            setPendingDelete(null);
            deleteInsight(id);
          }}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </>
  );
}

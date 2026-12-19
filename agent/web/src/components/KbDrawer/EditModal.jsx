// 事实编辑弹层：payload JSON textarea + TTL 输入 + 取消/保存。
// 锚定旧页 index.html 534-547（DOM）与 openKbEdit/saveKbEdit（1159-1202）。
import { useState } from "react";

export default function EditModal({ row, kbFetch, showError, onClose, onSaved }) {
  const [payloadText, setPayloadText] = useState(
    JSON.stringify(row.payload, null, 2)
  );
  const [ttl, setTtl] = useState(row.ttl_days == null ? "" : row.ttl_days);
  const [saving, setSaving] = useState(false);

  const save = async () => {
    let payload;
    try {
      payload = JSON.parse(payloadText);
    } catch (err) {
      showError("payload 不是合法 JSON：" + err.message);
      return;
    }
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      showError("payload 必须是 JSON 对象（dict）");
      return;
    }
    const ttlRaw = String(ttl).trim();
    setSaving(true);
    const data = await kbFetch("/api/kb/facts", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        dest: row.dest,
        category: row.category,
        key: row.key,
        payload,
        ttl_days: ttlRaw === "" ? null : Number(ttlRaw),
      }),
    });
    setSaving(false);
    if (!data) return;
    onClose();
    onSaved();
  };

  return (
    <div className="kb-edit-mask open" id="kb-edit-mask">
      <div className="kb-edit-card">
        <div className="kb-edit-title" id="kb-edit-title">
          {"编辑事实：" + row.category + " / " + row.key}
        </div>
        <textarea
          id="kb-edit-payload"
          spellCheck={false}
          value={payloadText}
          onChange={(e) => setPayloadText(e.target.value)}
        />
        <div className="kb-edit-row">
          <span>TTL（天，留空 = 不过期）：</span>
          <input
            id="kb-edit-ttl"
            type="number"
            min="0"
            value={ttl}
            onChange={(e) => setTtl(e.target.value)}
          />
        </div>
        <div className="kb-edit-actions">
          <button className="kb-cancel" onClick={onClose}>
            取消
          </button>
          <button className="kb-save" id="kb-edit-save" disabled={saving} onClick={save}>
            保存
          </button>
        </div>
      </div>
    </div>
  );
}

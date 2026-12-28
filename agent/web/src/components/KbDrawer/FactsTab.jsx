// 事实 tab：三筛选（目的地/类别/层级）+ 表格（类别/键/层级/核实日期/TTL/操作）。
// 锚定旧页 index.html 478-500（DOM）与 loadKbFacts/openKbEdit/deleteKbFact（1107-1211）。
// 删除确认（2026-12-28 用户口径）：弃原生 window.confirm，改应用内弹层 ConfirmDialog。
import { useCallback, useEffect, useState } from "react";
import EditModal from "./EditModal";
import ConfirmDialog from "../ConfirmDialog";

export default function FactsTab({ open, openTick, destOptions, kbFetch, showError }) {
  const [dest, setDest] = useState("");
  const [category, setCategory] = useState("");
  const [layer, setLayer] = useState("");
  const [rows, setRows] = useState([]);
  const [editing, setEditing] = useState(null);
  const [pendingDelete, setPendingDelete] = useState(null); // 待删事实行

  const loadFacts = useCallback(async () => {
    const params = new URLSearchParams();
    if (dest) params.set("dest", dest);
    if (category) params.set("category", category);
    if (layer) params.set("layer", layer);
    const qs = params.toString();
    const data = await kbFetch("/api/kb/facts" + (qs ? "?" + qs : ""));
    if (data) setRows(data);
  }, [dest, category, layer, kbFetch]);

  useEffect(() => {
    if (!open) return;
    loadFacts();
  }, [open, openTick, loadFacts]);

  // 概览刷新后同步目的地下拉（保留当前选择，若已不存在则回退全部）
  useEffect(() => {
    if (dest && !destOptions.includes(dest)) setDest("");
  }, [destOptions, dest]);

  const deleteFact = async (row) => {
    const url =
      "/api/kb/facts/" +
      encodeURIComponent(row.dest) +
      "/" +
      encodeURIComponent(row.category) +
      "/" +
      encodeURIComponent(row.key);
    const data = await kbFetch(url, { method: "DELETE" });
    if (!data) return;
    loadFacts();
  };

  return (
    <>
      <div className="kb-filters">
        <select id="kb-filter-dest" value={dest} onChange={(e) => setDest(e.target.value)}>
          <option value="">全部目的地</option>
          {destOptions.map((d) => (
            <option key={d} value={d}>
              {d}
            </option>
          ))}
        </select>
        <select id="kb-filter-cat" value={category} onChange={(e) => setCategory(e.target.value)}>
          <option value="">全部类别</option>
          <option value="poi">poi 景点</option>
          <option value="parking">parking 停车</option>
          <option value="restaurant">restaurant 餐厅</option>
        </select>
        <select id="kb-filter-layer" value={layer} onChange={(e) => setLayer(e.target.value)}>
          <option value="">全部层级</option>
          <option value="curated">curated 档案</option>
          <option value="fact">fact 采集</option>
        </select>
      </div>
      <table className="kb-table">
        <thead>
          <tr>
            <th>类别</th>
            <th>键</th>
            <th>层级</th>
            <th>核实日期</th>
            <th>TTL</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody id="kb-facts-tbody">
          {rows.map((r, i) => {
            const curated = r.layer === "curated";
            const tip = "源自 tour-operator 档案，请改源头后重新导入";
            return (
              <tr key={i}>
                <td>{r.category}</td>
                <td className="kb-key" title={JSON.stringify(r.payload)}>
                  {r.key}
                </td>
                <td>
                  <span className={"badge " + r.layer}>
                    {r.layer === "curated" ? "档案" : "采集"}
                  </span>
                </td>
                <td>{(r.verified_at || "").slice(0, 10)}</td>
                <td>{r.ttl_days == null ? "永久" : r.ttl_days + " 天"}</td>
                <td>
                  <div className="kb-op">
                    <button
                      disabled={curated}
                      title={curated ? tip : undefined}
                      onClick={() => !curated && setEditing(r)}
                    >
                      编辑
                    </button>
                    <button
                      className="kb-del"
                      disabled={curated}
                      title={curated ? tip : undefined}
                      onClick={() => !curated && setPendingDelete(r)}
                    >
                      删除
                    </button>
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="kb-empty" id="kb-facts-empty" style={{ display: rows.length ? "none" : "block" }}>
        暂无事实数据
      </div>

      {editing && (
        <EditModal
          row={editing}
          kbFetch={kbFetch}
          showError={showError}
          onClose={() => setEditing(null)}
          onSaved={loadFacts}
        />
      )}

      {pendingDelete && (
        <ConfirmDialog
          title={`确定删除「${pendingDelete.key}」这条事实吗？`}
          note="删除后不可恢复。"
          okText="删除"
          onOk={() => {
            const row = pendingDelete;
            setPendingDelete(null);
            deleteFact(row);
          }}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </>
  );
}

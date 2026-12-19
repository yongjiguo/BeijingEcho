// 概览 tab：四层计数卡 + 覆盖目的地 + tour-operator 精选层导入。
// 锚定旧页 index.html 514-532（DOM）与 loadKbOverview/runKbImport（1069-1098/1286-1305）。
import { useEffect, useState } from "react";

const DEFAULT_IMPORT_PATH = "/Users/mac/.agents/skills/tour-operator/knowledge";

export default function OverviewTab({
  open,
  active,
  openTick,
  overview,
  loadOverview,
  kbFetch,
  showError,
}) {
  const [importPath, setImportPath] = useState(DEFAULT_IMPORT_PATH);
  const [importing, setImporting] = useState(false);
  const [resultText, setResultText] = useState("");
  const [resultClass, setResultClass] = useState("");

  useEffect(() => {
    if (open && active) loadOverview();
  }, [open, active, openTick, loadOverview]);

  const counts = (overview && overview.counts) || {};
  const dests = (overview && overview.sample_dests) || [];

  const runImport = async () => {
    const sourcePath = importPath.trim();
    if (!sourcePath) {
      showError("请输入 tour-operator knowledge 路径");
      return;
    }
    setImporting(true);
    setResultClass("");
    setResultText("导入中…");
    const data = await kbFetch("/api/kb/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source_path: sourcePath }),
    });
    setImporting(false);
    if (!data) {
      setResultText("");
      return;
    }
    setResultClass("kb-import-result ok");
    setResultText("✅ 导入成功：" + (data.output || ""));
    loadOverview();
  };

  return (
    <>
      <div className="stat-grid">
        <div className="stat-card">
          <div className="stat-num" id="kb-stat-curated">
            {counts.curated ?? "-"}
          </div>
          <div className="stat-label">curated 档案</div>
        </div>
        <div className="stat-card">
          <div className="stat-num" id="kb-stat-fact">
            {counts.fact ?? "-"}
          </div>
          <div className="stat-label">fact 采集</div>
        </div>
        <div className="stat-card">
          <div className="stat-num" id="kb-stat-insight">
            {counts.insight ?? "-"}
          </div>
          <div className="stat-label">insight 偏好</div>
        </div>
        <div className="stat-card">
          <div className="stat-num" id="kb-stat-pricing">
            {counts.pricing ?? "-"}
          </div>
          <div className="stat-label">pricing 报价</div>
        </div>
      </div>
      <div className="kb-section-title">覆盖目的地</div>
      <div className="kb-dests" id="kb-dests">
        {dests.length === 0 ? (
          <span className="kb-empty" style={{ padding: "6px 0" }}>
            暂无目的地
          </span>
        ) : (
          dests.map((d) => (
            <span key={d} className="kb-dest-pill">
              {d}
            </span>
          ))
        )}
      </div>
      <div className="kb-section-title">从 tour-operator 导入精选层</div>
      <div className="kb-import-box">
        <input
          id="kb-import-path"
          type="text"
          value={importPath}
          onChange={(e) => setImportPath(e.target.value)}
        />
        <div className="kb-form-row">
          <button className="kb-add-btn" id="kb-import-btn" disabled={importing} onClick={runImport}>
            导入精选层
          </button>
        </div>
        <div className={"kb-import-result " + resultClass} id="kb-import-result">
          {resultText}
        </div>
      </div>
    </>
  );
}

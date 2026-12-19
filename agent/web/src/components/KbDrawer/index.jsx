// 知识库设置抽屉（⚙️ → 右侧滑出）：三 tab（事实 / 偏好规则 / 概览）。
// 锚定旧页 index.html 466-547（DOM）与 1013-1305（kbFetch/openKb/switchKbTab 等逻辑）。
// 统一 fetch 封装与旧 kbFetch 同口径：失败在抽屉顶部红条提示（含 FastAPI detail）并返回 null。
import { useCallback, useEffect, useRef, useState } from "react";
import FactsTab from "./FactsTab";
import InsightsTab from "./InsightsTab";
import OverviewTab from "./OverviewTab";

export default function KbDrawer({ open, onClose }) {
  const [tab, setTab] = useState("facts");
  const [error, setError] = useState("");
  const [overview, setOverview] = useState(null);
  const [openTick, setOpenTick] = useState(0);
  const errorTimer = useRef(null);

  const showError = useCallback((msg) => {
    setError(msg || "请求失败");
    clearTimeout(errorTimer.current);
    errorTimer.current = setTimeout(() => setError(""), 6000);
  }, []);

  const kbFetch = useCallback(
    async (url, opts) => {
      let resp;
      try {
        resp = await fetch(url, opts);
      } catch (err) {
        showError("网络异常：" + err);
        return null;
      }
      if (!resp.ok) {
        let detail = "请求失败：HTTP " + resp.status;
        try {
          const body = await resp.json();
          if (body && body.detail) detail = body.detail;
        } catch (err) {
          /* 非 JSON 错误体，保留 HTTP 状态提示 */
        }
        showError(detail);
        return null;
      }
      try {
        return await resp.json();
      } catch (err) {
        return null;
      }
    },
    [showError]
  );

  const loadOverview = useCallback(async () => {
    const data = await kbFetch("/api/kb/overview");
    if (data) setOverview(data);
    return data;
  }, [kbFetch]);

  // openKb：打开时加载概览（facts/insights tab 各自据 openTick 拉取）。
  useEffect(() => {
    if (open) {
      setOpenTick((n) => n + 1);
      loadOverview();
    }
  }, [open, loadOverview]);

  const destOptions = (overview && overview.sample_dests) || [];

  return (
    <>
      <div className={"kb-mask" + (open ? " open" : "")} id="kb-mask" onClick={onClose} />
      <aside
        className={"kb-drawer" + (open ? " open" : "")}
        id="kb-drawer"
        aria-label="知识库设置"
      >
        <div className="kb-head">
          <span className="kb-title">⚙️ 知识库设置</span>
          <button className="kb-close" onClick={onClose} title="关闭">
            ✕
          </button>
        </div>
        <div className={"kb-error" + (error ? " show" : "")} id="kb-error">
          {error}
        </div>
        <div className="kb-tabs">
          {[
            ["facts", "事实"],
            ["insights", "偏好规则"],
            ["overview", "概览"],
          ].map(([name, label]) => (
            <button
              key={name}
              className={"kb-tab" + (name === tab ? " active" : "")}
              id={"kb-tab-" + name}
              onClick={() => setTab(name)}
            >
              {label}
            </button>
          ))}
        </div>

        <div className={"kb-pane" + (tab === "facts" ? "" : " hidden")} id="kb-pane-facts">
          <FactsTab
            open={open}
            openTick={openTick}
            destOptions={destOptions}
            kbFetch={kbFetch}
            showError={showError}
          />
        </div>
        <div className={"kb-pane" + (tab === "insights" ? "" : " hidden")} id="kb-pane-insights">
          <InsightsTab open={open} openTick={openTick} kbFetch={kbFetch} showError={showError} />
        </div>
        <div className={"kb-pane" + (tab === "overview" ? "" : " hidden")} id="kb-pane-overview">
          <OverviewTab
            open={open}
            active={tab === "overview"}
            openTick={openTick}
            overview={overview}
            loadOverview={loadOverview}
            kbFetch={kbFetch}
            showError={showError}
          />
        </div>
      </aside>
    </>
  );
}

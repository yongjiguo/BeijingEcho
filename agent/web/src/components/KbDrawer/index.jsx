// 知识库设置抽屉（顶栏设置图标 → 右侧滑出）。
// 顶层两大 tab（2026-12-27 B+C 指南嵌入定稿）：[知识库 | 使用指南]——知识库=原三小
// tab（事实/偏好规则/概览）原样；使用指南=直接 iframe /assets/guide.html（StaticFiles
// 已挂 /assets，零后端改动）。tab 受控（App 提升），欢迎卡经 onOpenGuide 直达指南 tab；
// 齿轮打开默认知识库 tab（由 App 的 onOpenKb 重置）。标题随 tab 动态。
// 锚定旧页 index.html 466-547（DOM）与 1013-1305（kbFetch/openKb/switchKbTab 等逻辑）。
// 统一 fetch 封装与旧 kbFetch 同口径：失败在抽屉顶部红条提示（含 FastAPI detail）并返回 null。
import { useCallback, useEffect, useRef, useState } from "react";
import Icon from "../Icon";
import FactsTab from "./FactsTab";
import InsightsTab from "./InsightsTab";
import OverviewTab from "./OverviewTab";

export default function KbDrawer({ open, onClose, tab = "kb", onTabChange }) {
  const [subTab, setSubTab] = useState("facts");
  const [error, setError] = useState("");
  const [overview, setOverview] = useState(null);
  const [openTick, setOpenTick] = useState(0);
  const errorTimer = useRef(null);
  const mainTab = tab === "guide" ? "guide" : "kb";
  const setMainTab = (t) => onTabChange && onTabChange(t);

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
        aria-label="设置与指南"
      >
        <div className="kb-head">
          <span className="kb-title">
            <Icon name="settings" size={16} />
            设置与指南
          </span>
          <button className="kb-close" onClick={onClose} title="关闭" aria-label="关闭设置与指南">
            <Icon name="close" size={14} />
          </button>
        </div>
        <div className={"kb-error" + (error && mainTab === "kb" ? " show" : "")} id="kb-error">
          {error}
        </div>
        {/* 顶层两大 tab（2026-12-27 方案三·贯通式定稿）：使用指南在左；选中 tab
            白底浮起、脚下分隔线断开、与内容区上下贯通（浏览器「打开一页」范式） */}
        <div className="kb-maintabs">
          <button
            type="button"
            className={"kb-maintab" + (mainTab === "guide" ? " active" : "")}
            onClick={() => setMainTab("guide")}
          >
            使用指南
          </button>
          <button
            type="button"
            className={"kb-maintab" + (mainTab === "kb" ? " active" : "")}
            onClick={() => setMainTab("kb")}
          >
            知识库
          </button>
        </div>
        {mainTab === "guide" ? (
          <div className="kb-guide-pane">
            <iframe src="/assets/guide.html" title="使用指南" />
          </div>
        ) : (
          <>
        <div className="kb-tabs">
          {[
            ["facts", "事实"],
            ["insights", "偏好规则"],
            ["overview", "概览"],
          ].map(([name, label]) => (
            <button
              key={name}
              className={"kb-tab" + (name === subTab ? " active" : "")}
              id={"kb-tab-" + name}
              onClick={() => setSubTab(name)}
            >
              {label}
            </button>
          ))}
        </div>

        <div className={"kb-pane" + (subTab === "facts" ? "" : " hidden")} id="kb-pane-facts">
          <FactsTab
            open={open}
            openTick={openTick}
            destOptions={destOptions}
            kbFetch={kbFetch}
            showError={showError}
          />
        </div>
        <div className={"kb-pane" + (subTab === "insights" ? "" : " hidden")} id="kb-pane-insights">
          <InsightsTab open={open} openTick={openTick} kbFetch={kbFetch} showError={showError} />
        </div>
        <div className={"kb-pane" + (subTab === "overview" ? "" : " hidden")} id="kb-pane-overview">
          <OverviewTab
            open={open}
            active={subTab === "overview"}
            openTick={openTick}
            overview={overview}
            loadOverview={loadOverview}
            kbFetch={kbFetch}
            showError={showError}
          />
        </div>
          </>
        )}
      </aside>
    </>
  );
}

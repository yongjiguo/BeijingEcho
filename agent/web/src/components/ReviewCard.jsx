// 评审卡：对话内嵌评审页 iframe（规划完先出本卡，不出正式页预览）。
// 三个动作（保存 / 提交修订 / 最终定版）都在 iframe 内的评审页上操作；评审页通过
// postMessage 通知本卡（同源校验）：
//   rv-ready     → 评审页就绪，收起 loading
//   rv-submitted → 已提交修订，重载 iframe 显示新版本
//   rv-finalized → 已定版，回调 onFinalized(id, {planUrl, enPlanUrl}) 把本卡换成结果卡 + 预览卡
//
// detail（深度模式 Task 10）：对话块携带的 detail（实时 result 事件 / 刷新重放接口重建），
// generation_mode === "deep" 时标题旁挂「深度思考」徽章。
import { useCallback, useEffect, useState } from "react";
import Icon from "./Icon";

function dirOf(url) {
  const m = /^\/t\/([^/]+)\//.exec(url || "");
  return m ? m[1] : "";
}

export default function ReviewCard({ id, reviewUrl, onFinalized, detail }) {
  const d = detail || {};
  const [loaded, setLoaded] = useState(false);
  const [note, setNote] = useState("");
  const [isErr, setIsErr] = useState(false);
  const [nonce, setNonce] = useState(0); // 变化即重载 iframe（提交修订后拉新版本）
  // 初稿区折叠（2026-12-26 用户需求）：横幅右端钮控制 iframe 滑动区显隐；
  // display:none 折叠保留 iframe DOM——不重载、草稿与滚动位置均不丢。
  const [folded, setFolded] = useState(false);
  const dir = dirOf(reviewUrl);
  // 内嵌形态（2026-12-26 用户要求）：初稿评审页同为正式模板渲染（含页尾免责区），
  // iframe 以 ?embed=1 加载隐藏页尾（评审页文件已带 embed 检测逻辑）；与终稿
  // 预览卡同款口径。nonce 重载走 key 变化，src 不变、隐藏状态保持。
  const embedSrc = reviewUrl
    ? reviewUrl + (reviewUrl.includes("?") ? "&" : "?") + "embed=1"
    : reviewUrl;

  // 滚动接力（2026-12-25 首版 → 同日移除）：自研 postMessage 接力与 Chromium 原生
  // 「iframe → 父文档」滚动链叠加，造成双倍滚动跳变。移除后纯用原生链（跟手+惯性）。

  useEffect(() => {
    setLoaded(false);
  }, [nonce]);

  const onMsg = useCallback(
    (e) => {
      if (e.origin !== window.location.origin) return;
      const d = e.data || {};
      if (!d.type || (d.dir && d.dir !== dir)) return;
      if (d.type === "rv-ready") {
        setLoaded(true);
        setIsErr(false);
        setNote("在下方评审页逐项调整：改完点「提交修订」再出下一版；满意后点「最终定版」生成中英正式页。");
      } else if (d.type === "rv-submitted") {
        setIsErr(false);
        setNote("正在重新生成方案…（模型正在按你的意见修改行程）");
        setNonce((n) => n + 1);
      } else if (d.type === "rv-finalized") {
        setIsErr(false);
        setNote("已定版，正在生成中英正式页…");
        // 2026-12-26 修：透传定版响应携带的最新行程数据（detail/summary）——
        // 修订改过时间/预算后，结果卡不能再复用评审卡上的首次规划旧快照
        if (onFinalized) onFinalized(id, { planUrl: d.planUrl, enPlanUrl: d.enPlanUrl,
                                           detail: d.detail || null, summary: d.summary || "" });
      } else if (d.type === "rv-error") {
        setIsErr(true);
        setNote(d.message || "操作失败，请重试");
      }
    },
    [dir, id, onFinalized]
  );

  useEffect(() => {
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, [onMsg]);

  return (
    <div className="card review-card">
      <div className="review-head">
        <span className="review-title">
          <Icon name="pencil" size={15} />
          行程初稿 · 请评审
          {/* 深度产物徽章（深度模式 Task 10）：紧随标题文字、折叠钮之前；
              .review-title 本身 inline-flex + gap，徽章作为其末项即可对齐 */}
          {d.generation_mode === "deep" && <span className="deep-badge">深度思考</span>}
        </span>
        <button
          type="button"
          className="fold-btn"
          title={folded ? "展开初稿" : "折叠初稿"}
          aria-expanded={!folded}
          onClick={() => setFolded((f) => !f)}
        >
          {/* 箭头指示点击后内容去向（Ant/MUI 折叠惯例）：展开态∧=收上去、折叠态∨=放下来 */}
          <Icon name="chevronDown" size={15} className={folded ? "" : "flip"} />
        </button>
        {/* 「新窗口打开」已移除（2026-12-25 用户口径）：初稿只在对话评审流里看，
            不提供独立新标签入口（评审页内返回管家按钮此前已禁用）。 */}
      </div>
      {note && (
        <div className={"review-note" + (isErr ? " err" : "")}>
          {isErr && <Icon name="alert" size={14} />}
          {note}
        </div>
      )}
      <div className={"review-body" + (folded ? " folded" : "")}>
        {!loaded && <div className="review-loading">评审页加载中…</div>}
        {folded && (
          <button
            type="button"
            className="fold-catch"
            title="展开初稿"
            onClick={() => setFolded(false)}
          />
        )}
        <iframe
          key={nonce}
          src={embedSrc}
          title="行程评审"
          onLoad={() => setLoaded(true)}
          style={{
            width: "100%",
            height: "760px",
            border: 0,
            background: "#fff",
            position: "relative",
            zIndex: 1,
            display: "block",
          }}
        />
      </div>
    </div>
  );
}

// 行程预览 iframe 卡（shimmer 骨架 → iframe onload 后隐藏 loading）。
// 锚定旧页 index.html renderPreviewCard（870-897）与 .preview-* 样式。
// Task 10：顶部工具条新增「中文 / English」页内切换钮——iframe src 按 lang 在
// plan.html 与 plan-en.html 之间切换；无英文产物（enUrl 为空）时 English 钮禁用
// （不产生 404 的 iframe）。
// 2026-12-22：「新窗口打开」也要跟随当前语言——原先写死 href={planUrl}，英文态下
// 新窗口打开的却是中文页（与语料 H3「打开当前语言版本」不符）。改用 src 同源口径。
import { useEffect, useState } from "react";
import Icon from "./Icon";
import CopyActions from "./CopyActions";

export default function PreviewCard({ planUrl, enUrl, lang = "zh", onLangChange, detail }) {
  const [loaded, setLoaded] = useState(false);
  // 详情区折叠（2026-12-26 用户需求）：横幅右端钮控制 iframe 滑动区显隐；
  // display:none 折叠保留 iframe DOM——不重载、语言选择与加载态均不丢。
  const [folded, setFolded] = useState(false);
  // 英文版可用性（2026-12-26 修）：定版视图的 enUrl 是内存快照，个别定版轮次会
  // 丢失（postMessage 未带上）→ English 钮被误禁用、点了不变蓝。快照无值时改为
  // 运行时探测 /t/{dir}/plan-en.html（与行程页内语言 Tab 同思路）自愈；
  // 快照明确有值则直接可用、跳过探测。
  const [enProbed, setEnProbed] = useState(null); // null=探测中
  const dirMatch = /^\/t\/([^/]+)/.exec(planUrl || "");
  const derivedEnUrl = dirMatch ? `/t/${dirMatch[1]}/plan-en.html` : null;
  useEffect(() => {
    const m = /^\/t\/([^/]+)/.exec(planUrl || "");
    if (!m) {
      setEnProbed(false);
      return undefined;
    }
    let dead = false;
    fetch(`/t/${m[1]}/plan-en.html`)
      .then((r) => {
        if (!dead) setEnProbed(r.ok);
      })
      .catch(() => {
        if (!dead) setEnProbed(false);
      });
    return () => {
      dead = true;
    };
  }, [planUrl]);
  const enAvailable = enUrl != null ? !!enUrl : enProbed === true;
  const activeLang = lang === "en" && enAvailable ? "en" : "zh";
  // 探测自愈路径（快照 enUrl 丢失但磁盘有英文页）：src 用派生地址，不能用空 enUrl
  const rawSrc = activeLang === "en" ? enUrl || derivedEnUrl : planUrl;
  // 内嵌形态（2026-12-26 用户要求）：预览 iframe 以 ?embed=1 加载，行程页隐藏页尾
  // 免责声明区（对话里信息重复且很占空间）；「新窗口打开」保持原地址，独立浏览
  // 正式页时页尾完整保留。
  const embedSrc = rawSrc ? rawSrc + (rawSrc.includes("?") ? "&" : "?") + "embed=1" : rawSrc;

  // 滚动接力（2026-12-25 首版 → 同日移除）：自研 postMessage 接力与 Chromium 原生
  // 「iframe → 父文档」滚动链叠加，造成双倍滚动跳变。移除后纯用原生链（跟手+惯性）。

  // 语言切换导致 iframe 重载 → 复位 loading 骨架。
  useEffect(() => {
    setLoaded(false);
  }, [embedSrc]);

  return (
    <div className="card preview-card">
      <div className="preview-head">
        <span className="preview-title">
          <Icon name="clipboard" size={15} />
          行程详情
        </span>
        <div className="preview-lang">
          <button
            type="button"
            className={"lang-btn" + (activeLang === "zh" ? " active" : "")}
            onClick={() => onLangChange && onLangChange("zh")}
          >
            中文
          </button>
          <button
            type="button"
            className={"lang-btn" + (activeLang === "en" ? " active" : "")}
            disabled={!enAvailable}
            title={enAvailable ? "" : "暂无英文版"}
            onClick={() => onLangChange && onLangChange("en")}
          >
            English
          </button>
        </div>
        <div className="preview-tools">
          {/* 2026-12-26 用户调整：折叠钮在开新页面左边，两钮右对齐；中英钮组单独居中（见 CSS grid 三列） */}
          <button
            type="button"
            className="fold-btn"
            title={folded ? "展开详情" : "折叠详情"}
            aria-expanded={!folded}
            onClick={() => setFolded((f) => !f)}
          >
            {/* 箭头指示点击后内容去向（Ant/MUI 折叠惯例）：展开态∧=收上去、折叠态∨=放下来 */}
            <Icon name="chevronDown" size={15} className={folded ? "" : "flip"} />
          </button>
          {/* rel="opener"（2026-12-25）：Chrome 88+ 对 target=_blank 隐式 noopener，
              行程页「返回管家」按钮依赖 opener 检测；目标为同源行程页，无劫持风险。 */}
          <a className="preview-open" href={rawSrc} target="_blank" rel="opener">
            <Icon name="external" size={13} />
            <span className="preview-open-text">新窗口打开</span>
          </a>
        </div>
      </div>
      <div className={"preview-body" + (folded ? " folded" : "")}>
        {!loaded && <div className="preview-loading">预览加载中…</div>}
        {folded && (
          <button
            type="button"
            className="fold-catch"
            title="展开详情"
            onClick={() => setFolded(false)}
          />
        )}
        <iframe
          src={embedSrc}
          title="行程详情"
          loading="lazy"
          onLoad={() => setLoaded(true)}
          style={{
            width: "100%",
            height: "600px",
            border: 0,
            // 底部有复制区时直角衔接，由 footer 收圆角；无 footer 保持卡片圆角
            borderRadius: detail ? 0 : "0 0 14px 14px",
            background: "#fff",
            position: "relative",
            zIndex: 1,
            display: "block",
          }}
        />
      </div>
      {/* 底部双主钮（2026-12-26 用户口径）：与结果卡同款「打开完整行程页 / English
          Version」——看完/复制完行程后直接打开完整页，不必滚回上方结果卡。
          enUrl 缺失（无英文产物）时隐藏 English 钮，与结果卡口径一致。 */}
      {planUrl && (
        <div className="preview-openrow">
          <a className="btn-primary" href={planUrl} target="_blank" rel="opener">
            打开完整行程页
            <Icon name="external" size={14} />
          </a>
          {enUrl && (
            <a className="btn-primary btn-primary-blue" href={enUrl} target="_blank" rel="opener">
              English Version
              <Icon name="external" size={14} />
            </a>
          )}
        </div>
      )}
      {/* 定稿组末尾的复制动作（2026-12-25）：detail 存在且非空（已定版路径）才渲染；
          空对象（如重放→定版但 detail 缺失）不渲染，避免复制出空文本还提示已复制。 */}
      {detail && Object.keys(detail).length > 0 && (
        <div className="preview-copy">
          <CopyActions planUrl={planUrl} enUrl={enUrl || null} detail={detail} />
        </div>
      )}
    </div>
  );
}

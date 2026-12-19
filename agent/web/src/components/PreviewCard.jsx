// 行程预览 iframe 卡（shimmer 骨架 → iframe onload 后隐藏 loading）。
// 锚定旧页 index.html renderPreviewCard（870-897）与 .preview-* 样式。
// Task 10：顶部工具条新增「中文 / English」页内切换钮——iframe src 按 lang 在
// plan.html 与 plan-en.html 之间切换；无英文产物（enUrl 为空）时 English 钮禁用
// （不产生 404 的 iframe）。
import { useEffect, useState } from "react";

export default function PreviewCard({ planUrl, enUrl, lang = "zh", onLangChange }) {
  const [loaded, setLoaded] = useState(false);
  const enAvailable = !!enUrl;
  const activeLang = lang === "en" && enAvailable ? "en" : "zh";
  const src = activeLang === "en" ? enUrl : planUrl;

  // 语言切换导致 iframe 重载 → 复位 loading 骨架。
  useEffect(() => {
    setLoaded(false);
  }, [src]);

  return (
    <div className="card preview-card">
      <div className="preview-head">
        <span className="preview-title">📋 行程预览</span>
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
        <a className="preview-open" href={planUrl} target="_blank" rel="noopener">
          ⧉ 新窗口打开
        </a>
      </div>
      <div className="preview-body">
        {!loaded && <div className="preview-loading">预览加载中…</div>}
        <iframe
          src={src}
          title="行程预览"
          loading="lazy"
          onLoad={() => setLoaded(true)}
          style={{
            width: "100%",
            height: "600px",
            border: 0,
            borderRadius: "0 0 14px 14px",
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

// 行程预览 iframe 卡（shimmer 骨架 → iframe onload 后隐藏 loading）。
// 锚定旧页 index.html renderPreviewCard（870-897）与 .preview-* 样式。
import { useState } from "react";

export default function PreviewCard({ planUrl }) {
  const [loaded, setLoaded] = useState(false);
  return (
    <div className="card preview-card">
      <div className="preview-head">
        <span className="preview-title">📋 行程预览</span>
        <a className="preview-open" href={planUrl} target="_blank" rel="noopener">
          ⧉ 新窗口打开
        </a>
      </div>
      <div className="preview-body">
        {!loaded && <div className="preview-loading">预览加载中…</div>}
        <iframe
          src={planUrl}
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

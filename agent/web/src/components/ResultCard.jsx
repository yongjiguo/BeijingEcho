// 结果摘要卡：日期/行程/出行/总预算/人均/天气 六字段 + 备注 + 操作按钮组。
// 锚定旧页 index.html renderResult（799-868）与 fmtMoney/copyMdContent（646-648/899-916）。
function fmtMoney(v) {
  return typeof v === "number" ? "¥" + v.toLocaleString("zh-CN") : String(v);
}

// 复制文字版：抓取 /t/{dir}/plan.md 全文 → 剪贴板；不支持时降级 window.prompt。
async function copyMdContent(planUrl) {
  const mdUrl = location.origin + planUrl.replace(/\/$/, "") + "/plan.md";
  try {
    const resp = await fetch(mdUrl);
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const md = await resp.text();
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(md);
      window.alert("文字版已复制，可直接粘贴到微信");
    } else {
      window.prompt("请手动复制文字版（全选）：", md);
    }
  } catch (err) {
    window.prompt("文字版获取失败，可打开此链接手动复制：", mdUrl);
  }
}

export default function ResultCard({ planUrl, summary, detail }) {
  const d = detail || {};
  const items = [];
  if (d.date_range) items.push(["📅 日期", d.date_range]);
  if (d.days != null) items.push(["📆 行程", d.days + " 天"]);
  if (d.travelers) items.push(["👥 出行", d.travelers]);
  if (d.total != null) items.push(["💰 总预算", fmtMoney(d.total)]);
  if (d.per_person != null) items.push(["👤 人均", fmtMoney(d.per_person)]);
  if (d.weather_summary) items.push(["🌤️ 天气", d.weather_summary]);

  const showFallback = !d.title && items.length === 0;

  return (
    <div className="card result-card">
      <div className="result-banner">✅ 行程规划完成</div>
      <div className="result-body">
        {d.title && <div className="result-title">{d.title}</div>}
        {items.length > 0 && (
          <div className="result-grid">
            {items.map(([label, value], i) => (
              <div key={i} className="r-item">
                <span>{label}</span>
                <b>{value}</b>
              </div>
            ))}
          </div>
        )}
        {d.budget_reliability_note && (
          <div className="r-note">{"ℹ️ " + d.budget_reliability_note}</div>
        )}
        {showFallback && <div className="r-note">{summary || ""}</div>}
        <div className="result-actions">
          <a className="btn-primary" href={planUrl} target="_blank" rel="noopener">
            打开完整行程页 →
          </a>
          <button className="btn-secondary" onClick={() => copyMdContent(planUrl)}>
            复制文字版
          </button>
          {d.en_plan_url && (
            <a className="btn-secondary" href={d.en_plan_url} target="_blank" rel="noopener">
              English Version
            </a>
          )}
        </div>
      </div>
    </div>
  );
}

// 结果摘要卡：日期/行程/出行/总预算/人均/天气 六字段 + 备注 + 操作按钮组 + usage。
// 锚定旧页 index.html renderResult（799-868）与 fmtMoney/copyMdContent（646-648/899-916）。
// Step 3 增强：新增「复制摘要」（六字段文本，区别于全量 plan.md）+ 日期/人均强化 + usage 低调展示。
import { useState } from "react";

function fmtMoney(v) {
  return typeof v === "number" ? "¥" + v.toLocaleString("zh-CN") : String(v);
}

// usage {prompt_tokens, completion_tokens, total_tokens} → 低调单行文案；无值返回 ""。
function fmtUsage(u) {
  if (!u || u.total_tokens == null) return "";
  const n = (v) => (typeof v === "number" ? v.toLocaleString("zh-CN") : v);
  return `本次消耗 token：${n(u.total_tokens)}（输入 ${n(u.prompt_tokens)} / 输出 ${n(u.completion_tokens)}）`;
}

// 复制摘要：把摘要卡六字段（+标题）拼成可读纯文本。
function summaryText(d) {
  const lines = [];
  if (d.title) lines.push(d.title);
  const pairs = [
    ["出发日期", d.date_range],
    ["行程", d.days != null ? d.days + " 天" : null],
    ["出行", d.travelers],
    ["总预算", d.total != null ? fmtMoney(d.total) : null],
    ["人均", d.per_person != null ? fmtMoney(d.per_person) : null],
    ["天气", d.weather_summary],
  ];
  for (const [label, value] of pairs) {
    if (value != null && value !== "") lines.push(label + "：" + value);
  }
  return lines.join("\n");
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

// 复制摘要文本 → 剪贴板；不支持时降级 window.prompt。成功回调 setCopied 反馈。
async function copySummary(text, setCopied) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
      return;
    } catch (err) {
      // 权限被拒等 → 降级 prompt
    }
  }
  window.prompt("请手动复制摘要（全选）：", text);
}

export default function ResultCard({ planUrl, summary, detail, onShowEnglish }) {
  const [copied, setCopied] = useState(false);
  const d = detail || {};
  // hl=true 的字段（出发日期 / 人均）加高亮样式，确保清晰可辨。
  const items = [];
  if (d.date_range) items.push(["📅 出发日期", d.date_range, true]);
  if (d.days != null) items.push(["📆 行程", d.days + " 天", false]);
  if (d.travelers) items.push(["👥 出行", d.travelers, false]);
  if (d.total != null) items.push(["💰 总预算", fmtMoney(d.total), false]);
  if (d.per_person != null) items.push(["👤 人均", fmtMoney(d.per_person), true]);
  if (d.weather_summary) items.push(["🌤️ 天气", d.weather_summary, false]);

  const showFallback = !d.title && items.length === 0;
  const usageText = fmtUsage(d.usage);

  return (
    <div className="card result-card">
      <div className="result-banner">✅ 行程规划完成</div>
      <div className="result-body">
        {d.title && <div className="result-title">{d.title}</div>}
        {items.length > 0 && (
          <div className="result-grid">
            {items.map(([label, value, hl], i) => (
              <div key={i} className={"r-item" + (hl ? " hl" : "")}>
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
          <button
            className="btn-secondary"
            onClick={() => copySummary(summaryText(d), setCopied)}
          >
            {copied ? "已复制 ✓" : "复制摘要"}
          </button>
          {d.en_plan_url && (
            <button
              className="btn-secondary"
              onClick={() => onShowEnglish && onShowEnglish()}
            >
              English Version
            </button>
          )}
        </div>
        {usageText && <div className="usage-note">{usageText}</div>}
      </div>
    </div>
  );
}

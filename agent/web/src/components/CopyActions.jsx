// 复制动作组（2026-12-25 抽共享）：「复制文字版 中文/EN」+「复制摘要 中文/EN」两个
// btn-pair。结果卡（result-actions 行内）与预览卡底部（定稿组末尾）共用同一份逻辑。
// - 中文文字版 = plan.md 全文；中文摘要 = 客户端六字段 + 每天一行主题（detail.day_themes）
// - 英文文字版 = plan-en.md 全文；英文摘要 = plan-en.md 头部（标题+Overview+Weather）
//   + 每日天标题（### 行），截取自 markdown，与中文口径对齐（都含每天行程）
// - enUrl 缺失（无英文产物）→ EN 半钮禁用；复制成功在对应半钮显示「已复制 ✓」
import { useState } from "react";

// 摘要文本：六字段 + 每天行程（含每个步骤：时间+名称+时长；交通/备注细节在文字版全文）。
function summaryText(detail) {
  const d = detail || {};
  const fmtMoney = (v) =>
    typeof v === "number" ? "¥" + v.toLocaleString("zh-CN") : String(v);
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
  if (Array.isArray(d.daily_steps) && d.daily_steps.length) {
    lines.push("", "【每天行程】");
    for (const blk of d.daily_steps) {
      lines.push(blk.label);
      for (const step of blk.steps || []) lines.push("- " + step);
    }
  }
  return lines.join("\n");
}

// 复制文字版：抓取给定 markdown URL（plan.md / plan-en.md）全文 → 剪贴板；
// 不支持/失败时降级 window.prompt（给链接手动取）。返回是否写入成功。
async function copyMdContent(mdUrl) {
  try {
    const resp = await fetch(mdUrl);
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const md = await resp.text();
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(md);
      return true;
    }
    window.prompt("请手动复制文字版（全选）：", md);
  } catch (err) {
    window.prompt("文字版获取失败，可打开此链接手动复制：", mdUrl);
  }
  return false;
}

// 复制摘要文本 → 剪贴板；不支持时降级 window.prompt。返回是否写入成功。
async function copySummary(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (err) {
      // 权限被拒等 → 降级 prompt
    }
  }
  window.prompt("请手动复制摘要（全选）：", text);
  return false;
}

// 英文摘要：plan-en.md 头部（标题 + Overview + Weather）+ 每日行程整段（### 天标题
// + 每个活动步骤行），不含交通/备注以外的删减——步骤齐全，住宿/预算/贴士仍在全文。
async function copyEnSummary(mdUrl) {
  try {
    const resp = await fetch(mdUrl);
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const full = await resp.text();
    const m = full.match(/^## Daily Itinerary[^\n]*$/m);
    let text;
    if (m) {
      const after = full.slice(m.index + m[0].length);
      const nextRel = after.search(/^## /m);
      const daily = m[0] + (nextRel === -1 ? after : after.slice(0, nextRel));
      text = [full.slice(0, m.index).trim(), "", daily.trim()].join("\n");
    } else {
      text = full.split(/\n### /)[0].trim();
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
    window.prompt("请手动复制英文摘要（全选）：", text);
  } catch (err) {
    window.prompt("英文摘要获取失败，可打开此链接手动复制：", mdUrl);
  }
  return false;
}

export default function CopyActions({ planUrl, enUrl, detail }) {
  // copiedKey 记录哪个半钮刚复制成功（md-zh / md-en / sum-zh / sum-en），1.6s 后复位
  const [copiedKey, setCopiedKey] = useState(null);
  const mark = (key) => {
    setCopiedKey(key);
    setTimeout(() => setCopiedKey(null), 1600);
  };
  const enMd = enUrl ? enUrl.replace(/plan-en\.html$/, "plan-en.md") : null;
  const zhMd = planUrl.replace(/\/$/, "") + "/plan.md";
  return (
    <>
      {/* 复制文字版：中英两个半钮各占 1/2；EN 半钮文案与反馈用英文（2026-12-25）；EN 无产物时禁用 */}
      <span className="btn-pair">
        <button
          type="button"
          className="btn-secondary btn-half"
          onClick={async () => { if (await copyMdContent(zhMd)) mark("md-zh"); }}
        >
          {copiedKey === "md-zh" ? "已复制 ✓" : "复制文字版 中文"}
        </button>
        <button
          type="button"
          className="btn-secondary btn-half"
          disabled={!enMd}
          title={enMd ? "" : "暂无英文版"}
          onClick={async () => { if (await copyMdContent(enMd)) mark("md-en"); }}
        >
          {copiedKey === "md-en" ? "Copied ✓" : "Copy text · EN"}
        </button>
      </span>
      {/* 复制摘要：中英两个半钮各占 1/2；均含每天一行行程；EN 半钮英文文案 */}
      <span className="btn-pair">
        <button
          type="button"
          className="btn-secondary btn-half"
          onClick={async () => { if (await copySummary(summaryText(detail))) mark("sum-zh"); }}
        >
          {copiedKey === "sum-zh" ? "已复制 ✓" : "复制摘要 中文"}
        </button>
        <button
          type="button"
          className="btn-secondary btn-half"
          disabled={!enMd}
          title={enMd ? "" : "暂无英文版"}
          onClick={async () => { if (await copyEnSummary(enMd)) mark("sum-en"); }}
        >
          {copiedKey === "sum-en" ? "Copied ✓" : "Copy summary · EN"}
        </button>
      </span>
    </>
  );
}

// 结果摘要卡：日期/行程/出行/总预算/人均/天气 六字段 + 备注 + 操作按钮组 + usage。
// 锚定旧页 index.html renderResult（799-868）与 fmtMoney/copyMdContent（646-648/899-916）。
// Step 3 增强：新增「复制摘要」（六字段文本，区别于全量 plan.md）+ 日期/人均强化 + usage 低调展示。
// 2026-12-25：复制动作四钮抽到 CopyActions 共享（结果卡与预览卡底部同一份逻辑），
// 顺序：打开完整行程页 → English Version → 复制文字版 中文/EN → 复制摘要 中文/EN。
import { useEffect, useState } from "react";
import Icon from "./Icon";
import CopyActions from "./CopyActions";

function fmtMoney(v) {
  return typeof v === "number" ? "¥" + v.toLocaleString("zh-CN") : String(v);
}

// usage {prompt_tokens, completion_tokens, total_tokens} → 低调单行文案；无值返回 ""。
function fmtUsage(u) {
  if (!u || u.total_tokens == null) return "";
  const n = (v) => (typeof v === "number" ? v.toLocaleString("zh-CN") : v);
  return `本次消耗 token：${n(u.total_tokens)}（输入 ${n(u.prompt_tokens)} / 输出 ${n(u.completion_tokens)}）`;
}

// 2026-12-25（第二轮）：English Version 改为 <a> 新标签直接打开英文页
// （不再页内切换预览语言），蓝色填充与橙色「打开完整行程页」并列为终稿双主钮。
export default function ResultCard({ planUrl, summary, detail }) {
  const d = detail || {};
  // 英文版链接兜底（2026-12-26 修）：定版视图的 detail.en_plan_url 是内存快照，
  // 个别定版轮次 postMessage 未带上 → 「English Version」钮消失/中英钮禁用。
  // 快照缺失时运行时探测 /t/{dir}/plan-en.html，磁盘有才显示（避免 404 链接）。
  const [enExists, setEnExists] = useState(null); // null=探测中
  const dirMatch = /^\/t\/([^/]+)/.exec(planUrl || "");
  const derivedEn = dirMatch ? `/t/${dirMatch[1]}/plan-en.html` : "";
  useEffect(() => {
    if (d.en_plan_url || !derivedEn) return undefined;
    let dead = false;
    fetch(derivedEn)
      .then((r) => {
        if (!dead) setEnExists(r.ok);
      })
      .catch(() => {
        if (!dead) setEnExists(false);
      });
    return () => {
      dead = true;
    };
  }, [derivedEn, d.en_plan_url]);
  const enHref = d.en_plan_url || (enExists ? derivedEn : "");
  // hl=true 的字段（出发日期 / 人均）加高亮样式，确保清晰可辨。
  const items = [];
  if (d.date_range) items.push(["calendar", "出发日期", d.date_range, true]);
  if (d.days != null) items.push(["calendar", "行程", d.days + " 天", false]);
  if (d.travelers) items.push(["users", "出行", d.travelers, false]);
  if (d.total != null) items.push(["wallet", "总预算", fmtMoney(d.total), false]);
  if (d.per_person != null) items.push(["user", "人均", fmtMoney(d.per_person), true]);
  if (d.weather_summary) items.push(["cloudSun", "天气", d.weather_summary, false]);

  const showFallback = !d.title && items.length === 0;
  const usageText = fmtUsage(d.usage);

  return (
    <div className="card result-card">
      <div className="result-banner">
        <Icon name="check" size={15} />
        行程规划完成，下滑浏览行程详情
        {/* 深度产物徽章（深度模式 Task 10）：后端 detail.generation_mode === "deep"
            时标记本稿由深度生成（更全面、含数据可靠度声明）。 */}
        {d.generation_mode === "deep" && <span className="deep-badge">深度思考</span>}
      </div>
      <div className="result-body">
        {d.title && <div className="result-title">{d.title}</div>}
        {items.length > 0 && (
          <div className="result-grid">
            {items.map(([icon, label, value, hl], i) => (
              <div key={i} className={"r-item" + (hl ? " hl" : "")}>
                <span className="r-label"><Icon name={icon} size={14} />{label}</span>
                <b>{value}</b>
              </div>
            ))}
          </div>
        )}
        {d.budget_reliability_note && (
          <div className="r-note">
            <Icon name="info" size={13} />
            {" " + d.budget_reliability_note}
          </div>
        )}
        {showFallback && <div className="r-note">{summary || ""}</div>}
        <div className="result-actions">
          {/* rel="opener"（2026-12-25）：Chrome 88+ 对 target=_blank 隐式 noopener，
              行程页「返回管家」按钮依赖 opener 检测；目标为同源行程页，无劫持风险。 */}
          <a className="btn-primary" href={planUrl} target="_blank" rel="opener">
            打开完整行程页
            <Icon name="external" size={14} />
          </a>
          {enHref && (
            <a
              className="btn-primary btn-primary-blue"
              href={enHref}
              target="_blank"
              rel="opener"
            >
              English Version
              <Icon name="external" size={14} />
            </a>
          )}
          <CopyActions
            planUrl={planUrl}
            enUrl={enHref}
            detail={d}
          />
        </div>
        {usageText && <div className="usage-note">{usageText}</div>}
      </div>
    </div>
  );
}

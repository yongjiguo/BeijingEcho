// 「开始规划」CTA 卡：要素齐（missing=[]）且未自动开工时显示。
//
// 两阶段（2026-12-24 用户口径）：
//   阶段一：只显示「文字摘要」——点了先让模型写一段文字行程方案（POST /api/summary），
//           摘要在对话里给出；
//   阶段二：摘要出完后，本卡换成「生成行程页面初稿」+「深度生成初稿」双钮，并一直
//           保留，直到用户点其中之一为止。
// 之所以把开工按钮后置：用户要先看文字方案确认方向，再决定是否生成正式行程页。
//
// 深度生成（深度模式 Task 10）：阶段二右侧次钮「🧠 深度生成初稿」走 depth="deep"
// （更全面、约 1-2 分钟）；主钮行为不变。两钮共享 started 状态——点任一钮后同时禁用。
//
// 主题色卡（2026-12-28 模板可选）：深度钮上方一排五主题选择，默认「经典原版」；
// 仅随深度请求携带（theme），标准模式后端锁 classic 不受影响。
import { useState } from "react";
import Icon from "./Icon";

const THEME_OPTIONS = [
  { value: "classic", name: "经典原版", color: "#64748B" },
  { value: "imperial", name: "皇城红", color: "#B91C1C" },
  { value: "seaside", name: "海滨", color: "#0EA5E9" },
  { value: "highland", name: "山地高原", color: "#059669" },
  { value: "snow", name: "冰雪", color: "#60A5FA" },
];

export default function PlanCta({ onStart, onSummary, summaryDone, summarizing }) {
  const [started, setStarted] = useState(false);
  const [theme, setTheme] = useState("classic");

  if (!summaryDone) {
    return (
      <div className="card cta-card" id="plan-cta">
        <div className="cta-row">
          <button
            className="cta-summary-btn"
            disabled={!!summarizing}
            onClick={() => {
              if (!summarizing && onSummary) onSummary();
            }}
          >
            {summarizing ? (
              <>
                正在生成摘要
                {/* 五点波浪（2026-12-26 用户需求）：生成中的过程感，复用
                    summary-dot 波形（styles.css），金底上白色圆点依次起跳 */}
                <span className="btn-dots" aria-hidden="true">
                  <i /><i /><i /><i /><i />
                </span>
              </>
            ) : (
              <>
                <Icon name="sparkles" size={16} />
                生成文字摘要
              </>
            )}
          </button>
          {/* 右侧提示（2026-12-26 用户口径）：金按钮出现≠对话结束——已收集的要素
              仍可继续对话修改，改完摘要再生成也来得及（与阶段二提示同款式）。 */}
          <span className="cta-hint">
            您仍可以通过和我对话修改目前已收集的行程信息和要素
          </span>
        </div>
      </div>
    );
  }

  const disabled = started || !!summarizing;

  return (
    <div className="card cta-card" id="plan-cta">
      {/* 主题色卡（2026-12-28 模板可选）：仅作用于深度生成；标准模式恒为经典原版 */}
      <div className="theme-picker" role="radiogroup" aria-label="深度生成页面主题">
        <span className="theme-picker-label">深度主题</span>
        {THEME_OPTIONS.map((t) => (
          <button
            key={t.value}
            type="button"
            role="radio"
            aria-checked={theme === t.value}
            className={"theme-chip" + (theme === t.value ? " selected" : "")}
            disabled={disabled}
            onClick={() => setTheme(t.value)}
          >
            <span className="theme-dot" style={{ background: t.color }} />
            {t.name}
          </button>
        ))}
      </div>
      <div className="cta-row">
        {/* 双钮同组等高（.cta-btns 内 align-items:stretch）：次钮两行文案自然更高，
            主钮随之拉伸对齐；窄屏放不下时组内换行、不断版。 */}
        <div className="cta-btns">
          <button
            className="cta-start-btn"
            disabled={disabled}
            onClick={() => {
              setStarted(true);
              onStart();
            }}
          >
            <Icon name="sparkles" size={16} />
            生成行程页面初稿
          </button>
          <button
            type="button"
            className="cta-deep-btn"
            disabled={disabled}
            onClick={() => {
              setStarted(true);
              onStart("deep", theme);
            }}
          >
            🧠 深度生成初稿
            <span className="cta-deep-sub">更全面，约 1-2 分钟</span>
          </button>
        </div>
        {/* 右侧提示（2026-12-26 用户口径）：告知可不经按钮、直接在下方输入框
            对话修改摘要——对话是持续修改的主通道，按钮只是一键开工的捷径。 */}
        <span className="cta-hint">
          也可以在下方输入框直接对话，继续修改这份文字摘要
        </span>
      </div>
    </div>
  );
}

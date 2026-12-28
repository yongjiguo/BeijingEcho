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
// 主题（2026-12-28 用户口径）：手动色卡已移除，深度模式主题走自动规则——LLM 按目的
// 地特征自选（皇城古都→imperial 等）+ THEME_HINTS 北京机械兜底 + 渲染层 classic 兜底；
// 后端 theme 参数保留（无 UI 携带即 None=自动）。标准模式恒为 classic 原版。
import { useState } from "react";
import Icon from "./Icon";

export default function PlanCta({ onStart, onSummary, summaryDone, summarizing, role }) {
  const [started, setStarted] = useState(false);
  const isGuest = role === "guest"; // 游客：深度钮置灰（后端强校验兜底）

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
            disabled={disabled || isGuest}
            title={isGuest ? "深度思考模式需注册后使用" : undefined}
            onClick={() => {
              if (isGuest) return;
              setStarted(true);
              onStart("deep");
            }}
          >
            🧠 深度生成初稿
            <span className="cta-deep-sub">
              {isGuest ? "注册解锁深度模式" : "更全面 · 约 1-2 分钟"}
            </span>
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

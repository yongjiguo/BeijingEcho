// 「开始规划」CTA 卡：要素齐（missing=[]）且未自动开工时显示。
//
// 两阶段（2026-12-24 用户口径）：
//   阶段一：只显示「文字摘要」——点了先让模型写一段文字行程方案（POST /api/summary），
//           摘要在对话里给出；
//   阶段二：摘要出完后，本卡换成「开始规划」，并一直保留，直到用户点它为止。
// 之所以把开工按钮后置：用户要先看文字方案确认方向，再决定是否生成正式行程页。
import { useState } from "react";
import Icon from "./Icon";

export default function PlanCta({ onStart, onSummary, summaryDone, summarizing }) {
  const [started, setStarted] = useState(false);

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

  return (
    <div className="card cta-card" id="plan-cta">
      <div className="cta-row">
        <button
          className="cta-start-btn"
          disabled={started || !!summarizing}
          onClick={() => {
            setStarted(true);
            onStart();
          }}
        >
          <Icon name="sparkles" size={16} />
          生成行程页面初稿
        </button>
        {/* 右侧提示（2026-12-26 用户口径）：告知可不经按钮、直接在下方输入框
            对话修改摘要——对话是持续修改的主通道，按钮只是一键开工的捷径。 */}
        <span className="cta-hint">
          也可以在下方输入框直接对话，继续修改这份文字摘要
        </span>
      </div>
    </div>
  );
}

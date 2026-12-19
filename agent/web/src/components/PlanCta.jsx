// 「🚀 开始规划」CTA 卡：要素齐（missing=[]）且未自动开工时显示，点击起规划。
// 锚定旧页 index.html showPlanCta（918-930）。
import { useState } from "react";

export default function PlanCta({ onStart }) {
  const [disabled, setDisabled] = useState(false);
  return (
    <div className="card cta-card" id="plan-cta">
      <button
        disabled={disabled}
        onClick={() => {
          setDisabled(true);
          onStart();
        }}
      >
        🚀 开始规划
      </button>
    </div>
  );
}

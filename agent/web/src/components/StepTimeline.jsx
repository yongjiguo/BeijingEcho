// 步骤时间线：5 步（node 中文归组 + pulse 动画）。锚定旧页 index.html
// ensureTimeline/addProgress/finishTimeline（732-797）与 NODE_NAMES（553-556）。
import Icon from "./Icon";

const NODE_NAMES = {
  plan: "总体调度",
  n1: "需求理解",
  n2: "目的地推荐",
  n3: "多源信息采集",
  n4: "智能行程编排",
  n5: "页面生成与质检",
};
// 采集/编排子步骤（node=后端 stage 前缀命名，与 timing 阶段同名；2026-12-28 深度进度细化）：
// 「美食/笔记全文/人群适配/衔接复检」为深度专属路，标签带 ·深度 徽标展示深度优势
const SUB_NAMES = {
  "collect.hotels": "酒店报价",
  "collect.flights": "机票价格",
  "collect.weather": "天气预报",
  "collect.xhs": "小红书攻略",
  "collect.food": "美食甄选 · 深度",
  "collect.xhs_detail": "笔记全文 · 深度",
  "collect.crowd": "人群适配 · 深度",
  "n4s.distill": "精选卡",
  "n4s.attempt": "行程编排",
  "n4s.link": "衔接复检 · 深度",
};
const TIMELINE_TOTAL = 5; // 规范管线 n1..n5（plan 为调度伞节点不计数）

export default function StepTimeline({ steps, current, finished }) {
  const doneCount = steps.filter((s) => s.node !== "plan").length;
  const count = finished
    ? TIMELINE_TOTAL
    : Math.min(doneCount, TIMELINE_TOTAL);
  return (
    <div className="card tl-card">
      <div className="tl-head">
        <span className="tl-title">执行进度</span>
        <span className="tl-count">{count + "/" + TIMELINE_TOTAL}</span>
      </div>
      <div className="tl-list">
        {steps.map((s, i) => {
          const active = !finished && s.node === current;
          const done = finished || s.node !== current;
          return (
            <div
              key={i}
              className={"tl-step" + (active ? " active" : "") + (done ? " done" : "")}
            >
              <span className="tl-dot">{done && <Icon name="tick" size={8} />}</span>
              <div className="tl-body">
                <div className="tl-name">{NODE_NAMES[s.node] || s.node}</div>
                <div className="tl-msg">{s.message}</div>
                {(s.subs || []).length > 0 && (
                  <div className="tl-subs">
                    {s.subs.map((sub) => {
                      // 运行中判定：「进行中」前缀（采集路）或「…」结尾（编排尝试/衔接重排
                      // 的进行中文案）；finished 时全部按已完成渲染
                      const subRun = !finished &&
                        (sub.message.startsWith("进行中") || sub.message.endsWith("…"));
                      const subFail = sub.message.startsWith("失败");
                      const subDone = !subRun && !subFail;
                      return (
                        <div
                          key={sub.node}
                          className={"tl-sub" + (subRun ? " sub-run" : "") + (subDone ? " sub-done" : "") + (subFail ? " sub-fail" : "")}
                        >
                          <span className="tl-sub-dot" />
                          <span className="tl-sub-name">{SUB_NAMES[sub.node] || sub.node}</span>
                          <span className="tl-sub-msg">{sub.message}</span>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

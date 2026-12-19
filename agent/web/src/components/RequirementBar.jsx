// 要素标签条：已识别要素（青绿 tag）+ 还差这些信息（橙色 tag）。
// 取值口径对齐既有 index.html renderState（收入九要素，出发地可选不列缺失）。

const FIELD_LABELS = {
  origin: "出发地",
  destination: "目的地",
  start_date: "出发日期",
  days: "行程天数",
  party: "出行人数",
};

function identifyChips(req) {
  const chips = [];
  if (!req) return chips;
  if (req.origin) chips.push(["🚗", "出发地 " + req.origin]);
  if (req.destination) chips.push(["📍", "目的地 " + req.destination]);
  if (req.start_date) chips.push(["📅", "日期 " + req.start_date]);
  if (req.days) chips.push(["📆", req.days + " 天"]);
  const party = [
    req.adults ? req.adults + " 大人" : "",
    req.children ? req.children + " 儿童" : "",
    req.elders ? req.elders + " 老人" : "",
  ]
    .filter(Boolean)
    .join(" + ");
  if (party) chips.push(["👥", party]);
  if (req.budget) chips.push(["💰", "预算 " + req.budget]);
  if (Array.isArray(req.preferences) && req.preferences.length) {
    chips.push(["⭐", req.preferences.join("、")]);
  }
  return chips;
}

export default function RequirementBar({ requirement, missing }) {
  const identified = identifyChips(requirement);
  const missList = Array.isArray(missing) ? missing : [];
  if (!identified.length && !missList.length) return null;

  return (
    <div className="rounded-xl border border-slate-200 bg-white px-3.5 py-3">
      {identified.length > 0 && (
        <>
          <div className="mb-1.5 text-xs text-slate-500">已识别要素</div>
          <div className="mb-2 flex flex-wrap gap-1.5">
            {identified.map(([icon, text], i) => (
              <span
                key={i}
                className="rounded-full bg-teal-50 px-2.5 py-1 text-xs text-teal-700"
              >
                {icon} {text}
              </span>
            ))}
          </div>
        </>
      )}
      {missList.length > 0 && (
        <>
          <div className="mb-1.5 text-xs text-slate-500">还差这些信息</div>
          <div className="flex flex-wrap gap-1.5">
            {missList.map((key) => (
              <span
                key={key}
                className="rounded-full bg-amber-50 px-2.5 py-1 text-xs text-amber-700"
              >
                缺 {FIELD_LABELS[key] || key}
              </span>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

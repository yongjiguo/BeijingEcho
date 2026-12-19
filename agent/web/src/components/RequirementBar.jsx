// 要素标签条：已识别要素（青绿 pill）+ 还差这些信息（橙色 pill）。
// 取值口径逐项对齐旧页 index.html renderState（650-695）与 FIELD_LABELS（558-559）。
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
  if (req.budget)
    chips.push(["💰", typeof req.budget === "number" ? "预算 ¥" + req.budget : "预算 " + req.budget]);
  if (Array.isArray(req.preferences) && req.preferences.length) {
    chips.push(["⭐", req.preferences.join("、")]);
  }
  return chips;
}

export default function RequirementBar({ requirement, missing }) {
  const identified = identifyChips(requirement);
  const missList = Array.isArray(missing) ? missing : [];

  return (
    <div className="card pill-groups">
      {identified.length > 0 && (
        <>
          <div className="pill-cap">已识别要素</div>
          <div className="pills">
            {identified.map(([icon, text], i) => (
              <span key={i} className="pill ok">
                {icon + " " + text}
              </span>
            ))}
          </div>
        </>
      )}
      {missList.length > 0 && (
        <>
          <div className="pill-cap">还差这些信息</div>
          <div className="pills">
            {missList.map((key) => (
              <span key={key} className="pill miss">
                {"缺 " + (FIELD_LABELS[key] || key)}
              </span>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

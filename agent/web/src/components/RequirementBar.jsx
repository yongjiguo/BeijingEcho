// 要素标签条：已识别要素（主色 pill）+ 还差这些信息（橙色 pill）。
// 取值口径逐项对齐旧页 index.html renderState（650-695）与 FIELD_LABELS（558-559）。
import Icon from "./Icon";

const FIELD_LABELS = {
  origin: "出发地",
  destination: "目的地",
  start_date: "出发日期",
  days: "行程天数",
  party: "出行人数",
};

// 起始日 + N 天 → 日期字符串（YYYY-MM-DD）。
// 口径：N 天含起止两天，故结束日 = 起始日 + (N - 1)，与正式页日期范围一致
// （夹具 7 天 12/19→12/25 即此算法）。用本地年月日构造，避免 new Date("2026-12-26")
// 按 UTC 解析而偏一天。
function addDays(iso, add) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || "");
  if (!m) return "";
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  d.setDate(d.getDate() + add);
  const p = (n) => (n < 10 ? "0" + n : "" + n);
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function identifyChips(req) {
  const chips = [];
  if (!req) return chips;
  // 第三项 wrap=true：长文本胶囊（2026-12-26 修）——偏好可能是十几个词的拼接串，
  // 酒店名也可能很长，全局 nowrap 会撑破卡片右缘，此类胶囊允许内部折行
  if (req.origin) chips.push(["car", "出发地 " + req.origin]);
  if (req.destination) chips.push(["mapPin", "目的地 " + req.destination]);
  if (req.start_date) {
    // 起始 + 截止两个日期都写全（2026-12-22 用户口径）；天数未知时只显示起始日
    let label = "日期 " + req.start_date;
    const days = Number(req.days);
    if (Number.isFinite(days) && days > 0) {
      const end = addDays(req.start_date, days - 1);
      if (end) label += " ~ " + end;
    }
    chips.push(["calendar", label]);
  }
  if (req.days) chips.push(["clock", req.days + " 天"]);
  const party = [
    req.adults ? req.adults + " 大人" : "",
    req.children ? req.children + " 儿童" : "",
    req.elders ? req.elders + " 老人" : "",
  ]
    .filter(Boolean)
    .join(" + ");
  if (party) chips.push(["users", party]);
  if (req.budget)
    chips.push(["wallet", typeof req.budget === "number" ? "预算 ¥" + req.budget : "预算 " + req.budget]);
  if (Array.isArray(req.preferences) && req.preferences.length) {
    chips.push(["star", req.preferences.join("、"), true]);
  }
  if (req.hotel) chips.push(["hotel", "酒店 " + req.hotel, true]);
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
            {identified.map(([icon, text, wrap], i) => (
              <span key={i} className={"pill ok" + (wrap ? " pill-wrap" : "")}>
                <Icon name={icon} size={13} />
                {text}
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

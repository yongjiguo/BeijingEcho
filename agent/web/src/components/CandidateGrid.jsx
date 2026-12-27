// 候选目的地卡网格：城市/天气/季节提示/交通/理由 + 「选它，开始规划」。
// 锚定旧页 index.html renderCandidates（697-730）与 .cand-* 样式。
// B5：⚠ season_note 季节提示行 + 网格底部「已排除」（severe 剔除候选及理由）。
import Icon from "./Icon";

export default function CandidateGrid({ candidates, dropped, onPick }) {
  return (
    <div className="cand-wrap">
      <div className="cand-grid">
        {(candidates || []).map((c, i) => {
          let wIcon = "cloudSun";
          let wText = "天气未知";
          if (c.rain_days === 0) {
            wIcon = "sun";
            wText = "晴";
          } else if (c.rain_days > 0) {
            wIcon = "rain";
            wText = "雨 " + c.rain_days + " 天";
          }
          return (
            <div key={i} className="cand">
              <div className="city">{c.name || "候选目的地"}</div>
              <div className="line">
                <Icon name={wIcon} size={14} />
                {wText + (c.weather_note ? " · " + c.weather_note : "")}
              </div>
              {c.season_note && <div className="line cand-season">⚠ {c.season_note}</div>}
              <div className="line">
                <Icon name="train" size={14} />
                {c.transport_est || "交通待估"}
              </div>
              <div className="reason">{c.fit_reason || c.reason || ""}</div>
              {c.xhs_note && <div className="line cand-xhs">小红书：{c.xhs_note}</div>}
              <button onClick={() => onPick(c.name)}>选它，开始规划</button>
            </div>
          );
        })}
      </div>
      {(dropped || []).length > 0 && (
        <div className="cand-dropped">已排除：{dropped.map(d => d.name + "（" + d.reason + "）").join("；")}</div>
      )}
    </div>
  );
}

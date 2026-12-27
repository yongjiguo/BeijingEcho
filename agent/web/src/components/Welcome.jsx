// 空状态引导：首屏无消息时替代一片空白——品牌 hero + 可直接点的示例问句。
// 点示例 → 填入输入框（由 App 的 prefill 状态驱动 Composer），用户可先改再发。
// 示例问句（2026-12-25 用户口径）：全部为北京目的地，覆盖出发地/人群/预算/偏好多场景
const EXAMPLES = [
  "12月26号从成都去北京玩两天，两个人，预算8000",
  "带爸妈去北京4天，走路别太多，住三环内",
  "寒假带娃去北京5天，想看故宫和长城",
  "元旦从上海去北京玩3天，两个人，预算6000",
  "想去胡同、四合院和博物馆，帮我排一个北京3日深度游",
  "周末去北京2天，经典景点都要打卡，两个人坐高铁去",
];

export default function Welcome({ onPick, onOpenGuide }) {
  return (
    <section className="welcome" aria-label="开始使用">
      <div className="welcome-hero">
        <h1 className="welcome-title">说一句话，我给你一份能用的行程</h1>
        <p className="welcome-sub">
          自动查天气与票价、排出每日动线、算清预算；出稿后你可以逐条改，满意了再定版。
        </p>
      </div>
      {/* 引导卡置顶（2026-12-27 用户要求「放到上面来」）：hero 之下、示例问句之前 */}
      <button
        type="button"
        className="welcome-guide"
        onClick={() => onOpenGuide && onOpenGuide()}
      >
        <span className="welcome-guide-badge">指南</span>
        <span className="welcome-guide-text">
          <strong>第一次用？看 1 分钟使用指南</strong>
          <small>怎么提问、怎么评审初稿、定版后怎么分享与复制</small>
        </span>
        <span className="welcome-guide-arrow" aria-hidden="true">
          →
        </span>
      </button>
      <div>
        <div className="welcome-hint">试试这样问</div>
        <div className="welcome-chips">
          {EXAMPLES.map((text) => (
            <button
              key={text}
              type="button"
              className="welcome-chip"
              onClick={() => onPick && onPick(text)}
            >
              {text}
            </button>
          ))}
        </div>
      </div>
    </section>
  );
}

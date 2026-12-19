// 顶栏：品牌 + 连接状态（就绪/规划中）+ ⚙️ 知识库入口。
// 锚定旧页 index.html 443-454（.topbar/.brand/.conn/.kb-gear）。
export default function TopBar({ busy, onOpenKb }) {
  return (
    <header className="topbar">
      <div className="topbar-inner">
        <div className="brand">
          <span className="brand-title">🧭 行程管家</span>
          <span className="brand-sub">AI 旅行规划</span>
        </div>
        <div className="topbar-right">
          <div className={"conn" + (busy ? " busy" : "")} id="conn">
            <span className="dot" />
            <span id="conn-text">{busy ? "规划中" : "就绪"}</span>
          </div>
          <button className="kb-gear" id="kb-btn" onClick={onOpenKb} title="知识库设置">
            ⚙️
          </button>
        </div>
      </div>
    </header>
  );
}

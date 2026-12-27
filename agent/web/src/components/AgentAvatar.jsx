// 智能体头像（2026-12-26 替换原罗盘 Icon）：travel_agent_avatar.svg 自带圆形蓝底
// （机器人 + 地球经纬线 + 航线 + 纸飞机），img 圆角裁剪保证小尺寸边缘光滑。
// 用于顶栏品牌图标与对话气泡头像（favicon 同源：index.html 引 /avatar.svg）。
export default function AgentAvatar({ size = 16 }) {
  return (
    <img
      className="agent-avatar"
      src="/avatar.svg"
      alt=""
      width={size}
      height={size}
      draggable={false}
    />
  );
}

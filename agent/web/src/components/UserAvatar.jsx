// 使用者头像（2026-12-26 用户自备图）：导游形象插画（戴帽举旗），原图 1536px
// 已经 sips 中心裁剪 + 缩到 256px 落 public/user-avatar.png；img 圆角裁剪
// 复用 .agent-avatar 样式（圆缘光滑），与左侧智能体蓝机器人头像区分角色。
export default function UserAvatar({ size = 30 }) {
  return (
    <img
      className="agent-avatar"
      src="/user-avatar.png"
      alt=""
      width={size}
      height={size}
      draggable={false}
    />
  );
}

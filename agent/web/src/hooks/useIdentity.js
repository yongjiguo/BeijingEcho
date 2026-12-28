// 身份状态 hook（用户系统 2026-12-28）：加载 /api/auth/me 一次，供顶栏身份栏、
// 深度钮置灰与 kb 入口 gating 消费。登出后刷新为游客态。
import { useCallback, useEffect, useState } from "react";
import { fetchMe, authLogout } from "../api/client";

export function useIdentity() {
  const [identity, setIdentity] = useState(null); // null=加载中

  const refresh = useCallback(async () => {
    try {
      setIdentity(await fetchMe());
    } catch (err) {
      setIdentity({ role: "guest", quota: { std_used: 0, std_limit: 3 } });
    }
  }, []);

  useEffect(() => { refresh(); }, [refresh]);

  const logout = useCallback(async () => {
    await authLogout();
    await refresh();
  }, [refresh]);

  return { identity, refresh, logout };
}

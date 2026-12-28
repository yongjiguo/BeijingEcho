"""trip_agent.enhancements — 深度模式增强项配置（六布尔开关 + 两档预设）。

深度模式 = 在生成初稿管线上按开关加增强项（docs/superpowers/specs/
2026-12-27-deep-mode-design.md §3.2）。本模块只定义配置对象与预设，
由 run_pipeline 贯穿 collect / distill / build_itinerary（后续任务逐项消费）；
normal_preset()（全关）为各函数缺省，管线行为与引入前逐字一致。

独立模块（不并入 pipeline.py）：collect / distill / plan 都要引用，放在
pipeline 会造成 pipeline ↔ collect 循环导入；pipeline 再导出
Enhancements / normal_preset / deep_preset 供调用方 `from trip_agent.pipeline import ...`。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Enhancements:
    """增强项开关（全布尔，默认全关＝普通模式）。

    appendix：E1 编排上下文扩容（DigestCard.appendix 注入编排 prompt）
    food：E2 美食餐厅采集（collect 加美食路）
    xhs_detail：E3 小红书高赞详情（collect 抓 top2 正文）
    link_check：E4 衔接验证（validate _check_links + 重排）
    declare：E7 可靠度声明区（机械汇总写入 tripData，不经 LLM）
    crowd：B3 人群适配评估（collect 抓带娃/无障碍笔记+详情，附录【人群适配资料】）
    """

    appendix: bool = False
    food: bool = False
    xhs_detail: bool = False
    link_check: bool = False
    declare: bool = False
    crowd: bool = False

    @property
    def is_deep(self) -> bool:
        """任一增强项开启即视为深度运行（api 只整档传参：deep_preset 全开 /
        normal 全关）。采集子步骤进度事件按此门控——标准模式不显示细节项
        （2026-12-28 用户口径：细节项是深度优势展示，只在深度模式出现）。"""
        return any((self.appendix, self.food, self.xhs_detail,
                    self.link_check, self.declare, self.crowd))


def normal_preset() -> Enhancements:
    """普通模式预设：全部增强项关闭（与引入前行为逐字一致）。"""
    return Enhancements()


def deep_preset() -> Enhancements:
    """深度模式预设：全部增强项开启。"""
    return Enhancements(True, True, True, True, True, True)

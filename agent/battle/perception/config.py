"""感知配置：识别节点名与阈值。

框架识别节点的 ROI/阈值写在 MFW resource 中（1280x720 下标定），
本文件保存节点名模板和门控阈值。合成候选的匹配区域与拒识阈值由
composed_card 的纯视觉识别器维护，可用离线截图直接回归。

识别节点定义在 assets/resource/base/pipeline/自动战斗_感知.json：
  - 战斗_选卡场景        TemplateMatch（选卡界面特征）
  - 战斗_主界面          TemplateMatch（主界面攻击钮）
  - 战斗_胜利 / 战斗_失败   OCR / TemplateMatch
  - 战斗_卡{1..5}        合成资源缺失或身份未知时的卡色 OCR 回退
  - 战斗_指令卡_暴击星 / 暴击率  下排面卡的暴击率定位与 OCR
  - 战斗_宝具卡{1..3}_卡面 / _封印  回退卡面证据与独立限制状态
  - 战斗_敌人{1..3} / 战斗_敌人{1..3}_选中
  - 战斗_双排敌人血条_上排、下排 / 战斗_双排敌人{1..6}_选中
战斗 HUD 头像参数定义在 自动战斗_前排身份.json 的 attach 中。
身份已知时，composed_card 使用 CommandCardComposer 合成的卡面识别卡色、
归属和宝具存在；完整候选的负匹配不能由背景 OCR 再次判为宝具。
"""
from __future__ import annotations

# 场景检测节点（按序尝试，先命中者定场景）
SCENE_NODES = {
    "command_selection": "战斗_选卡场景",   # TemplateMatch：选卡界面特征（如卡区/返回钮）
    "order_change": "战斗_换人界面",          # TemplateMatch：底部更替按钮文字
    "main_battle": "战斗_主界面",            # TemplateMatch：主界面攻击钮
    "victory": "战斗_胜利",
    "defeat": "战斗_失败",
}
LOCAL_VICTORY_NODE = "战斗_战利品下一步"
ORDER_CHANGE_CLOSE_NODE = "战斗_换人界面关闭按钮"

# 技能特殊覆盖层（弹窗/目标选择/专属技能流程）的识别已下沉到
# assets/resource/base/pipeline/自动战斗_特殊技能.json，由 runtime 按需 run_task 驱动，
# 感知层不再维护对应的 Python 侧注册表。

# 参数化节点名模板
CARD_NODE = "战斗_卡{ui_slot}"               # OCR，识别 "力击"/"迅击"/"技击"
FACE_CRIT_STAR_NODE = "战斗_指令卡_暴击星"
FACE_CRIT_PERCENT_NODE = "战斗_指令卡_暴击率"
# 各面卡在 1280x720 画面中的徽标中心横坐标，ROI 预留上下晃动空间。
FACE_CRIT_STAR_X = (51, 307, 563, 820, 1081)
NP_VISUAL_NODE = "战斗_宝具卡{servant_slot}_卡面" # 上排宝具名称，仅作辅助证据
NP_FRAME_NODE = "战斗_宝具卡{servant_slot}_边框" # 未知编队时的通用卡片证据
NP_BLOCKED_NODE = "战斗_宝具卡{servant_slot}_封印"
FACE_BLOCKED_NODE = "战斗_卡{ui_slot}_封印"
ENEMY_NODE = "战斗_敌人{slot}"                     # 存活/位置
ENEMY_TARGET_NODE = "战斗_敌人{slot}_选中"         # 当前目标
DOUBLE_ROW_ENEMY_GAUGE_NODES = ("战斗_双排敌人血条_下排", "战斗_双排敌人血条_上排")
DOUBLE_ROW_ENEMY_TARGET_NODE = "战斗_双排敌人{slot}_选中"
# 血条右端模板的左上角。按原生槽位排序：下排 1..3，上排 4..6。
DOUBLE_ROW_ENEMY_GAUGE_POINTS = ((187, 126), (387, 126), (587, 126),
                                 (287, 27), (487, 27), (687, 27))

# 从者技能 CD/可用识别节点名模板 (servant_slot 1..3, skill_index 1..3)
SERVANT_SKILL_NODE = "战斗_从者{servant_slot}技能{skill_index}"
SERVANT_SKILL_CD_NODE = "战斗_从者{servant_slot}技能{skill_index}_CD"

# 御主技能可用识别节点名模板 (skill_index 1..3)
MASTER_SKILL_NODE = "战斗_御主技能{skill_index}"
MASTER_SKILL_CD_NODE = "战斗_御主技能{skill_index}_CD"

# 技能处于 CD 时点击后弹出的提示窗。

# 门控阈值
MIN_SCENE_CONFIDENCE = 0.95
MIN_CARD_CONFIDENCE = 0.90
MIN_NP_CONFIDENCE = 0.80

FRONTLINE_SLOTS = (1, 2, 3)
SINGLE_ROW_ENEMY_SLOTS = (1, 2, 3)


def card_region(context) -> str:
    """完整选卡与开局缩略卡均以实际加载层为准。旧包缺少标记时保留双服识别。"""
    getter = getattr(context, "get_node_data", None)
    node = getter("资源包配置") if callable(getter) else None
    attach = node.get("attach") if isinstance(node, dict) else None
    loaded = attach.get("loaded_resource_package") if isinstance(attach, dict) else None
    if loaded == "cn":
        return "CN"
    if loaded == "base":
        return "JP"
    return "auto"

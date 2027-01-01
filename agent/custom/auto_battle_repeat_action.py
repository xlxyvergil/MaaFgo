"""MFW Custom Action：原生自动战斗 — 多次循环（连续出击模式）。

利用 FGO 连续出击机制，在战斗结算时点「继续」直接进入下一场，
而非每场都回主界面重新进本。

流程：
  第 1 场: 执行进本 → auto_battle → 结束战斗 → 作战成功(点下一步)
           → 连续出击_继续(点继续按钮) → 下一场进本轮询
  第 2 场: 进本轮询 → auto_battle → 结束战斗 → 作战成功(点下一步)
           → 连续出击_继续(点继续按钮) → 下一场进本轮询
  ...
 最后 1 场: 进本轮询 → auto_battle → 结束战斗 → 作战成功(点下一步)
           → 战斗结束关闭_不回主界面 → 战斗完成-回主界面

节点参数（custom_action_param，JSON）示例：
  {"battle_count": 5}
  {"battle_count": 3, "chaldea_import_source": "https://chaldea.center/team?id=17300", "max_turns": 20}

参数说明：
  battle_count (int): 战斗次数，默认 1，范围 1~999。可通过 custom_action_param
    或当前次数入口节点的 attach.battle_count 注入，前者优先。
  reset_hit_nodes (list[str], 可选): 每场战斗前需要重置命中计数的节点列表。
    默认值包含跨场复用的有界节点，确保每场战斗重新获得命中预算。
  battle_entry_node (str, 可选): 每场均重新调用的完整单场入口。用于地狱的试炼等
    不提供连续出击、须结算返回活动页再进本的关卡；省略时保持普通连续出击流程。
  其余参数（chaldea_import_source / max_turns / strategy_profile / card_policy / skill_policy）
  会透传给 auto_battle custom action。
"""
import json
import html
import os
import sys

_AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _AGENT_DIR not in sys.path:
    sys.path.insert(0, _AGENT_DIR)

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

import mfaalog
import finale_inventory
from battle.runtime.formation_session import session_override, sessions
from battle.runtime.bond_stop_state import BOND_GOAL_REASONS, bond_stops
from bond_stop_action import save_bond_stop, stop_unresolved_upgrade
from battle.data.chaldea_roster import rotation_enabled

# pipeline 节点名
_NODE_REPEAT = "原生自动战斗_多次入口"
_NODE_TRIAL = "地狱的试炼-入口"
_NODE_FIRST_BATTLE = "原生自动战斗_多次_第一场"
_NODE_NEXT_BATTLE = "原生自动战斗_多次_下一场"
_NODE_LAST_BATTLE = "原生自动战斗_多次_最后一场"
_NODE_CONTINUOUS_ENTRY = "连续出击-进本轮询"
_CONTINUOUS_SUPPORT_PAGE = "连续出击-助战界面"
_INVENTORY_CLOSE = finale_inventory.CLOSE
_INVENTORY_STOP = finale_inventory.STOP
_FIRST_SUPPORT_NODE = "进本-选择助战"
_BATTLE_READY_NODE = "进本-战斗主界面已出现"
_CONTINUOUS_FIRST_SUPPORT_READY_NODE = "连续出击-首个助战后进入战斗"
_SUPPORT_NODES = {_FIRST_SUPPORT_NODE, "助战action", "Chaldea助战action"}
_REFRESH_BEFORE_SUPPORT = "连续出击-先刷新助战"
_REFRESH_COMPLETE = "助战刷新-技能显示按钮"
_REFILL_STOPS = ("全局-体力不足", "全局-苹果接续-无法确认", "全局-苹果接续-普通苹果耗尽")

# 安全上限
_MAX_BATTLE_COUNT = 999

# 默认需要重置命中计数的节点（跨场复用的 max_hit 有界节点）
# Context.run_task 共用命中计数，每场前重置，避免前一场消耗下一场预算
_DEFAULT_RESET_HIT_NODES = [
    "执行原生自动战斗",
    "执行战斗结束_不回主界面",
    "执行战斗结束_连续出击继续",
    "执行进本",
    "进本流程-超时重试",
    "进本-限制编队需补齐",
    "特殊编队-取消编队来源",
    "进本-盲点跳过剧情",
    "跳过剧情-点击跳过",
    "跳过剧情-强制选项",
    "跳过剧情-灰色继续",
    "结算推进_点击右上角",
    "结算推进_点击右上角_继续",
    "点击关卡",
    "连续出击-记录初始编队",
    # These bounded entry nodes must get a fresh budget for each battle.
    "特殊编队-编成条件未满足",
    "特殊编队-打开自动编队",
    "特殊编队-限制提示关闭",
    "特殊编队-自动编成确认",
    "特殊编队-自动编成后决定",
    "特殊编队-队伍决定",
    "剧情奖励-展示继续",
    "结算-羁绊升级继续"
]


@AgentServer.custom_recognition("inventory_full_text")
class InventoryFullText(CustomRecognition):
    text_node = "通用-仓满提示文字"

    def analyze(self, context, argv):
        # And 先匹配关闭按钮。把 OCR 留在此处按需执行，避免批量 OCR 在每帧预取。
        result = context.run_recognition(self.text_node, argv.image)
        if result and result.hit:
            return CustomRecognition.AnalyzeResult(box=result.box, detail=argv.custom_recognition_name)
        return None


@AgentServer.custom_recognition("servant_inventory_full")
class ServantInventoryFull(InventoryFullText):
    # 终章可能接着强化或贩卖，只接受从者仓满。
    text_node = "终章-从者仓满提示文字"


@AgentServer.custom_action("auto_battle_repeat")
class AutoBattleRepeatAction(CustomAction):
    """多次原生自动战斗循环控制器（连续出击模式）。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        root = context.get_task_job().job_id
        bond_stops.begin(root)
        token = sessions.begin(root, repeat=True)
        try:
            if context.tasker.stopping or not context.override_pipeline(session_override(token, context)):
                raise ValueError("cannot install repeat formation session")
            return self._run_session(context, argv, root, token)
        except Exception as exc:
            mfaalog.error(f"[auto_battle_repeat] 会话中断: {exc}")
            return CustomAction.RunResult(success=False)
        finally:
            rotation = bond_stops.rotation(root)
            if rotation is not None and sessions.valid(root, token):
                bond_stops.finish_rotation(root, rotation)
            sessions.finish(root, token)

    def _run_session(self, context, argv, root, token):
        param = _load_param(argv.custom_action_param).copy()
        entry_node = getattr(argv, "node_name", None)
        same_quest = entry_node == _NODE_REPEAT and param.get("battle_entry_node") is None

        # 次数 option 通过当前入口的 attach 注入 battle_count（attach 与 action
        # 是不同字段, 不会被 "Chaldea导入" 等 option 对 action 的 override 覆盖）。
        # 优先级: custom_action_param > 节点 attach。
        attach = {}
        # 即使调用方已给出次数，也需要读取本任务的换人设置。
        if "battle_count" not in param or entry_node == _NODE_TRIAL or same_quest:
            try:
                node_data = context.get_node_data(entry_node or _NODE_REPEAT) or {}
                attach = node_data.get("attach") or {}
                if "battle_count" in attach and "battle_count" not in param:
                    param["battle_count"] = attach["battle_count"]
                    mfaalog.info(f"[auto_battle_repeat] battle_count 来自节点 attach: {attach['battle_count']}")
            except Exception as e:
                if entry_node == _NODE_TRIAL:
                    raise ValueError("未能读取试炼方案和挑战次数，无法开始挑战。请重新选择「关卡」和方案后重试。") from e
                if same_quest:
                    raise ValueError("无法读取本次周回的配置。请重新确认挑战次数和「满羁绊自动换人」设置后重试。") from e
                mfaalog.warning(f"[auto_battle_repeat] 读取节点 attach 失败: {e}")

        battle_count = _parse_battle_count(param)
        refresh_interval = _support_refresh_interval(attach) if same_quest else 0
        presets = []
        if entry_node == _NODE_TRIAL and "trial_presets" in attach:
            presets = _trial_presets(attach["trial_presets"], battle_count)
        reset_hit_nodes = _parse_reset_hit_nodes(param)
        battle_entry = param.get("battle_entry_node")
        if battle_entry is not None and (not isinstance(battle_entry, str) or not battle_entry.strip()):
            mfaalog.error("[auto_battle_repeat] 重复挑战的单场入口未设置，无法开始下一场。请更新资源包后重试。")
            return CustomAction.RunResult(success=False)

        # 只透传内层战斗参数，次数、入口和命中预算由外层循环消费。
        inner_param = {k: v for k, v in param.items()
                       if k not in ("battle_count", "reset_hit_nodes", "battle_entry_node")}
        battle_override = _build_battle_override(inner_param, same_quest=same_quest)

        mfaalog.info(
            f"[auto_battle_repeat] start battle_count={battle_count} "
            f"has_override={bool(battle_override)} reset_nodes={len(reset_hit_nodes)}"
        )
        if inner_param:
            mfaalog.info(f"[auto_battle_repeat] inner_param: {json.dumps(inner_param, ensure_ascii=False)[:200]}")

        check_inventory = same_quest and attach.get("finale_inventory_check") is True
        inventory_routes = _finale_inventory_routes(context) if check_inventory else {}
        cleanup = check_inventory and finale_inventory.mode(context) != "off"
        if cleanup:
            battle_override.update(finale_inventory.interrupt_override())

        if same_quest:
            if _configure_rotation(root, inner_param, battle_count, attach):
                battle_override["羁绊换人-调整编队"] = {"attach": {"use_current_formation": True}}
            if attach.get("bond_rotation_mode") in ("custom", "off"):
                # 单场仍需加载原方案中的动作和策略，不能把任务显式覆盖误报为入口不支持。
                battle_override.setdefault("原生自动战斗入口", {})["attach"] = {
                    "native_bond_rotation_overridden": True,
                }
            # 仅在普通刷本的单场子任务禁用这两个顶层候选，避免每轮结算预取其 OCR。
            # 礼装详情、奖励展示和羁绊仍沿用原顺序，主线、幕间等共享流程不受影响。
            battle_override.update({
                "剧情奖励-从者加入详情关闭": {"enabled": False},
                "结算-已返回幕间列表": {"enabled": False},
                # 单场和末场的“下一步”也沿用连续出击的延时，再识别具体结算页。
                # 按钮区域的动效会让原来的静止检测一直等到 20 秒超时。
                "作战成功_结束战斗": {"post_wait_freezes": 0, "post_delay": 500},
            })
            # 5.16.1 的 StopTask 可让外层任务提前成功。仅在同关周回中改走失败出口，
            # 保留节点的补体提示，由下方按本场是否已结算计数。
            for name in _REFILL_STOPS:
                battle_override[name] = {
                    "action": {"type": "DoNothing"}, "next": ["原生自动战斗-失败出口"],
                    "on_error": [], "post_delay": 0, "timeout": 1,
                }
            # 每次进入补体弹窗时重设错误出口。嵌套动作已提示耗尽时，不再误报库存无法确认。
            battle_override["全局-战前吃体力"] = {"anchor": {"周回补体失败": "全局-苹果接续-无法确认"}}
            battle_override["全局-苹果接续-执行"] = {
                "on_error": ["[Anchor]周回补体失败"],
            }
            battle_override["全局-苹果接续-普通苹果耗尽"]["anchor"] = {"周回补体失败": "原生自动战斗-失败出口"}

        success_count = 0
        last_refresh_at = 0
        last_error = ""

        resumed = False
        retry_entry = False
        while success_count < battle_count:
            i = success_count
            current = i + 1
            if context.tasker.stopping:
                last_error = "任务已停止"
                break
            if not retry_entry:
                sessions.battle_started(root, token, current)
                bond_stops.battle_started(root, current, keep_formation=True,
                                          another_battle_planned=current < battle_count)
            is_first = (i == 0)
            is_last = (i == battle_count - 1)
            mfaalog.info(f"[auto_battle_repeat] === Battle {current}/{battle_count} ===")

            # 选择对应的 pipeline 入口节点
            if battle_entry is not None:
                # 试炼等结算返回活动页的关卡：完整重走单场入口，不点击连续出击。
                entry = battle_entry
            elif is_first and is_last:
                # 只有 1 场：走原始完整流程（进本 → 战斗 → 结算 → 回主界面）
                entry = "原生自动战斗调度"
            elif is_first:
                # 第一场（非最后一场）：进本 → 战斗 → 结算 → 连续出击继续
                entry = _NODE_FIRST_BATTLE
            elif is_last:
                # 最后一场（非第一场）：战斗 → 结算 → 关闭连续出击 → 回主界面
                entry = _NODE_LAST_BATTLE
            else:
                # 中间场：战斗 → 结算 → 连续出击继续
                entry = _NODE_NEXT_BATTLE

            # 在每场战斗前重置节点命中计数（修复 bug：Context.task_state_ 是共享的）
            _reset_hit_counts(context, reset_hit_nodes)
            if cleanup:
                _reset_hit_counts(context, [_INVENTORY_CLOSE, finale_inventory.HANDOFF,
                                            "执行战斗结束_连续出击继续", "执行战斗结束_不回主界面"])

            # 复用当前场次，在单场入口输出客户端可见提示，不受普通日志开关影响。
            round_override = {
                **battle_override,
                entry: {
                    **battle_override.get(entry, {}),
                    "focus": {"Node.Action.Starting": f"当前第{current}场战斗。"},
                },
            }
            if presets:
                preset = presets[i]
                source = {"chaldea_import_source": str(preset)}
                round_override.update(_build_battle_override(source))
                for name in ("Chaldea助战action", "执行自动编队", "执行手动编队检查", "执行羁绊补齐自动编队"):
                    round_override[name] = {"attach": source}
                round_override[entry]["focus"]["Node.Action.Starting"] = (
                    f"试炼第 {current}/{battle_count} 场，使用内置方案「{preset.stem}」。"
                )
            try:
                rotation = bond_stops.rotation(root)
                support_entry = _NODE_CONTINUOUS_ENTRY
                if rotation is not None and not is_last:
                    round_override.update(_rotation_settlement_override())
                if rotation is not None and rotation.pending:
                    support_entry = "羁绊换人-等待助战"
                    round_override.update(_rotation_entry_override(context))
                    if resumed:
                        round_override["执行进本"]["next"] = [support_entry]
                elif entry in (_NODE_NEXT_BATTLE, _NODE_LAST_BATTLE):
                    if resumed:
                        # 从主界面返回后已在助战页，选好助战还要经过编队确认。
                        support_entry = "进本流程"
                        round_override["执行进本"] = {"next": [support_entry]}
                    else:
                        round_override.update(_continuous_entry_override(context, check_inventory=check_inventory))
                    if rotation is not None and rotation.completed:
                        # 偶尔连续出击也会落到编队页，只核对本次周回已保存的阵容。
                        round_override["进本-编队处理"] = {"next": ["执行手动编队检查"]}
                        round_override["手动编队检查完成"] = {"next": ["进本-点击队伍确认"]}
                # 仅覆盖本场的 next，保留连续出击和羁绊换人按场次设置的助战锚点。
                for name, following in inventory_routes.items():
                    round_override[name] = {**round_override.get(name, {}), "next": following}
                refresh_due = 0 < refresh_interval <= success_count - last_refresh_at
                if refresh_due:
                    _schedule_support_refresh(context, round_override, support_entry)
                continued = context.get_hit_count("连续出击_继续")
                # 同一上下文可保留上一次周回的命中，只比较这次单场子任务的增量。
                refill_before = {node: context.get_hit_count(node) for node in _REFILL_STOPS}
                refreshes_before = context.get_hit_count(_REFRESH_COMPLETE) if refresh_interval else 0
                detail = context.run_task(entry, pipeline_override=round_override)
            except Exception as e:
                last_error = f"异常: {e}"
                mfaalog.error(f"[auto_battle_repeat] Battle {current} {last_error}")
                break

            stop_unresolved_upgrade(context)
            if bond_stops.get(root):
                break
            # 点击连续出击后才补体力时，上场已结算。进本前补体力则不计场。
            refill_stop = next((node for node, before in refill_before.items()
                                if context.get_hit_count(node) > before), None)
            if refill_stop:
                if context.get_hit_count("连续出击_继续") > continued:
                    success_count += 1
                last_error = refill_stop
                mfaalog.warning(f"[auto_battle_repeat] {refill_stop}，停止周回")
                break
            if context.tasker.stopping:
                last_error = "任务已停止"
                break

            if detail is None:
                last_error = "run_task 返回 None（入口节点不存在或启动失败）"
                mfaalog.error(f"[auto_battle_repeat] Battle {current} {last_error}")
                break

            if refresh_interval:
                # 主动刷新和查找未命中后的刷新共用成功出口。刷新发生在开战前，
                # 因此本场成功结算后才算刷新后的第一场，进本重试不增加场数。
                if context.get_hit_count(_REFRESH_COMPLETE) > refreshes_before:
                    last_refresh_at = success_count
                    mfaalog.info(f"[auto_battle_repeat] 第{current}场助战列表已更新，重新累计场数")
                elif refresh_due and context.get_hit_count(_REFRESH_BEFORE_SUPPORT):
                    last_error = ("未能确认助战列表已更新，已停止周回。请检查「助战选择」页的提示，"
                                  "等「列表更新」按钮可用后重新运行任务。")
                    mfaalog.error(last_error)
                    break

            full = cleanup and context.get_hit_count(finale_inventory.HANDOFF) == 1
            if detail.status.failed and not full:
                failure = f"pipeline 状态 failed (entry={detail.entry})"
                if rotation is not None and rotation.pending:
                    # 结算返回、重进关卡和调整编队都可能中断，具体原因由失败节点提示。
                    mfaalog.diagnostic(f"[auto_battle_repeat] Battle {current} 失败: {failure}")
                    last_error = f"第{current}场羁绊处理未完成，已停止周回。请按上方提示处理后重新启动任务。"
                    mfaalog.error(last_error)
                else:
                    last_error = failure
                    mfaalog.error(f"[auto_battle_repeat] Battle {current} 失败: {last_error}")
                break

            if not detail.status.succeeded and not full:
                last_error = "pipeline 状态异常"
                mfaalog.error(f"[auto_battle_repeat] Battle {current} {last_error}")
                break

            # StopTask 可能以成功返回。只认仓满关闭复核出口，不能把其他进本失败当作仓满。
            if check_inventory and not cleanup and context.get_hit_count(_INVENTORY_STOP) == 1:
                context.override_pipeline({"bbc弹窗信息输出": {"focus": {
                    "Node.Recognition.Starting": "从者背包已满，本次周回提前结束。"
                }}})
                return CustomAction.RunResult(success=True)

            # 点击「继续」后弹出仓满时本场已打完。下一场进本时弹出则尚未战斗，
            # 仍用当前场次和编队会话，不能重新累计战斗或重置苹果预算。
            settled = full and any(context.get_hit_count(name) for name in (
                "执行战斗结束_连续出击继续", "执行战斗结束_不回主界面"))
            if full and not settled and resumed:
                last_error = "整理后进本时从者背包仍满。请手动腾出从者栏位后重试。"
                mfaalog.error(last_error)
                break
            retry_entry = full and not settled
            resumed = full and (retry_entry or not is_last)
            if not retry_entry:
                success_count += 1
                mfaalog.info(
                    f"[auto_battle_repeat] Battle {current}/{battle_count} 成功 "
                    f"(累计 {success_count})"
                )
            if resumed:
                if not finale_inventory.recover(context):
                    last_error = "仓满处理未完成，请按上方提示处理后重试。"
                    break
                mfaalog.progress(f"已回到终章助战选择，继续剩余 {battle_count - success_count} 场。")

        stopped = save_bond_stop(context) if bond_stops.get(root) else None
        if stopped:
            # 羁绊奖励页会在常规计数前停止。仅计入本场的结算，复核停止仍按失败返回。
            settled = stopped.reason in BOND_GOAL_REASONS or stopped.reason in {
                "bond_upgrade_unconfirmed", "bond_cap_review", "bond_check_unconfirmed",
            }
            if settled and stopped.battle == success_count + 1:
                success_count += 1
            prefix = "条件达成停止" if stopped.reason in BOND_GOAL_REASONS else "羁绊检查停止"
            display_text = html.escape(f"{prefix}：{stopped.display()}（累计完成{success_count}场）")
            context.override_pipeline({"bbc弹窗信息输出": {
                "focus": {"Node.Recognition.Starting": display_text}}})
            return CustomAction.RunResult(success=stopped.reason in BOND_GOAL_REASONS)
        ok = not last_error and success_count == battle_count
        mfaalog.info(
            f"[auto_battle_repeat] end ok={ok} "
            f"success_count={success_count}/{battle_count}"
        )

        # 通过 pipeline_override 输出结果信息到 GUI
        if not ok:
            display_text = (
                f"战斗中断：已完成 {success_count}/{battle_count} 场"
                + (f"（{last_error}）" if last_error else "")
            )
            context.override_pipeline({
                "bbc弹窗信息输出": {
                    "focus": {
                        "Node.Recognition.Starting":
                            f'<span style="color: #FF0000;">{display_text}</span>'
                    }
                }
            })
        else:
            context.override_pipeline({
                "bbc弹窗信息输出": {
                    "focus": {
                        "Node.Recognition.Starting":
                            f'<span style="color: #008000;">'
                            f'原生自动战斗完成：共 {success_count} 场'
                            f'</span>'
                    }
                }
            })

        return CustomAction.RunResult(success=ok)


def _configure_rotation(root, param, battle_count, attach) -> bool:
    """仅同关原生次数入口调用。返回本任务换人时是否需要从游戏识别整队。"""
    from auto_battle_action import _share_data_from_param
    from mxu_bond_rotation import flame_slots, resolve_rotation_plan, with_party

    flames = flame_slots(attach)
    original = _share_data_from_param(param)
    share = resolve_rotation_plan(attach, original)
    settings = share.get("maaBondRotation") if share else None
    rotate = rotation_enabled(settings)
    if not rotate:
        if attach.get("bond_rotation_mode") == "custom":
            reason = "编队方案中没有候选从者" if attach.get("bond_rotation_source") == "plan" else "本任务未选择候选从者"
            mfaalog.progress(f"{reason}，本次周回不换人。")
        if not flames:
            return False
    bond_stops.start_rotation(root, with_party(share), flame_slots=flames)
    actions = []
    priority = []
    if flames:
        actions.append("满羁绊自动喂梦火（" + "、".join(map(str, flames)) + "号位）")
        priority.append("喂梦火")
    if rotate:
        actions.append("满羁绊自动换人")
        priority.append("换人")
    message = "已启用" + "、".join(actions) + "。"
    skipped = "、".join("不" + action for action in priority)
    if battle_count == 1:
        message += f"本次只打 1 场，结算后不再进本，{skipped}。"
    else:
        order = " → ".join([*priority, "停止"])
        message += f"同一号位按「{order}」依次判断，只选第一项已开启且符合条件的操作。若有号位触发停止，整队本轮{skipped}。"
    mfaalog.progress(message)
    return not original or not original.get("team")


def _rotation_settlement_override():
    # 对齐“羁绊满时停止”的胜利交接时机，即使两个任务开关都关闭也能捕捉短暂的升级页。
    return {
        "结算-羁绊满停止": {"enabled": True},
        "羁绊换人-退出连续出击": {"enabled": True},
        "战斗_胜利": {"recognition": {"type": "Or", "param": {
            "any_of": ["战斗_战后RESULT", "羁绊结算-页面", "羁绊结算-升级展示", "战斗_战利品弹窗"],
        }}},
    }


def _support_node(context):
    entry = context.get_node_data("进本流程") or {}
    names = (edge if isinstance(edge, str) else edge["name"] for edge in entry.get("next", []))
    return next((name for name in names if name in _SUPPORT_NODES), None)


def _support_refresh_interval(attach):
    if attach.get("support_refresh_enabled") is not True:
        return 0
    value = attach.get("support_refresh_interval", 5)
    if isinstance(value, str) and value.isdecimal() and len(value) <= 3:
        value = int(value)
    if type(value) is not int or not 1 <= value <= _MAX_BATTLE_COUNT:
        raise ValueError("无法确定每隔几场刷新助战。请在「连续X场战斗后刷新助战」的「场次数」中填写 1 到 999 的整数。")
    return value


def _schedule_support_refresh(context, override, entry):
    """在本轮实际助战入口前插入一次刷新，保留仓满、吃苹果和关卡弹窗的优先级。"""
    route = override.setdefault(entry, {})
    following = route.get("next") or (context.get_node_data(entry) or {}).get("next", [])
    for index, edge in enumerate(following):
        name = edge.removeprefix("[Anchor]") if isinstance(edge, str) else edge["name"]
        if name in _SUPPORT_NODES or name in (_CONTINUOUS_SUPPORT_PAGE, "羁绊换人助战"):
            if name == _CONTINUOUS_SUPPORT_PAGE:
                override[_REFRESH_BEFORE_SUPPORT] = {
                    "recognition": {"type": "And", "param": {"all_of": [_CONTINUOUS_SUPPORT_PAGE]}},
                }
            context.clear_hit_count(_REFRESH_BEFORE_SUPPORT)
            route["next"] = [*following[:index], f"[JumpBack]{_REFRESH_BEFORE_SUPPORT}", *following[index:]]
            return
    raise ValueError("找不到本场的助战选择入口，无法先刷新列表。请重新选择「助战方式」后重试。")


def _rotation_entry_override(context):
    """只影响这一次重进。强制经过编队，随后回到茶壶、身份采集和确认的原路径。"""
    support = _support_node(context)
    if not support:
        raise ValueError("无法确认本次换人应使用的助战方式。请在任务中重新选择「助战方式」后重试。")
    wait = "羁绊换人-等待助战"
    # 仅重置两个开始按钮的点击预算。苹果次数由原任务累计。
    starts = ["进本-点击任务开始", "进本-编队提示-点击开始"]
    _reset_hit_counts(context, starts)
    return {
        "执行进本": {"next": ["羁绊换人-重进原关卡"], "timeout": 30000, "on_error": []},
        # 上次执行随右侧关卡滚动，任务开始沿用进本流程的识别区域。
        "进本-点击上一次关卡": {"recognition": {"param": {"roi": [350, 35, 830, 685]}}},
        "进本-点击任务开始": {"next": [wait], "max_hit": 3},
        "进本-编队提示-点击开始": {"next": [wait], "max_hit": 3},
        wait: {"anchor": {"羁绊换人助战": support}},
        "进本-队伍确认": {"next": ["羁绊换人-调整编队"]},
    }


def _finale_inventory_routes(context: Context) -> dict:
    """仅终章读取一次当前任务的实际后继，不改变其他任务的识别候选。"""
    entry = ("进本流程", "连续出击_继续", _NODE_CONTINUOUS_ENTRY,
             "连续出击-关卡后查弹窗", "羁绊换人-等待助战")
    settlement = (
        "作战成功_结束战斗", "作战成功_结束战斗_继续",
        "好友申请界面_不回主界面", "好友申请界面_连续出击继续",
        "结算-关闭后返回复核", "结算-关闭后返回复核_继续", "结算-最终场连续出击关闭后复核",
        "结束战斗_不回主界面", "结束战斗_连续出击继续",
        "结算推进_点击右上角", "结算推进_点击右上角_继续",
    )
    routes = {}
    for name in (*entry, *settlement):
        following = (context.get_node_data(name) or {}).get("next")
        if following:
            # 保留结算最前面的羁绊停止和升级处理，先于普通关闭、连续出击和盲点。
            # 连续出击先处理补体弹窗，仓满仍排在助战及刷新之前。
            index = 2 if name in settlement else int(name == _NODE_CONTINUOUS_ENTRY)
            routes[name] = [*following[:index], _INVENTORY_CLOSE, *following[index:]]
    return routes


def _continuous_entry_override(context: Context, *, check_inventory=False) -> dict:
    """仅在后续场次调整共享关卡节点，沿用当前任务选定的助战方式。"""
    support = _support_node(context)
    after_quest = ["连续出击-关卡后查弹窗"]
    override = {
        "执行进本": {"next": [_NODE_CONTINUOUS_ENTRY], "pre_delay": 0, "post_delay": 0},
        "进本-点击任务开始": {"next": after_quest},
        "进本-编队提示-点击开始": {"next": after_quest},
        "进本-点击关卡-等待界面切换": {"next": after_quest},
    }
    if support:
        override[_NODE_CONTINUOUS_ENTRY] = {"anchor": {"连续出击助战": support}}
    if support == _FIRST_SUPPORT_NODE:
        # 只接管首个助战点击后直达战斗的出口，保留重试、编队确认和弹窗的分支顺序。
        first_support = context.get_node_data(_FIRST_SUPPORT_NODE) or {}
        next_nodes = []
        for edge in first_support.get("next", []):
            if edge == _BATTLE_READY_NODE:
                edge = _CONTINUOUS_FIRST_SUPPORT_READY_NODE
            elif isinstance(edge, dict) and edge["name"] == _BATTLE_READY_NODE:
                edge = {**edge, "name": _CONTINUOUS_FIRST_SUPPORT_READY_NODE}
            next_nodes.append(edge)
        override[_FIRST_SUPPORT_NODE] = {"next": next_nodes}
        override[_CONTINUOUS_FIRST_SUPPORT_READY_NODE] = {
            "recognition": {"type": "And", "param": {"all_of": [_BATTLE_READY_NODE]}},
            "action": {"type": "Custom", "param": {"custom_action": "confirm_continuous_first_support"}},
        }
    for name in ("进本-点击上一次关卡", "进本-点击关卡", "进本-识别幕间强化界面"):
        override[name] = {
            "post_wait_freezes": 0,
            "timeout": 30000,
            "next": [
                *([_INVENTORY_CLOSE] if check_inventory else []),
                "[JumpBack]全局-战前吃体力",
                "进本-编队提示-点击开始",
                "进本-点击任务开始",
                "进本-关闭告知弹窗",
                "进本-点击关卡-等待界面切换",
            ],
            "on_error": [],
        }
    return override


def _load_param(raw_param: object) -> dict:
    """将 Maa 传入的 custom_action_param 规范化为 dict。"""
    if isinstance(raw_param, dict):
        return raw_param
    if not isinstance(raw_param, str) or not raw_param.strip():
        return {}
    try:
        parsed = json.loads(raw_param)
    except (json.JSONDecodeError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_battle_count(param: dict) -> int:
    """解析战斗次数，非法值回退到 1。"""
    raw = param.get("battle_count", 1)
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        return 1
    try:
        count = int(raw)
    except (ValueError, TypeError):
        return 1
    return max(1, min(count, _MAX_BATTLE_COUNT))


def _parse_reset_hit_nodes(param: dict) -> list[str]:
    """解析需要重置命中计数的节点列表。
    
    Args:
        param: custom_action_param 字典
    
    Returns:
        节点名列表。若参数未提供或为空，返回默认列表。
    """
    nodes = param.get("reset_hit_nodes")
    
    # 未提供或为 None：使用默认列表
    if nodes is None:
        return _DEFAULT_RESET_HIT_NODES.copy()
    
    # 提供了但不是 list：使用默认列表（容错）
    if not isinstance(nodes, list):
        mfaalog.warning(f"[auto_battle_repeat] reset_hit_nodes 应为 list，实际类型 {type(nodes)}，使用默认值")
        return _DEFAULT_RESET_HIT_NODES.copy()
    
    # 提供了空列表：尊重用户意图，不重置任何节点
    if not nodes:
        mfaalog.info("[auto_battle_repeat] reset_hit_nodes=[] 显式指定，将不重置任何节点")
        return []
    
    # 过滤出字符串元素（容错）
    valid_nodes = [n for n in nodes if isinstance(n, str) and n.strip()]
    if len(valid_nodes) != len(nodes):
        mfaalog.warning(
            f"[auto_battle_repeat] reset_hit_nodes 中有非字符串元素，"
            f"已过滤（{len(nodes)} -> {len(valid_nodes)}）"
        )
    
    return valid_nodes


def _reset_hit_counts(context: Context, node_names: list[str]) -> None:
    """重置指定节点的命中计数。
    
    Args:
        context: MaaFramework Context 对象
        node_names: 节点名列表
    """
    if not node_names:
        return
    
    for node_name in node_names:
        context.clear_hit_count(node_name)
    
    mfaalog.debug(f"[auto_battle_repeat] 已重置 {len(node_names)} 个节点的命中计数")


def _trial_presets(names, battle_count):
    """开战前检查整个序列，避免第一场结束才发现缺少第二份方案。"""
    from chaldea import bundled_battle_preset_path

    if not isinstance(names, list) or len(names) != battle_count:
        raise ValueError("内置方案数量与挑战次数不一致，无法按顺序进本。请更新资源后重新选择「内置方案」。")
    paths = []
    for name in names:
        path = bundled_battle_preset_path(name) if isinstance(name, str) else None
        if path is None:
            raise ValueError(f"找不到内置方案「{name}」，无法开始试炼。请更新资源后重新选择「内置方案」。")
        paths.append(path)
    return paths


def _build_battle_override(inner_param: dict, *, same_quest: bool = False) -> dict:
    """构建 pipeline_override，将内层参数注入到战斗入口节点。

    三个调度节点（第一场/下一场/最后一场）的 next 都指向「原生自动战斗入口」，
    后者的 action 是 Custom(auto_battle)，参数来自 custom_action_param。

    如果 inner_param 非空，则覆盖「原生自动战斗入口」的 custom_action_param；
    如果为空（纯默认策略），则不做任何覆盖，使用 pipeline 原始定义。
    """
    if not inner_param:
        return {}

    override = {
        "原生自动战斗入口": {
            "action": {
                "type": "Custom",
                "param": {
                    "custom_action": "auto_battle",
                    "custom_action_param": inner_param,
                },
            },
        },
    }
    source = inner_param.get("chaldea_import_source")
    if same_quest and isinstance(source, str) and source.strip():
        # 三个节点在主界面命中后原有五段默认等待共 1s。每节点保留 50ms，
        # 不改变战斗入口执行后的延时，主界面稳定检查仍由运行器负责。
        override[_BATTLE_READY_NODE] = {"pre_delay": 0, "post_delay": 50}
        override["执行原生自动战斗"] = {"pre_delay": 0, "post_delay": 50}
        override["原生自动战斗入口"]["pre_delay"] = 50
    return override

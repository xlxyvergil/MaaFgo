"""同关周回的编队换人。只有上一场结算已命中条件才会进入这里。"""
from __future__ import annotations

import copy
import time
import traceback

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

import mfaalog
from battle.data.chaldea_roster import laplace_team_order, rotation_enabled
from battle.data.servant_identity import canonical_servant_id
from battle.runtime.bond_stop_state import bond_stops
from battle.runtime.formation_session import context_session, sessions
from bond_completion_action import CompleteBondFormation
from bond_flame import use_flame
from bond_priority import BondBatch, decide_batch, inspection_slots
from bond_rotation_inspect import inspect_bonds
from bond_rotation_planner import check_cost_change, matches_rotation, plan_rotation, rotation_order, rotation_slots, rotation_targets
from formation_action import AutoFormationFromChaldea
from resource_package import resolve_resource_package


@AgentServer.custom_recognition("bond_rotation_only_quest")
class OnlyQuest(CustomRecognition):
    def analyze(self, context, argv):
        # 多个关卡共用信息图标，不能让 index=0 随意选第一关。
        result = context.run_recognition("进本-点击关卡", argv.image)
        if result and result.hit and len(result.filtered_results) == 1:
            return CustomRecognition.AnalyzeResult(box=result.best_result.box, detail="only_quest")
        return None


def _group(plan, slot):
    key = "onFieldSvts" if slot <= 3 else "backupSvts"
    return plan["team"][key]


def _check_bound_actions(plan, targets):
    """保留原回合配置。显式绑定原从者的操作不能在换人后转交给别人。"""
    from auto_battle_action import _build_plan_from_share, _roster_from_share

    battle = _build_plan_from_share(plan)
    if not battle:
        return
    roster = _roster_from_share(plan)
    order = laplace_team_order(plan, roster)
    # 对应 laplace_replay_slots：只有候补开场补入时，战斗前排才会重新排紧。
    # 剩余候补仍用原槽号。助战可能与自有从者同名，不能按 ID 反查号位。
    promoted = dict(enumerate(order[0])) if order and order[0][-1] >= 3 else {}
    for parent in battle.turns:
        for turn in (parent, *parent.extra_turns):
            for step in (*turn.skill_sequence, *turn.card_sequence):
                actor = getattr(step, "actor", None)
                if not actor:
                    continue
                index = promoted.get(actor.initial_slot, actor.initial_slot)
                if roster is None or roster[index] != canonical_servant_id(actor.servant_id):
                    raise ValueError(
                        f"编队第{index + 1}号位与「回合逻辑」绑定的从者不一致，无法确认换人后能否执行原操作。"
                        "请在编队编辑器中核对前排和候补位置，重新设置该从者的操作并保存方案。"
                    )
                if index + 1 in targets:
                    raise ValueError(
                        f"第{index + 1}号位需要换人，但「回合逻辑」中有操作绑定了原从者，"
                        "无法交给新从者执行。请在编队编辑器中调整这些操作，或关闭「满羁绊自动换人」后保存方案。"
                    )


class _CandidateMissing(Exception):
    pass


class _GoalReached(Exception):
    """停止原因已由本次周回记录，不再驱动后续的出击节点。"""


class _RotationEdit(CompleteBondFormation):
    """每次操作使用独立实例，只复用编队识别、仓库筛选、替换和 COST 读数。"""
    _fixed_kinds = None
    _use_current_formation = False

    # 补齐流程的版本只验证类型。换人前后都要逐槽连续确认身份。
    _detect_slots_stable = AutoFormationFromChaldea._detect_slots_stable

    def _set_targets(self, plan):
        self.expected = self._build_expected(plan)
        if not self.expected:
            raise ValueError("无法读取原队伍，请在编队编辑器中检查自有从者和助战标记后保存方案。")
        # 模板缩放缓存以对象 id 为键，重建模板后不能复用上一批图片的结果。
        self.__dict__.pop("_tpl_scale_cache", None)
        try:
            self._prepare_target_templates()
        except RuntimeError as exc:
            if str(exc).startswith("resource_missing:"):
                name = str(exc).split(":", 1)[1].strip()
                raise ValueError(f"缺少编队识别资源（{name}），无法确认换人结果。请更新 MaaFGO 资源后重试。") from exc
            raise

    def _check_current_support(self, layout):
        # 未提供编队时，只有实测助战标记能把借用的从者与其他未指定成员区分开。
        if not self._use_current_formation or not layout:
            return
        count = sum(row["kind"] == "SUPPORT" for row in layout)
        if count == 0:
            raise ValueError("未在当前编队中识别到助战标记，无法排除借用的从者。请在游戏中确认已选择助战且助战标记清晰可见后重试。")
        if count > 1:
            raise ValueError(f"当前编队识别到 {count} 个助战标记，无法确定要排除的从者。请确认队伍只使用一位助战后重试。")

    def _layout(self):
        layout = self._detect_slots_stable()
        self._check_current_support(layout)
        if (not layout or len(layout) != 6 or self._first_mismatch(layout) is not None
                or any(row.get("hidden_servant") for row in layout)
                or self._fixed_kinds and tuple(row["kind"] for row in layout) != self._fixed_kinds):
            raise ValueError("未能确认编队中的从者和助战位置。请核对游戏内队伍与方案是否一致后重试。")
        return layout

    def _current_plan(self, original, *, read_only=False):
        """以实际助战标记为准，识别首场自动补齐或手动保留的成员。"""
        self._fixed_kinds = None
        plan = copy.deepcopy(original)
        for key in ("onFieldSvts", "backupSvts"):
            group = list(plan["team"].get(key) or [])
            plan["team"][key] = group + [None] * (3 - len(group))
        initial = self._detect_slots_stable()
        if not initial or any(item.get("hidden_servant") for item in initial):
            raise ValueError("未能确认全部出战成员，无法排除助战。请在游戏中核对编队限制和从者显示后重试。")
        self._check_current_support(initial)
        supports = sum(item["kind"] == "SUPPORT" for item in self.expected)
        if not self._configure_support_target(initial, supports):
            raise ValueError("无法确认本场助战，请按上方提示核对助战后重试。")
        supports = sum(item["kind"] == "SUPPORT" for item in self.expected)
        if read_only:
            # 队伍确认页不允许拖动。全队的停止判断必须在任何换位、消费之前完成。
            if self._first_mismatch(initial) is not None:
                raise ValueError("重进后队伍与原编队不一致，未使用梦火、未换人。请核对助战与从者位置后重试。")
        elif not self._relocate_unexpected_support(initial, supports) or not self._reorder_existing():
            raise ValueError("未能恢复上场编队的站位。请在游戏中核对助战位置和自有从者后重试。")
        layout = self._layout()
        others = [i for i, actual in enumerate(layout) if actual["kind"] == "OTHER"]
        if others:
            self._load_databases()
            self._servant_template_cache = {}
            self.modify_unspecified_servants = True
            identified = self._identify_unspecified_servants_stable(others)
            self._servant_template_cache.clear()
            if not identified:
                if self._use_current_formation:
                    raise ValueError("未能认全当前编队的自有从者，无法安全换人。请检查游戏内从者头像是否被遮挡，或开启「使用编辑器/chaldea配置」并指定编队后重试。")
                raise ValueError("无法确认原方案空位上实际出战的从者。请在编队编辑器中补全这些成员后重试。")
            for i, row in identified.items():
                _group(plan, i + 1)[i % 3] = {"svtId": int(row["id"]), "supportType": "none"}
        for i, actual in enumerate(layout):
            if actual["kind"] == "SUPPORT" and self.expected[i]["kind"] == "SUPPORT":
                member = _group(plan, i + 1)[i % 3]
                if member.get("supportType") not in ("friend", "npc", "fixed"):
                    member["supportType"] = "friend"
        self._set_targets(plan)
        layout = self._layout()
        own = rotation_slots(plan)
        # 没有在方案中明确指定的助战与空位也必须保持原位。
        self._fixed_kinds = tuple(row["kind"] for row in layout)
        actual_own = {i: row["svt_id"] for i, row in enumerate(layout, 1) if row["kind"] == "LOCAL"}
        if not own or own != actual_own or "OTHER" in self._fixed_kinds:
            raise ValueError("自有从者的位置与方案不一致。请在编队编辑器中核对助战标记和全部出战成员后重试。")
        return plan

    def _find_and_select_servant(self, servant):
        if super()._find_and_select_servant(servant):
            return True
        # 只有正常查找结束且确认返回编辑页才能尝试下一候选。选卡后验证失败不能继续点击。
        if (not self.context.tasker.stopping and self._last_servant_selection_error is None
                and self._confirmed_now(self._in_servant_select) and self._leave_servant_select()):
            raise _CandidateMissing
        return False

    def _confirmed_main_equip(self, index, member):
        # 只跟踪原本确实在该槽位的主礼装。手动编队可以没指定礼装，冠位另有三格布局。
        equip_id = self.expected[index].get("equip_id")
        if not equip_id or member.get("grandSvt"):
            return None
        template = self._load_equip_template(equip_id, self.equip_team_dirs, "team")
        if template is not None:
            self.equip_team_templates[equip_id] = template
            if self._equip_matches_slot_stable(index, equip_id)[0]:
                return equip_id
        return None

    def _cost(self):
        cost = self._read_cost_consistent()
        if cost is None:
            raise ValueError("未能确认游戏内的队伍 COST 和上限。请检查编队页右下角的 COST 是否完整显示后重试。")
        return cost

    def _replace(self, plan, rotation, *, checked=None):
        settings = plan["maaBondRotation"]
        own = rotation_slots(plan)
        used = rotation.used.union(own.values())
        targets = rotation_targets(plan)
        if checked is None:
            readings = inspect_bonds(self.context, list(targets), controller=self.controller) if targets else {}
        else:
            readings = dict(checked)
        if not readings.keys() <= targets.keys() or (checked is None and readings.keys() != targets.keys()):
            raise ValueError("所选号位的羁绊未能全部确认。请在游戏内核对这些位置的从者和助战标记后重试。")
        left = {slot for slot, info in readings.items() if matches_rotation(settings, *info)}
        if not left:
            # 升级展示未标出号位，不能把未选从者的升级当成候选不足。
            return plan, rotation.used, [], None, rotation.mash_cost
        _check_bound_actions(plan, left)
        cost = self._cost()
        completed = []
        mash_cost = rotation.mash_cost
        # 每轮至少排除一名候选。按组合规划确定优先级，先释放 COST，再放入高费成员。
        # 每次只落地一格，仓库缺人、羁绊已达标或实际 COST 变化时沿用已经复核的进度。
        for _ in range(len(settings["servantIds"]) + 1):
            # 只把本轮仍需换下的实测号位交给规划器，不能把刚开放过上限的位置又换掉。
            scoped = {**plan, "maaBondRotation": {**settings, "slots": list(readings)}}
            proposal = plan_rotation(scoped, readings, used, current_cost=cost,
                                     grand_class=self.grand_class, region=self.region, mash_cost=mash_cost)
            slot = rotation_order(plan, proposal, mash_cost=mash_cost)[0]
            index = slot - 1
            new_id = rotation_slots(proposal)[slot]
            used.add(new_id)
            next_plan = copy.deepcopy(plan)
            _group(next_plan, slot)[index % 3] = _group(proposal, slot)[index % 3]
            self._set_targets(next_plan)
            equip = self._confirmed_main_equip(index, _group(plan, slot)[index % 3])
            name = self._formation_servant_name(new_id)
            try:
                if not self._replace_local_servants(indices=[index]):
                    raise ValueError(f"未能确认第{slot}号位已换成{name}。请核对游戏内的从者列表与编队后重试。")
            except _CandidateMissing:
                mfaalog.warning(f"在从者列表中未找到{name}，本次周回将跳过这名候选。")
                continue
            self._layout()
            if equip and not self._equip_matches_slot_stable(index, equip)[0]:
                raise ValueError(f"换人后未能确认第{slot}号位原有的主礼装。请在游戏中核对该位置的礼装后重试。")
            readings.update(inspect_bonds(self.context, [slot], controller=self.controller))
            new_cost = self._cost()
            mash_cost = check_cost_change(plan, next_plan, slot, cost, new_cost, mash_cost=mash_cost)
            cost, plan = new_cost, next_plan
            if matches_rotation(settings, *readings[slot]):
                mfaalog.progress(f"{name}的羁绊已达到换人条件，继续查找下一名候选。")
                continue
            left.remove(slot)
            completed.append(f"{slot}号位 {self._formation_servant_name(own[slot])} → {name}")
            if not left:
                if cost[0] > cost[1]:
                    raise ValueError(f"换人后游戏显示 COST 为 {cost[0]}/{cost[1]}，已超过游戏内上限。请在「满羁绊自动换人」中补选低 COST 候选后重试。")
                return plan, used, completed, cost, mash_cost
        raise ValueError("没有符合条件的换人候选。请在「满羁绊自动换人」中补选可用的从者并保存方案。")

    def _review_party(self, plan, rotation):
        slots = inspection_slots(plan, rotation)
        flame_only = (rotation.flame_slots and not rotation.stop_slots and not rotation.stop_nine
                      and not rotation_enabled(plan.get("maaBondRotation")))
        if flame_only:
            # 没有整队停止或换人决策，首次长按即可根据详情入口处理。
            readings = {}
            batch = BondBatch(feed=slots)
        else:
            readings = inspect_bonds(self.context, slots, controller=self.controller, confirm=True)
            batch = decide_batch(plan, rotation, readings)
        if batch.stop_reason:
            root = self.context.get_task_job().job_id
            message = batch.message()
            if batch.stop_nine and sum(level == 9 for level, _ in readings.values()) > 1:
                message = "队中有多名羁绊 9 级的从者，升级提示无法区分本场新升的是哪一位。" + message
            bond_stops.latch(root, bond_stops.ensure(root), reason=batch.stop_reason, message=message,
                             formation_slots=batch.stop_max + batch.stop_nine, image=self._shot())
            mfaalog.progress(message)
            raise _GoalReached

        own = rotation_slots(plan)
        targets = rotation_targets(plan)
        # inspection_slots 已比对有记录的身份。中途接管、助战移位或上场未能确认
        # 自有身份时，不允许仅凭重进后的站位和等级消费。先查齐整批再开放第一个。
        missing = [f"{slot}号位" for slot in batch.feed if slot not in rotation.previous_ids]
        if missing:
            raise ValueError(f"上场未能确认{'、'.join(missing)}的自有从者身份，无法核对重进后是否为同一位。"
                             "本轮未喂梦火、未换人。请核对队伍，确保头像和助战标记清晰，从队伍确认页重新启动任务。")
        if batch.replace:
            _check_bound_actions(plan, set(batch.replace))
        for slot, (level, full) in readings.items():
            if slot in rotation.flame_slots and full and not 10 <= level < 15:
                if slot in rotation.previous_ids:
                    rotation.capped_ids[slot] = rotation.previous_ids[slot]
                next_action = "按设置换人" if slot in batch.replace else "保留在队中"
                mfaalog.progress(f"{slot}号位{self._formation_servant_name(own[slot])}当前羁绊 {level}/{level}，"
                                 f"无法用梦火继续提升上限，本轮{next_action}。")
        for slot in batch.feed:
            self._layout()
            level = None if flame_only else readings[slot][0]
            name = self._formation_servant_name(own[slot])
            mfaalog.info(f"[喂梦火] 检查{slot}号位{name}的羁绊上限开放入口。")
            raised = use_flame(self.context, self.controller, slot, level)
            self._layout()
            if raised is None:
                # MAX 未定位时，候选可能只是暂未满绊，不能屏蔽其后续结算。
                if rotation.max_slots and slot in rotation.max_slots:
                    rotation.capped_ids[slot] = rotation.previous_ids[slot]
                mfaalog.progress(f"{slot}号位{name}的从者详情中没有可用的羁绊上限开放入口，继续留队。")
            elif raised:
                mfaalog.progress(f"{slot}号位{name}已开放羁绊上限，继续留队。")
            elif slot in targets and plan["maaBondRotation"]["replaceMax"]:
                mfaalog.progress(f"{slot}号位{name}开放按钮已置灰，未消耗梦火，按该位置的满羁绊换人设置处理。")
                batch.replace.append(slot)
            else:
                raise ValueError(f"{slot}号位{name}的羁绊上限开放按钮已置灰，未消耗梦火，该位置没有可用的满羁绊换人设置。"
                                 "请检查梦火和 QP 是否足够，或在「满羁绊自动换人」中设置满羁绊换人、号位和候选。")
        return {slot: readings[slot] for slot in sorted(batch.replace)}

    def execute(self, context, rotation):
        entered_at = time.monotonic()
        self.context = context
        self.controller = context.tasker.controller
        self._begin_verified_formation_update()
        try:
            if self._formation_update is None:
                raise ValueError("本次周回已结束，无法更改编队。请重新启动任务。")
            attach = (context.get_node_data("执行羁绊补齐自动编队") or {}).get("attach") or {}
            if attach.get("quest_type") == "grand" and not attach.get("grand_class"):
                raise ValueError("无法确认戴冠战允许的职阶。请在任务中重新选择冠位职介后重试。")
            self.grand_class = attach.get("grand_class") if attach.get("quest_type") == "grand" else ""
            auto = (context.get_node_data("执行自动编队") or {}).get("attach") or {}
            rotation_attach = (context.get_node_data("羁绊换人-调整编队") or {}).get("attach") or {}
            self._use_current_formation = rotation_attach.get("use_current_formation") is True
            self.use_support_substitution = not self._use_current_formation and auto.get("use_support_substitution") is True
            self.region = "CN" if resolve_resource_package(context, caller="羁绊换人") == "cn" else "JP"
            self.auto_equip = self.direct_formation_mode = self.list_view_prepared = False
            self._init_paths()
            self._set_targets(rotation.plan)
            if not self._wait_initial_load(entered_at) or self._init_scale() is None:
                raise ValueError("未能读取编队画面。请检查游戏连接并返回队伍确认页后重试。")
            if self._wait_for_formation_page() != "confirm":
                raise ValueError("未能确认已回到队伍确认页。请检查游戏中的编队提示后重试。")
            checked = None
            if rotation.flame_slots or rotation.stop_slots or rotation.stop_nine:
                plan = self._current_plan(rotation.plan, read_only=True)
                checked = self._review_party(plan, rotation)
            if checked is None or checked:
                if self._open_initial_configuration() != "edit":
                    raise ValueError("无法进入编队编辑页。请在游戏内确认该队伍可变更配置后重试。")
                if checked is None:
                    plan = self._current_plan(rotation.plan)
                else:
                    self._layout()
                plan, used, changes, cost, mash_cost = self._replace(plan, rotation, checked=checked)
                self._layout()
                if not self._confirmed_now(self._in_formation_edit) or not self._run_pipeline("自动编队-编队决定"):
                    raise ValueError("换人后无法确认编队决定按钮。请在游戏内核对队伍后重试。")
                self._confirm_formation_change_if_present()
                if self._wait_for_formation_page() != "confirm":
                    raise ValueError("换人后未能确认回到队伍确认页。请检查游戏中的编队提示后重试。")
            else:
                used, changes, mash_cost = rotation.used, [], rotation.mash_cost
            self._publish_verified_layout(self._layout())
            if self._formation_update is not None or context.tasker.stopping:
                raise ValueError("未能保存本场换人后的编队记录。请核对游戏内编队后重新运行任务。")
            rotation.plan, rotation.used, rotation.mash_cost = plan, used, mash_cost
            rotation.clear_pending()
            if changes:
                rotation.completed += 1
                mfaalog.progress(f"羁绊换人完成，{'，'.join(changes)}，COST {cost[0]}/{cost[1]}。")
            else:
                mfaalog.progress("本轮羁绊处理完成，保持当前编队继续出击。")
        finally:
            self._discard_unpublished_formation()
            self._release_run_images()


@AgentServer.custom_action("rotate_bond_formation")
class RotateBondFormation(CustomAction):
    def run(self, context, argv):
        root, token = context_session(context)
        rotation = bond_stops.rotation(root)
        if context.tasker.stopping or not rotation or not rotation.pending or not sessions.valid(root, token, repeat=True):
            return CustomAction.RunResult(success=False)
        if sessions.restricted(root, token) or sessions.support_fallback(root, token):
            mfaalog.error("本场有编队限制或未能选到指定助战，无法安全处理羁绊。请核对游戏内的编队条件和助战设置后重试。")
            return CustomAction.RunResult(success=False)
        try:
            _RotationEdit().execute(context, rotation)
            return CustomAction.RunResult(success=True)
        except _GoalReached:
            return CustomAction.RunResult(success=False)
        except (RuntimeError, ValueError) as exc:
            mfaalog.error(f"羁绊处理已停止。{exc}")
        except Exception:
            mfaalog.diagnostic(traceback.format_exc())
            mfaalog.error("处理羁绊时发生异常，未继续出击。请在游戏中核对编队和梦火余量，使用客户端的「导出日志」反馈。")
        return CustomAction.RunResult(success=False)

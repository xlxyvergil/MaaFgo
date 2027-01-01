"""同关循环、普通结算和换人提交的交接。模拟游戏画面，不连接设备。"""
import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from formation_test_support import battle_action, formation, repeat_action
import bond_rotation_action as action
import bond_rotation_planner as planner
import bond_stop_action as guard
from battle.runtime.bond_stop_state import bond_stops
from battle.runtime.formation_session import SESSION_NODE, sessions
from battle_editor.storage import BattleStorage
from battle_editor.validation import validate_battle


def document(**options):
    return {
        "team": {"onFieldSvts": [{"svtId": 100100}, {"svtId": 100600, "supportType": "friend"}, None],
                 "backupSvts": [None, {"svtId": 100200}, None]},
        "actions": [],
        "maaBondRotation": {"enabled": True, "replaceMax": True, "replaceNine": True,
                            "servantIds": [103800, 201300, 100300], **options},
    }


def no_candidates(*, missing, **options):
    data = document(servantIds=[], **options)
    if missing:
        del data["maaBondRotation"]["servantIds"]
    return data


class RotationTests(unittest.TestCase):
    root = 98754

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.enterContext(patch.object(guard, "Path", side_effect=lambda value: Path(self.temp.name) / value))
        inventory = patch.object(planner, "_INVENTORY", Path(self.temp.name) / "unused.json")
        inventory.start()
        self.addCleanup(inventory.stop)
        self.addCleanup(bond_stops.finish, self.root)
        self.addCleanup(sessions.finish, self.root)
        self.nodes = {
            "进本流程": {"next": ["[JumpBack]进本-关闭告知弹窗", {"name": "Chaldea助战action"}]},
            guard.CONFIG_NODE: {"attach": {"native_bond_stop_mode": "off", "native_bond_stop_slot": 0}},
        }
        self.ctx = Mock(tasker=NS(stopping=False, controller=Mock()))
        self.ctx.get_hit_count.return_value = 0
        self.ctx.get_task_job.return_value = NS(job_id=self.root)
        self.ctx.get_node_data.side_effect = lambda key: self.nodes.get(key, {})
        self.ctx.override_pipeline.side_effect = lambda nodes: self.nodes.update(nodes) or True
        self.frame = np.zeros((6, 12, 3), np.uint8)

    def begin(self, **settings):
        self.token = bond_stops.begin(self.root)
        bond_stops.battle_started(self.root, 1, another_battle_planned=True)
        return bond_stops.start_rotation(self.root, document(**settings))

    def test_cn_grand_empty_slots_are_skipped_by_rotation_and_initial_reader(self):
        edit = action._RotationEdit()
        edit.context = self.ctx
        edit.sx = edit.sy = 1.0
        with patch.object(formation, "resolve_resource_package", return_value="cn"):
            edit._init_paths()
        reader = formation.FormationIdentityReader(edit.image_roots, defer_identity=True)
        marker = edit._load_named_template("battle/可选冠位从者.png")
        self.assertIsNotNone(marker)
        h, w = marker.shape[:2]
        frame = np.full((720, 1280, 3), (240, 190, 140), dtype=np.uint8)
        # 第 4 格上方的冠位角标不能使已占用位置变为空位。第 5、6 格模拟实拍偏移。
        for index, dx, dy in ((3, 20, 0), (4, 17, 104), (5, 24, 110)):
            x, y, _, _ = formation.SLOT_ROIS[index]
            frame[y + dy:y + dy + h, x + dx:x + dx + w] = marker
        self.ctx.run_recognition.return_value = None
        edit.support_marker = reader.support_marker
        edit.local_templates = {}
        layout = edit._detect_slots(frame)
        self.assertEqual([row["kind"] for row in layout], ["OTHER"] * 4 + ["EMPTY"] * 2)
        self.assertEqual([bool(reader._empty_slot_reason(frame, roi)) for roi in formation.SLOT_ROIS],
                         [False, False, False, False, True, True])
        # 隐藏从者仍优先于空位判断。
        self.ctx.run_recognition.return_value = NS(hit=True, filtered_results=[NS(box=formation.SLOT_ROIS[5])])
        self.assertTrue(edit._detect_slots(frame)[5]["hidden_servant"])

        edit.sx = edit.sy = 0.5
        small = cv2.resize(frame, (640, 360))
        self.assertEqual([edit._is_empty_slot(small, roi) for roi in formation.SLOT_ROIS],
                         [False, False, False, False, True, True])
        edit.sx = edit.sy = 1.0

        # 切换到不含国服模板的资源层时，不沿用上次的判空结果。
        with patch.object(formation, "resolve_resource_package", return_value="base"):
            edit._init_paths()
        self.assertFalse(edit._is_empty_slot(frame, formation.SLOT_ROIS[4]))
        self.assertTrue(edit._is_empty_slot(np.full_like(frame, 90), formation.SLOT_ROIS[4]))

    def test_saved_document_drives_triggered_round_only_and_then_reuses_updated_roster(self):
        store = BattleStorage(self.temp.name)
        data = document()
        saved = store.save_battle("轮换.json", data, create=True)
        self.assertEqual(store.read_battle(saved["name"])["data"], data)
        report = validate_battle(data)
        self.assertFalse(any("maaBondRotation" in row["path"] for row in report["issues"]))
        rounds = []

        def child(node, pipeline_override):
            rounds.append((node, pipeline_override))
            rotation = bond_stops.rotation(self.root)
            if len(rounds) == 1:
                with patch.object(guard, "read_bond_page", return_value=True), \
                     patch.object(guard, "read_any_bond_max", return_value=True), \
                     patch.object(guard, "read_bond_upgrade", return_value=False):
                    self.assertIsNone(guard.inspect_bond_stop(self.ctx, self.frame))
                self.assertEqual(rotation.pending, "bond_max")
                self.assertIsNone(bond_stops.get(self.root))
                self.assertFalse(bond_stops.check_skipped(self.root))
                self.assertTrue(bond_stops.observation_complete(self.root))
            elif len(rounds) == 2:
                self.assertEqual(rotation.pending, "bond_max")
                rotation.plan = planner.plan_rotation(rotation.plan, {1: (10, True), 5: (5, False)}, set(),
                                                      current_cost=(85, 118))
                rotation.completed = 1
                rotation.clear_pending()
            else:
                self.assertEqual(planner.rotation_slots(rotation.plan)[1], 103800)
                self.assertEqual(guard._settings(self.ctx), ("off", 0, False))
                self.assertIsNone(guard.inspect_bond_stop(self.ctx, self.frame))
            return NS(status=NS(succeeded=True, failed=False), entry=node)

        self.ctx.run_task.side_effect = child
        argv = NS(node_name=repeat_action._NODE_REPEAT,
                  custom_action_param={"battle_count": 3, "chaldea_import_source": saved["path"]})
        self.assertTrue(repeat_action.AutoBattleRepeatAction().run(self.ctx, argv).success)
        self.assertEqual(len(rounds), 3)
        first, second, last = [r[1] for r in rounds]
        self.assertNotIn("进本-队伍确认", first)
        self.assertTrue(first["结算-羁绊满停止"]["enabled"])
        self.assertTrue(first["羁绊换人-退出连续出击"]["enabled"])
        self.assertEqual(second["羁绊换人-等待助战"]["anchor"]["羁绊换人助战"], "Chaldea助战action")
        self.assertEqual(second["进本-队伍确认"]["next"], ["羁绊换人-调整编队"])
        self.assertEqual(last["执行进本"]["next"], ["连续出击-进本轮询"])
        self.assertNotIn("羁绊换人-退出连续出击", last)
        self.assertIsNone(bond_stops.rotation(self.root))
        self.assertEqual(store.read_battle(saved["name"])["data"], data)

    def test_empty_or_missing_candidates_save_and_preserve_both_repeat_stop_rules(self):
        store = BattleStorage(self.temp.name)
        self.nodes[guard.CONFIG_NODE]["attach"].update(native_bond_stop_mode="all", native_bond_nine_enabled=True)
        for missing, reason in [(False, "bond_max"), (True, "bond_nine")]:
            with self.subTest(missing=missing, reason=reason):
                self.nodes.pop("bbc弹窗信息输出", None)
                data = no_candidates(missing=missing, replaceMax=False, replaceNine=False, slots=[])
                self.assertFalse(any("maaBondRotation" in row["path"] for row in validate_battle(data)["issues"]))
                saved = store.save_battle(f"无候选-{reason}.json", data, create=True)
                self.assertEqual(store.read_battle(saved["name"])["data"], data)
                arg = NS(node_name=repeat_action._NODE_REPEAT, custom_action_param={
                    "battle_count": 2, "chaldea_import_source": saved["path"]})
                self.ctx.run_task.reset_mock()
                self.ctx.run_task.side_effect = lambda *args, **kwargs: guard.inspect_bond_stop(self.ctx, self.frame)
                with patch.object(guard, "read_bond_page", return_value=reason == "bond_max"), \
                     patch.object(guard, "read_any_bond_max", return_value=True), \
                     patch.object(guard, "read_bond_upgrade", return_value=True), \
                     patch.object(guard, "read_bond_nine", return_value=True), \
                     patch.object(repeat_action, "save_bond_stop", side_effect=lambda ctx: bond_stops.get(self.root)), \
                     patch.object(repeat_action.mfaalog, "progress") as progress:
                    self.assertTrue(repeat_action.AutoBattleRepeatAction().run(self.ctx, arg).success)
                self.ctx.run_task.assert_called_once()
                self.assertNotIn("羁绊换人-退出连续出击", self.ctx.run_task.call_args.kwargs["pipeline_override"])
                self.assertEqual(bond_stops.get(self.root).reason, reason)
                self.assertIsNone(bond_stops.rotation(self.root))
                self.assertFalse(any("启用满羁绊自动换人" in str(c) for c in progress.call_args_list))
                self.assertIn("累计完成1场", self.nodes["bbc弹窗信息输出"]["focus"]["Node.Recognition.Starting"])

    def test_only_count_the_current_settled_bond_stop(self):
        for reason, battle, expected in (("bond_max", 1, 1), ("bond_nine", 2, 2),
                                         ("bond_upgrade_unconfirmed", 2, 2), ("bond_cap_review", 2, 2),
                                         ("bond_check_unconfirmed", 2, 2), ("unknown", 2, 1), ("bond_max", 3, 1)):
            with self.subTest(reason=reason, battle=battle):
                self.nodes.pop("bbc弹窗信息输出", None)
                arg = NS(node_name=repeat_action._NODE_REPEAT, custom_action_param={"battle_count": 3})
                self.ctx.run_task.return_value = NS(status=NS(succeeded=True, failed=False))
                stopped = NS(reason=reason, battle=battle, display=lambda: "stopped")
                with patch.object(bond_stops, "get", side_effect=[None, stopped, stopped]), \
                     patch.object(repeat_action, "save_bond_stop", return_value=stopped):
                    result = repeat_action.AutoBattleRepeatAction().run(self.ctx, arg)
                self.assertEqual(result.success, reason in {"bond_max", "bond_nine"})
                msg = self.nodes["bbc弹窗信息输出"]["focus"]["Node.Recognition.Starting"]
                self.assertIn(f"累计完成{expected}场", msg)

    def test_invalid_candidate_data_is_rejected_before_repeat(self):
        for ids in [None, "", [False], [0]]:
            with self.subTest(ids=ids):
                data = document(servantIds=ids)
                self.assertIn("invalid_bond_rotation", {row["code"] for row in validate_battle(data)["issues"]})
                arg = NS(node_name=repeat_action._NODE_REPEAT, custom_action_param={
                    "battle_count": 2, "chaldea_share": data})
                self.assertFalse(repeat_action.AutoBattleRepeatAction().run(self.ctx, arg).success)
                self.ctx.run_task.assert_not_called()
                self.assertIsNone(bond_stops.rotation(self.root))

    def test_max_can_be_confirmed_after_upgrade_overlay_in_the_same_settlement(self):
        rotation = self.begin(replaceNine=False)
        with patch.object(guard, "read_bond_page", side_effect=[False, True, True]), \
             patch.object(guard, "read_bond_upgrade", return_value=True), \
             patch.object(guard, "read_any_bond_max", side_effect=[False, True]), \
             patch.object(guard, "_save_evidence"):
            self.assertIsNone(guard.inspect_bond_stop(self.ctx, self.frame))
            self.assertIsNotNone(bond_stops.deferred(self.root))
            self.assertEqual(rotation.pending, "")
            self.assertIsNone(guard.inspect_bond_stop(self.ctx, self.frame))
            self.assertEqual(rotation.pending, "")
            self.assertIsNone(guard.inspect_bond_stop(self.ctx, self.frame))
            self.assertEqual(rotation.pending, "bond_max")
            self.assertIsNone(bond_stops.get(self.root))

    def test_missing_main_equip_prevents_confirmation_even_if_cost_is_unchanged(self):
        rotation = self.begin()
        rotation.plan["team"]["onFieldSvts"][0]["equip1"] = {"id": 930001}
        edit = action._RotationEdit()
        edit.context = self.ctx
        edit.controller = self.ctx.tasker.controller
        edit.grand_class, edit.region, edit.equip_team_dirs = "", "CN", []
        edit.equip_team_templates = {}
        edit._prepare_target_templates = Mock()
        edit._load_equip_template = Mock(return_value=("equip", self.frame))
        edit._equip_matches_slot_stable = Mock(side_effect=[(True, None), (False, None)])
        edit._cost = Mock(return_value=(85, 118))
        edit._replace_local_servants = Mock(return_value=True)
        edit._detect_slots_stable = lambda: edit.expected
        with patch.object(action, "inspect_bonds", return_value={1: (10, True), 5: (1, False)}):
            with self.assertRaisesRegex(ValueError, "主礼装"):
                edit._replace(rotation.plan, rotation)
        self.assertFalse(rotation.used)
        self.assertEqual(edit._equip_matches_slot_stable.call_count, 2)

    def test_selected_slots_map_around_support_and_deferred_max_ignores_other_columns(self):
        rotation = self.begin(slots=[2, 5], replaceNine=False)
        bond_stops.set_formation(self.root, [dict(slot=i, status="identified", is_support=i == 2)
                                            for i in range(1, 7)])
        self.assertEqual(guard._settings(self.ctx), ("slots", (2, 5), False))
        bond_stops.defer(self.root, self.token, message="升级展示", image=self.frame)
        hits = {"羁绊结算-页面", "羁绊结算-第1栏MAX", "羁绊结算-任意MAX"}
        self.ctx.run_recognition.side_effect = lambda name, img: NS(hit=name in hits)
        with patch.object(guard, "read_any_bond_max") as whole:
            self.assertIsNone(guard.inspect_bond_stop(self.ctx, self.frame))
            self.assertEqual(rotation.pending, "")
            self.assertTrue(Path(bond_stops.max_snapshot(self.root).screenshot_path).is_file())
            hits.add("羁绊结算-第4栏MAX")
            self.assertIsNone(guard.inspect_bond_stop(self.ctx, self.frame))
            self.assertEqual(rotation.pending, "bond_max")
            whole.assert_not_called()
        checked = [c.args[0] for c in self.ctx.run_recognition.call_args_list if "MAX" in c.args[0]]
        self.assertEqual(checked, ["羁绊结算-第4栏MAX", "羁绊结算-任意MAX", "羁绊结算-第4栏MAX"])

    def test_short_party_only_checks_confirmed_selected_cards(self):
        rotation = self.begin(slots=[2, 5])
        bond_stops.set_formation(self.root, [
            dict(slot=i, status="identified" if i in [1, 2, 5] else "empty", is_support=i == 2)
            for i in range(1, 7)])
        self.assertEqual(guard._settings(self.ctx), ("short", (2, 5), True))
        bond_stops.defer(self.root, self.token, message="升级展示", image=self.frame)
        hits = {"羁绊结算-页面", "羁绊结算-第1栏MAX", "羁绊结算-任意MAX",
                "羁绊结算-第1栏卡底", "羁绊结算-第3栏卡底",
                "羁绊结算-第2栏空位", "羁绊结算-第4栏空位", "羁绊结算-第5栏空位"}
        self.ctx.run_recognition.side_effect = lambda name, img: NS(hit=name in hits)
        self.assertIsNone(guard.inspect_bond_stop(self.ctx, self.frame))
        self.assertEqual(rotation.pending, "")
        hits.add("羁绊结算-第3栏MAX")
        self.assertIsNone(guard.inspect_bond_stop(self.ctx, self.frame))
        self.assertEqual(rotation.pending, "bond_max")

    def test_only_support_and_empty_selected_never_trigger_or_open_details(self):
        rotation = self.begin(slots=[2, 3, 6])
        bond_stops.set_formation(self.root, [
            dict(slot=i, status="identified" if i in [1, 2, 5] else "empty", is_support=i == 2)
            for i in range(1, 7)])
        self.assertEqual(guard._settings(self.ctx), ("off", 0, False))
        self.assertIsNone(guard.inspect_bond_stop(self.ctx, self.frame))
        self.ctx.run_recognition.assert_called_once_with("羁绊结算-页面", self.frame)
        with patch.object(action, "inspect_bonds") as read:
            self.assertEqual(action._RotationEdit()._replace(rotation.plan, rotation)[2], [])
            read.assert_not_called()

    def test_only_selected_own_members_checked_when_level_nine_panel_does_not_identify_slot(self):
        rotation = self.begin(slots=[2, 5])
        edit = action._RotationEdit()
        edit.context, edit.controller = self.ctx, self.ctx.tasker.controller
        edit._cost = Mock()
        edit._replace_local_servants = Mock()
        with patch.object(action, "inspect_bonds", return_value={5: (8, False)}) as read:
            result = edit._replace(rotation.plan, rotation)
            self.assertEqual(read.call_args.args[1], [5])
        self.assertEqual(result[:3], (rotation.plan, set(), []))
        edit._cost.assert_not_called()
        edit._replace_local_servants.assert_not_called()

    def test_nine_only_rotation_on_first_battle_and_stop_on_last(self):
        rotation = self.begin(replaceMax=False)
        self.nodes[guard.CONFIG_NODE]["attach"].update(native_bond_stop_mode="all", native_bond_nine_enabled=True)
        with patch.object(guard, "read_bond_page", return_value=False), \
             patch.object(guard, "read_bond_upgrade", return_value=True), \
             patch.object(guard, "read_bond_nine", return_value=True), \
             patch.object(guard, "read_any_bond_max") as read_max:
            self.assertIsNone(guard.inspect_bond_stop(self.ctx, self.frame))
            self.assertEqual(rotation.pending, "bond_nine")
            self.assertIsNotNone(guard.NativeBondUpgradeContinue().analyze(self.ctx, NS()))
            self.assertIsNone(bond_stops.get(self.root))
            bond_stops.battle_started(self.root, 2, another_battle_planned=False)
            rotation.clear_pending()
            self.assertEqual(guard.inspect_bond_stop(self.ctx, self.frame).reason, "bond_nine")
            self.assertEqual(rotation.pending, "")
            read_max.assert_not_called()

    def test_single_battle_and_disabled_keep_first_entry_and_never_reenter(self):
        for enabled in (True, False):
            self.ctx.run_task.reset_mock()
            self.ctx.run_task.return_value = NS(status=NS(succeeded=True, failed=False))
            arg = NS(node_name=repeat_action._NODE_REPEAT, custom_action_param={
                "battle_count": 1, "chaldea_share": document(enabled=enabled)})
            self.assertTrue(repeat_action.AutoBattleRepeatAction().run(self.ctx, arg).success)
            self.ctx.run_task.assert_called_once()
            self.assertEqual(self.ctx.run_task.call_args.args, ("原生自动战斗调度",))
            self.assertNotIn("执行进本", self.ctx.run_task.call_args.kwargs["pipeline_override"])
            self.assertIsNone(bond_stops.rotation(self.root))

    def test_bbc_warns_and_continues_converting_the_original_plan(self):
        import chaldea
        for data, warns in [(document(), True), (no_candidates(missing=True), False),
                            (no_candidates(missing=False), False)]:
            with self.subTest(settings=data["maaBondRotation"]), \
                 patch.object(chaldea, "fetch_share_data", return_value=(data, "1", "local")), \
                 patch.object(chaldea, "chaldea_to_bbc", return_value={"test": True}) as convert, \
                 patch.object(chaldea.mfaalog, "warning") as warning:
                output = chaldea.fetch_and_convert("fixture", output_dir=self.temp.name)
                self.assertTrue((Path(self.temp.name) / output).is_file())
                convert.assert_called_once_with(data)
                self.assertEqual("满羁绊自动换人" in str(warning.call_args_list), warns)

    def test_other_tasks_keep_stop_options_and_warn_once(self):
        bond_stops.begin(self.root)
        self.nodes[guard.CONFIG_NODE]["attach"] = {"native_bond_stop_mode": "all", "native_bond_nine_enabled": True}
        arg = NS(node_name="原生自动战斗入口", custom_action_param={"chaldea_share": document()})
        with patch.object(battle_action, "AutoBattleRuntime") as runtime, \
             patch.object(battle_action, "inspect_victory_settlement"), \
             patch.object(battle_action.mfaalog, "warning") as warning:
            runtime.return_value.run.return_value = NS(ok=True, reason="victory", turns=1)
            for missing in (False, True):
                empty = NS(node_name=arg.node_name, custom_action_param={"chaldea_share": no_candidates(missing=missing)})
                self.assertTrue(battle_action.AutoBattleAction().run(self.ctx, empty).success)
            self.assertNotIn("满羁绊自动换人", str(warning.call_args_list))
            for _ in range(2):
                self.assertTrue(battle_action.AutoBattleAction().run(self.ctx, arg).success)
            self.assertEqual(sum("已忽略方案" in str(c) for c in warning.call_args_list), 1)
        self.assertEqual(guard._settings(self.ctx), ("all", 1, True))
        self.assertIsNone(bond_stops.rotation(self.root))

    def test_support_fallback_warns_once_without_running_or_downloading_the_discarded_plan(self):
        import chaldea
        bond_stops.begin(self.root)
        token = sessions.begin(self.root)
        self.nodes[SESSION_NODE] = {"attach": {"session_id": token}}
        sessions.set_support_fallback(self.root, token, True)
        data = document()
        data["actions"] = [{"bad": "never execute this plan"}]
        store = BattleStorage(self.temp.name)
        store.save_battle("轮换.json", data, create=True)
        arg = NS(node_name="原生自动战斗入口", custom_action_param={})
        with patch.object(battle_action, "AutoBattleRuntime") as runtime, \
             patch.object(battle_action, "inspect_victory_settlement"), \
             patch.object(battle_action, "_build_plan_and_roster_from_share") as convert, \
             patch.object(chaldea, "CACHE_DIR", store.battle_dir), \
             patch.object(chaldea, "fetch_team_by_id") as download, \
             patch.object(battle_action.mfaalog, "warning") as warning:
            runtime.return_value.run.return_value = NS(ok=True, reason="victory", turns=1)
            for param in ({"chaldea_import_source": "123456"},
                          {"chaldea_share": document(enabled=False)},
                          {"chaldea_share": no_candidates(missing=False)},
                          {"chaldea_share": {"team": data["team"]}}):
                arg.custom_action_param = param
                self.assertTrue(battle_action.AutoBattleAction().run(self.ctx, arg).success)
            self.assertNotIn("满羁绊自动换人", str(warning.call_args_list))
            arg.custom_action_param = {"chaldea_import_source_file": "轮换.json"}
            with patch.object(battle_action, "try_read_cached_share",
                              wraps=chaldea.try_read_cached_share) as read:
                for _ in range(2):
                    self.assertTrue(battle_action.AutoBattleAction().run(self.ctx, arg).success)
                read.assert_called_once_with("轮换.json")
            self.assertEqual(sum("已忽略方案" in str(c) for c in warning.call_args_list), 1)
            download.assert_not_called()
            convert.assert_not_called()
            self.assertIsNone(runtime.call_args.args[2].plan)
        self.assertIsNone(bond_stops.rotation(self.root))

    def test_used_candidates_and_live_recheck_with_real_formation_handoff(self):
        # 旧文件的手填上限低于两次换人后的实际费用，均应以游戏显示的 118 为准。
        rotation = self.begin(costLimit=70)
        original = copy.deepcopy(rotation.plan)
        self.nodes[SESSION_NODE] = {"attach": {"session_id": sessions.begin(self.root, repeat=True)}}
        session = self.nodes[SESSION_NODE]["attach"]["session_id"]
        bond_stops.request_rotation(self.root, self.token, "bond_nine")
        sessions.battle_started(self.root, session, 2)
        bond_stops.battle_started(self.root, 2, another_battle_planned=True)
        edit = action._RotationEdit()
        edit._wait_initial_load = Mock(return_value=True)
        edit._init_scale = Mock(return_value=self.frame)
        edit._wait_for_formation_page = Mock(return_value="confirm")
        edit._open_initial_configuration = Mock(return_value="edit")
        edit._confirmed_now = Mock(return_value=True)
        edit._read_cost_consistent = Mock(side_effect=[(85, 118), (76, 118), (76, 118), (76, 118), (72, 118)])
        edit._run_pipeline = Mock(return_value=True)
        edit._confirm_formation_change_if_present = Mock()
        edit._detect_slots_stable = lambda: [dict(row, score=.99) for row in edit.expected]
        edit._replace_local_servants = Mock(return_value=True)
        with patch.object(action, "inspect_bonds", side_effect=[
                {1: (8, False), 5: (9, False)}, {5: (10, True)}, {5: (1, False)},
                {1: (10, True), 5: (2, False)}, {1: (2, False)}]) as read:
            edit.execute(self.ctx, rotation)
            self.assertEqual(planner.rotation_slots(rotation.plan), {1: 100100, 5: 201300})
            self.assertEqual(sessions.read(self.root, session)[0].slots[4].servant_id, "201300")
            self.assertTrue(bond_stops.request_rotation(self.root, self.token, "bond_max"))
            bond_stops.battle_started(self.root, 3, another_battle_planned=False)
            sessions.battle_started(self.root, session, 3)
            edit.execute(self.ctx, rotation)
            self.assertEqual([call.args[1] for call in read.call_args_list], [[1, 5], [5], [5], [1, 5], [1]])
        self.assertEqual(rotation.completed, 2)
        self.assertEqual(rotation.plan["maaBondRotation"], original["maaBondRotation"])
        self.assertEqual(rotation.pending, "")
        self.assertEqual(planner.rotation_slots(rotation.plan), {1: 100300, 5: 201300})
        self.assertTrue({100100, 100200, 103800, 201300, 100300} <= rotation.used)
        self.assertEqual(rotation.plan["team"]["onFieldSvts"][1], original["team"]["onFieldSvts"][1])

    def test_candidate_shortage_does_not_touch_game_or_publish_changes(self):
        rotation = self.begin(servantIds=[100100])
        edit = action._RotationEdit()
        edit.context = self.ctx
        edit.controller = self.ctx.tasker.controller
        edit.grand_class, edit.region = "", "CN"
        edit._cost = Mock(return_value=(85, 118))
        edit._replace_local_servants = Mock()
        with patch.object(action, "inspect_bonds", return_value={1: (10, True), 5: (1, False)}):
            with self.assertRaisesRegex(ValueError, "可用候选"):
                edit._replace(rotation.plan, rotation)
        edit._replace_local_servants.assert_not_called()
        self.assertEqual(rotation.used, set())
        self.assertEqual(rotation.completed, 0)

    def _cost_edit(self, *costs):
        edit = action._RotationEdit()
        edit.context, edit.controller = self.ctx, self.ctx.tasker.controller
        edit.grand_class, edit.region = "", "CN"
        edit._prepare_target_templates = Mock()
        edit._detect_slots_stable = lambda: edit.expected
        edit._read_cost_consistent = Mock(side_effect=costs)
        edit._replace_local_servants = Mock(return_value=True)
        return edit

    def test_slot_six_unexpected_cost_warns_and_keeps_verified_replacement(self):
        # 第 47 场，太空伊什塔尔 → 阿尔托莉雅〔Alter〕，实测比预计多释放 12 点。
        rotation = self.begin(slots=[6], servantIds=[100200])
        rotation.plan["team"]["backupSvts"] = [None, None, {"svtId": 1100900}]
        edit = self._cost_edit((100, 112), (84, 112))
        with patch.object(action, "inspect_bonds", return_value={6: (4, False)}), \
             patch.object(action.mfaalog, "warning") as warn:
            plan, used, changes, cost, _ = edit._replace(rotation.plan, rotation, checked={6: (9, False)})
        self.assertEqual(planner.rotation_slots(plan)[6], 100200)
        self.assertIn(100200, used)
        self.assertEqual(len(changes), 1)
        self.assertEqual(cost, (84, 112))
        warn.assert_called_once()
        for text in ("第6号位", "100/112", "96/112", "84/112"):
            self.assertIn(text, warn.call_args.args[0])

    def test_replans_remaining_slot_with_actual_spend_and_limit(self):
        # 原计划先释放 4 点再换上 16 费候选。实测未省下费用或上限降低，都只能换低费候选。
        for actual in [(112, 112), (108, 108)]:
            with self.subTest(actual=actual):
                rotation = self.begin(servantIds=[100300, 100600, 103800])
                edit = self._cost_edit((112, 112), actual, (actual[0] - 9, actual[1]))
                with patch.object(action, "inspect_bonds", side_effect=[{1: (4, False)}, {5: (2, False)}]), \
                     patch.object(action.mfaalog, "warning") as warn:
                    plan, _, _, cost, _ = edit._replace(rotation.plan, rotation, checked={1: (10, True), 5: (9, False)})
                self.assertEqual(planner.rotation_slots(plan), {1: 100300, 5: 103800})
                self.assertEqual(cost, (actual[0] - 9, actual[1]))
                warn.assert_called_once()

    def test_unreadable_or_over_limit_cost_stops_before_another_candidate(self):
        for actual, message in [(None, "未能确认游戏内"), ((113, 112), "113/112.*超过")]:
            with self.subTest(actual=actual):
                rotation = self.begin()
                edit = self._cost_edit((100, 112), actual)
                with patch.object(action, "inspect_bonds", return_value={1: (10, True)}), \
                     patch.object(action.mfaalog, "warning") as warn, self.assertRaisesRegex(ValueError, message):
                    edit._replace(rotation.plan, rotation, checked={1: (10, True)})
                edit._replace_local_servants.assert_called_once_with(indices=[0])
                warn.assert_not_called()
                self.assertFalse(rotation.used)

    def test_pending_cannot_bypass_formation_and_wrong_task_is_not_a_trigger(self):
        rotation = self.begin()
        self.assertFalse(bond_stops.request_rotation(self.root, "stale", "bond_nine"))
        self.assertEqual(rotation.pending, "")
        self.assertTrue(bond_stops.request_rotation(self.root, self.token, "bond_max"))
        with patch.object(battle_action, "AutoBattleRuntime") as runtime:
            result = battle_action.AutoBattleAction().run(self.ctx, NS(custom_action_param="{}"))
            self.assertFalse(result.success)
            runtime.assert_not_called()

    def test_bound_actor_is_not_silently_reassigned(self):
        data = document()
        data["actions"] = [{"type": "skill", "svt": 0, "skill": 0,
                            "actor": {"initialSlot": 0, "svtId": 100100}}]
        with self.assertRaisesRegex(ValueError, "绑定了原从者"):
            action._check_bound_actions(data, {1})
        action._check_bound_actions(data, {5})

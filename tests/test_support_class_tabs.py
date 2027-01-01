"""MIX searches every support slot without weakening servant filters; no device."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_support_fallback import Context
import support_action as support
from battle_editor.storage import BattleStorage
from battle_editor.validation import validate_battle
from chaldea.bbc_formatter import chaldea_to_bbc

ROOT = Path(__file__).resolve().parents[1]
FLAG = "search_all_support_slots"


class SupportClassTabSelectorTests(unittest.TestCase):
    def test_default_keeps_specific_class_all_and_other_tabs(self):
        for attach in ({}, {FLAG: False}):
            for name, filter_value, expected in (
                ("剑士", "def", (159, 130)), ("OTHER", "def", (629, 130)),
                ("未知职介", "def", (629, 130)), ("剑士", "all", (91, 130)),
                ("", "def", None),
            ):
                with self.subTest(attach=attach, name=name, filter_value=filter_value):
                    self.assertEqual(support._support_class_tab(attach, name, filter_value), expected)

    def test_only_explicit_true_enables_mix_and_overrides_all_filter(self):
        for filter_value in ("def", "all"):
            self.assertEqual(support._support_class_tab({FLAG: True}, "OTHER", filter_value), (698, 130))
        for value in (None, "true", "false", 1, 0, [], {}):
            with self.subTest(value=value):
                self.assertEqual(support._support_class_tab({FLAG: value}, "剑士", "def"), (159, 130))

    def test_any_preserves_current_tab_even_when_mix_is_enabled(self):
        for attach in ({}, {FLAG: False}, {FLAG: True}):
            for filter_value in ("def", "all"):
                self.assertIsNone(support._support_class_tab(attach, "any", filter_value))


class SupportClassTabActionTests(unittest.TestCase):
    def setUp(self):
        self.context = Context(enabled=False)
        self.addCleanup(support.sessions.stop_owner, "")
        self.action = support.SupportAction()
        image = object()
        self.servant_map = {"1000200": {"id": 1000200, "class": "alterego", "images": ["test.png"]},
                            "test": {"images": ["test.png"]}}
        for name, value in {
            "_get_servant_map": self.servant_map,
            "_get_detector": NS(detect=Mock(return_value=[(0, 180, 100, 280, .99)])),
            "_init_scale": None, "_tap": None, "_swipe": None,
            "_shot_base": image, "_ref_shift": (0, 0), "_match_servant": True,
            "_match_ce": True, "_match_np": True, "_match_level": True, "_match_fen": True,
            "_check_active_skills": True, "_match_passive": True,
            "_ensure_skill_view": image, "_restore_active_skill_view": True,
            "_is_grand_row": True, "_match_bond": True, "_record_selected_support": None,
        }.items():
            setattr(self.action, name, Mock(return_value=value))
        self.action._ensure_skill_view.side_effect = lambda _context, _controller, _directory, _origins, _target, frame: frame
        for name in ("time.sleep", "mfaalog.info", "mfaalog.error"):
            mock = patch("support_action." + name)
            mock.start()
            self.addCleanup(mock.stop)

    def run_search(self, *, chaldea=False):
        return self.action.run(self.context, NS(
            node_name="Chaldea助战action" if chaldea else "助战action",
            custom_action_param='{"source_mode":"chaldea"}' if chaldea else "{}"))

    def share(self, *, any_servant=False):
        friend = {"supportType": "friend", "grandSvt": True,
                  "skillLvs": [10] * 3, "appendLvs": [0, 10, 0, 0, 10],
                  "lv": 100, "tdLv": 5,
                  "equip1": {"id": 9400480}, "equip3": {"id": 9400340},
                  "classBoardData": {"grandBondEquipSkillChange": True}}
        if not any_servant:
            friend["svtId"] = 1000200
        return {"team": {"onFieldSvts": [friend], "backupSvts": []}, "actions": []}

    def test_custom_explicit_flag_selects_mix_but_keeps_identity_checks(self):
        self.context.attach.update({FLAG: True, "class_all": "all"})
        self.assertTrue(self.run_search().success)
        controller = self.context.tasker.controller
        self.assertEqual(self.action._tap.call_args_list,
                         [call(controller, 698, 130)] * 3 + [call(controller, 50, 230)])
        # 每次识别对两帧各判一次。
        self.assertEqual(self.action._match_servant.call_count, 2)
        self.assertEqual(self.action._match_np.call_args.args[-1], 1)
        self.assertEqual(self.action._match_level.call_args.args[-1], 1)
        self.action._ensure_skill_view.assert_not_called()
        self.action._check_active_skills.assert_not_called()

    def test_normal_search_uses_shorter_recheck_only_after_successful_swipe(self):
        self.context.attach["max_swipes_before_refresh"] = 2
        self.action._swipe.side_effect = [False, True]
        self.action._match_servant.side_effect = [False] * 6 + [True, True]
        with patch.object(self.action, "_shot_frames", wraps=self.action._shot_frames) as shots:
            self.assertTrue(self.run_search().success)
        self.assertEqual([c.kwargs["after_swipe"] for c in shots.call_args_list], [False, False, True, False])
        self.assertEqual(self.action._shot_base.call_count, 8)
        self.assertEqual(self.context.entries, ["助战刷新"])

    def test_chaldea_attach_selects_mix_and_preserves_all_friend_requirements(self):
        self.context.attach.update({FLAG: True, "chaldea_enabled": True, "chaldea_import_source": "fixture"})
        with patch.object(support, "fetch_share_data", return_value=(self.share(), None, None)), \
                patch.object(support.os.path, "isfile", return_value=True):
            self.assertTrue(self.run_search(chaldea=True).success)
        self.assertEqual(self.action._tap.call_args_list[:3],
                         [call(self.context.tasker.controller, 698, 130)] * 3)
        self.assertEqual(self.action._match_servant.call_count, 2)
        self.assertEqual(self.action._check_active_skills.call_args.args[-1], [10] * 3)
        self.assertEqual(self.action._match_np.call_args.args[-1], 5)
        self.assertEqual(self.action._match_level.call_args.args[-1], 100)
        self.assertEqual(self.action._match_passive.call_args.args[-1], [0, 10, 0, 0, 10])
        self.assertEqual([item.args[-2] for item in self.action._ensure_skill_view.call_args_list],
                         ["active", "passive"])
        self.action._restore_active_skill_view.assert_called_once_with(self.context)
        self.assertEqual(self.action._match_bond.call_args.args[-1], "50np")
        self.assertEqual(self.action._match_ce.call_count, 4)
        self.assertEqual(list(dict.fromkeys(item.args[-2] for item in self.action._match_ce.call_args_list)),
                         list(support.CE_ANCHOR_GRAND))

    def test_only_rows_matching_both_equips_and_bond_need_level_ocr(self):
        self.context.attach.update(chaldea_enabled=True, chaldea_import_source="fixture")
        # 每帧第一行缺少要求的礼装，第二行羁绊效果不符，第三行才需读取等级。
        rows = [(0, y, 100, y + 100, .99) for y in (180, 350, 520)]
        self.action._get_detector.return_value.detect.return_value = rows
        self.action._match_ce.side_effect = lambda _img, _dir, _x, y, *_: y != 180
        self.action._match_bond.side_effect = lambda _img, _x, y, *_: y != 350
        with patch.object(support, "fetch_share_data", return_value=(self.share(), None, None)), \
                patch.object(support.os.path, "isfile", return_value=True):
            self.assertTrue(self.run_search(chaldea=True).success)
        self.assertEqual([c.args[2:] for c in self.action._match_level.call_args_list],
                         [(520, 100), (520, 100)])
        self.assertEqual(self.action._tap.call_args.args[-2:], (50, 570))

    def test_chaldea_without_flag_keeps_extra_class_tab(self):
        self.context.attach.update(chaldea_enabled=True, chaldea_import_source="fixture")
        with patch.object(support, "fetch_share_data", return_value=(self.share(), None, None)), \
                patch.object(support.os.path, "isfile", return_value=True):
            self.assertTrue(self.run_search(chaldea=True).success)
        self.assertEqual(self.action._tap.call_args_list[:3],
                         [call(self.context.tasker.controller, 629, 130)] * 3)

    def test_editor_class_filter_survives_save_and_selects_only_requested_tab(self):
        self.context.attach["chaldea_enabled"] = True
        for grand, value, mix, tab in (
            (False, "all", False, "ALL"), (True, "all", False, "ALL"),
            (False, "def", False, "OTHER"), (True, "all", True, "MIX"),
        ):
            with self.subTest(grand=grand, value=value, mix=mix), tempfile.TemporaryDirectory() as folder:
                friend = {"supportType": "friend", "svtId": 1000200, "grandSvt": grand,
                          "supportClassFilter": value, "skillLvs": [10, 0, 0]}
                data = {"team": {"onFieldSvts": [{"svtId": 100100}, None, None], "backupSvts": [friend, None, None]},
                        "actions": []}
                report = validate_battle(data)
                self.assertTrue(report["valid"], report)
                self.assertNotIn("preserved_field", {issue["code"] for issue in report["issues"]})
                store = BattleStorage(folder)
                saved = store.save_battle("职介筛选.json", data, create=True)
                self.assertEqual(store.read_battle(saved["name"])["data"], data)
                self.context.attach.update(chaldea_import_source=str(store.battle_dir / saved["name"]),
                                           search_all_support_slots=mix)
                self.action._tap.reset_mock()
                self.action._match_servant.reset_mock()
                self.action._check_active_skills.reset_mock()
                self.assertTrue(self.run_search(chaldea=True).success)
                controller = self.context.tasker.controller
                self.assertEqual(self.action._tap.call_args_list,
                                 [call(controller, *support.CLASS_TABS[tab])] * 3 + [call(controller, 50, 230)])
                self.action._match_servant.assert_called()
                self.assertEqual(self.action._check_active_skills.call_args.args[-1], [10, 0, 0])

    def test_invalid_class_filter_is_reported_and_bbc_cannot_drop_all(self):
        data = self.share()
        friend = data["team"]["onFieldSvts"][0]
        friend["supportClassFilter"] = "mix"
        self.assertIn("invalid_support_class_filter", {i["code"] for i in validate_battle(data)["issues"]})
        with self.assertRaisesRegex(ValueError, "职介筛选"):
            support.build_support_criteria(data, self.servant_map)
        friend["supportClassFilter"] = "all"
        with self.assertRaisesRegex(ValueError, "ALL"):
            chaldea_to_bbc(data)

    def test_chaldea_any_friend_keeps_current_tab_with_flag(self):
        self.context.attach.update({FLAG: True, "chaldea_enabled": True, "chaldea_import_source": "fixture"})
        data = self.share(any_servant=True)
        data["team"]["onFieldSvts"][0]["supportClassFilter"] = "all"
        with patch.object(support, "fetch_share_data", return_value=(data, None, None)), \
                patch.object(support.os.path, "isfile", return_value=True):
            self.assertTrue(self.run_search(chaldea=True).success)
        self.assertEqual(self.action._tap.call_args_list, [call(self.context.tasker.controller, 50, 230)])
        self.action._match_servant.assert_not_called()
        self.action._check_active_skills.assert_not_called()
        self.action._match_passive.assert_not_called()
        self.action._ensure_skill_view.assert_not_called()
        self.assertEqual(self.action._match_ce.call_count, 4)
        self.assertEqual(self.action._match_bond.call_args.args[-1], "50np")

    def test_custom_any_keeps_current_tab_with_flag(self):
        self.context.attach.update({FLAG: True, "class_name": "any", "class_all": "all"})
        self.assertTrue(self.run_search().success)
        self.assertEqual(self.action._tap.call_args_list, [call(self.context.tasker.controller, 50, 230)])
        self.action._match_servant.assert_not_called()

    def test_mix_does_not_accept_wrong_servant_before_matching_entry(self):
        self.context.attach[FLAG] = True
        self.action._get_detector.return_value.detect.return_value.append((0, 200, 100, 300, .99))
        self.action._match_servant.side_effect = lambda _image, _dir, _x, y, *_: y == 200
        self.assertTrue(self.run_search().success)
        self.assertEqual(self.action._tap.call_args_list[-1], call(self.context.tasker.controller, 50, 250))
        # 两个条目 × 两帧各判一次。
        self.assertEqual(self.action._match_np.call_count, 2)

    def test_passive_candidates_share_one_frame_and_keep_list_order(self):
        self.context.attach.update(chaldea_enabled=True, chaldea_import_source="fixture")
        self.action._get_detector.return_value.detect.return_value.append((0, 380, 100, 480, .99))
        active, passive = object(), object()
        self.action._shot_base.return_value = active
        self.action._ensure_skill_view.side_effect = [active, passive]
        self.action._match_passive.side_effect = lambda _image, _x, y, *_: y == 380
        with patch.object(support, "fetch_share_data", return_value=(self.share(), None, None)), \
                patch.object(support.os.path, "isfile", return_value=True):
            self.assertTrue(self.run_search(chaldea=True).success)
        # 两帧是同一屏, 同一行会被两帧各判一次; 这里按列表顺序去重核对。
        self.assertEqual(list(dict.fromkeys(item.args[:3] for item in self.action._check_active_skills.call_args_list)),
                         [(active, 0, 180), (active, 0, 380)])
        self.assertEqual(list(dict.fromkeys(item.args[:3] for item in self.action._match_passive.call_args_list)),
                         [(passive, 0, 180), (passive, 0, 380)])
        self.action._restore_active_skill_view.assert_called_once_with(self.context)
        # 两次截图 + 每帧各判一次。
        self.assertEqual(self.action._shot_base.call_count, 2)
        self.assertEqual(self.action._match_servant.call_count, 4)
        self.assertEqual(self.action._tap.call_args.args[-2:], (50, 430))

    def test_passive_selection_keeps_winning_rows_original_face_evidence(self):
        self.context.attach.update(chaldea_enabled=True, chaldea_import_source="fixture")
        self.action._get_detector.return_value.detect.return_value.append((0, 380, 100, 480, .99))
        evidence = {180: (0.96, "first.png"), 380: (0.91, "second.png")}

        def match(_image, _dir, _x, y, *_):
            self.action._matched_face_evidence = evidence[y]
            return True

        self.action._match_servant.side_effect = match
        with patch.object(support, "fetch_share_data", return_value=(self.share(), None, None)), \
                patch.object(support.os.path, "isfile", return_value=True):
            self.assertTrue(self.run_search(chaldea=True).success)
        self.action._match_passive.assert_called_once()
        self.assertEqual(self.action._matched_face_evidence, (0.96, "first.png"))
        self.assertEqual(self.action._tap.call_args.args[-2:], (50, 230))

    def test_search_refreshes_in_mix_without_returning_to_class_or_all(self):
        self.context.attach.update({FLAG: True, "max_swipes_before_refresh": 1})
        self.action._match_servant.side_effect = lambda *args: self.context.refreshes == 1
        self.assertTrue(self.run_search().success)
        self.assertEqual(self.context.refreshes, 1)
        self.assertEqual(self.action._tap.call_args_list,
                         [call(self.context.tasker.controller, 698, 130)] * 3
                         + [call(self.context.tasker.controller, 50, 230)])

    def test_views_are_not_requested_until_a_row_passes_other_requirements(self):
        self.context.attach.update(chaldea_enabled=True, chaldea_import_source="fixture",
                                   max_swipes_before_refresh=1)
        team = self.share()
        team["team"]["onFieldSvts"][0].update(starMapLevel=40, grandStarMapLevel=16)
        for matcher in ("_match_servant", "_match_level", "_match_ce", "_match_bond",
                        "_match_np", "_match_fen"):
            with (
                self.subTest(matcher=matcher),
                patch.object(self.action, matcher, side_effect=lambda *_: self.context.refreshes == 1),
                patch.object(support, "fetch_share_data", return_value=(team, None, None)),
                patch.object(support.os.path, "isfile", return_value=True),
            ):
                self.context.refreshes = 0
                self.action._swipe.reset_mock()
                views = []

                def ensure(context, controller, skill_dir, origins, target, image):
                    views.append((context.refreshes, target))
                    return image

                self.action._ensure_skill_view.side_effect = ensure
                self.assertTrue(self.run_search(chaldea=True).success)
                self.action._swipe.assert_called_once()
                self.assertEqual(self.context.refreshes, 1)
                self.assertEqual(views, [(1, "active"), (1, "passive")])

    def test_confirmed_active_frame_rechecks_the_row_before_reading_skills(self):
        self.context.attach.update(chaldea_enabled=True, chaldea_import_source="fixture")
        team = self.share()
        team["team"]["onFieldSvts"][0].update(starMapLevel=40, grandStarMapLevel=16)
        initial, active, passive = object(), object(), object()
        original_box = (0, 180, 100, 280, .99)
        moved_box = (0, 380, 100, 480, .99)
        self.action._get_detector.return_value.detect.side_effect = lambda image: (
            [original_box] if image is initial else [original_box, moved_box])
        self.action._shot_base.return_value = initial
        self.action._ensure_skill_view.side_effect = [active, passive]
        self.action._match_servant.side_effect = lambda image, _path, _x, y, *_: (
            image is initial or y == moved_box[1])
        track = Mock()
        prescreen = {"_match_servant", "_match_level", "_match_ce", "_match_bond",
                     "_match_np", "_match_fen"}
        for name in sorted(prescreen | {"_ensure_skill_view", "_check_active_skills", "_match_passive"}):
            track.attach_mock(getattr(self.action, name), name)
        with (
            patch.object(support, "fetch_share_data", return_value=(team, None, None)),
            patch.object(support.os.path, "isfile", return_value=True),
        ):
            self.assertTrue(self.run_search(chaldea=True).success)

        steps = track.mock_calls
        active_view = next(i for i, item in enumerate(steps) if item[0] == "_ensure_skill_view")
        active_read = next(i for i, item in enumerate(steps) if item[0] == "_check_active_skills")
        self.assertEqual({item[0] for item in steps[:active_view]}, prescreen)
        self.assertTrue(all(item.args[0] is initial for item in steps[:active_view]))
        self.assertEqual({item[0] for item in steps[active_view + 1:active_read]}, prescreen)
        self.assertTrue(all(item.args[0] is active for item in steps[active_view + 1:active_read]))
        self.assertEqual(self.action._check_active_skills.call_args.args[:3], (active, 0, 380))
        self.assertEqual(self.action._match_passive.call_args.args[:3], (passive, 0, 380))
        self.assertEqual(self.action._tap.call_args.args[-2:], (50, 430))

    def test_append_only_still_confirms_the_active_view_before_switching(self):
        self.context.attach.update(chaldea_enabled=True, chaldea_import_source="fixture")
        team = self.share()
        team["team"]["onFieldSvts"][0]["skillLvs"] = [0, 0, 0]
        with (
            patch.object(support, "fetch_share_data", return_value=(team, None, None)),
            patch.object(support.os.path, "isfile", return_value=True),
        ):
            self.assertTrue(self.run_search(chaldea=True).success)
        self.assertEqual([item.args[-2] for item in self.action._ensure_skill_view.call_args_list],
                         ["active", "passive"])
        self.action._check_active_skills.assert_not_called()
        self.action._match_passive.assert_called_once()


class SupportMixResourceContractTests(unittest.TestCase):
    def test_only_trial_chaldea_node_enables_cross_slot_search(self):
        found = []

        def visit(value, location):
            if isinstance(value, dict):
                for key, child in value.items():
                    if key == FLAG:
                        found.append((location + (key,), child))
                    visit(child, location + (key,))
            elif isinstance(value, list):
                for index, child in enumerate(value):
                    visit(child, location + (index,))

        for path in (ROOT / "assets").rglob("*.json"):
            if "web" in path.relative_to(ROOT / "assets").parts:
                continue
            visit(json.loads(path.read_text("utf-8-sig")), (path.relative_to(ROOT).as_posix(),))
        self.assertEqual(found, [(("assets/tasks/地狱的试炼.json", "task", 0, "pipeline_override",
                                  "Chaldea助战action", "attach", FLAG), True)])


if __name__ == "__main__":
    unittest.main()

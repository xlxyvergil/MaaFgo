"""用国日服实际模板校验冠位资格和双帧提前刷新，不连接设备。"""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_support_fallback import Context
import support_action as support


def frame(*kinds, package="cn", y=188, message=False):
    """在实拍坐标放置标记，检测框故意偏离按钮校准原点。"""
    image = np.zeros((720, 1280, 3), np.uint8)
    boxes = []
    x = 39 if package == "cn" else 36

    def paste(pkg, name, left, top):
        tpl = support._imread(str(Path(support._image_dir(pkg, "support")) / name))
        h, w = tpl.shape[:2]
        image[top:top + h, left:left + w] = tpl

    for i, kind in enumerate(kinds):
        top = y + 200 * i
        if kind != "unaligned":
            paste(package, "助战编入确认.png", x + 1051, top + 26)
        if kind == "grand":
            paste("base", "冠位概念礼装.png", 220, top + (14 if package == "cn" else 18))
        elif kind == "normal":
            dx, dy = (211, 96) if package == "cn" else (216, 99)
            paste(package, "普通助战从者.png", x + dx, top + dy + (14 if message else 0))
        boxes.append((x + 2, top + 4, x + 1172, top + 196, .97))
    return image, boxes


class GrandSupportRowsTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(support.sessions.stop_owner, "")
        self.enterContext(patch.object(support.time, "sleep"))
        for name in ("info", "diagnostic", "warning", "error"):
            self.enterContext(patch.object(support.mfaalog, name))

    def search(self, *pages, package="cn", mode="grand", fallback=False, setup=None, success=True, **settings):
        ctx = Context(enabled=fallback)
        ctx.attach.update(class_name="any", ce_bond="any",
                          **{"冠位助战-1号礼装-满破": "", "冠位助战-2号礼装-满破": ""})
        ctx.attach.update(settings)
        original = ctx.get_node_data
        ctx.get_node_data = lambda key: ({"attach": {"resource_package": package}}
                                          if key == "资源包配置" else original(key))
        action = support.SupportAction()
        action._init_scale = Mock()
        action._get_detector = Mock()
        action._shot_frames = Mock(side_effect=pages)
        action._tap = Mock(return_value=True)
        action._swipe = Mock(return_value=True)
        action._record_selected_support = Mock()
        if setup:
            setup(action, ctx)
        param = {"source_mode": "chaldea"} if mode == "chaldea" else {"support_type": mode}
        result = action.run(ctx, NS(node_name="助战action", custom_action_param=json.dumps(param)))
        self.assertEqual(result.success, success, support.mfaalog.error.call_args)
        return action, ctx

    def test_mixed_page_checks_own_header_even_without_any_other_requirement(self):
        for pkg, y in (("cn", 188), ("base", 184)):
            with self.subTest(package=pkg):
                mixed = frame("normal", "grand", package=pkg, y=y)
                action, ctx = self.search([mixed, mixed], package=pkg)
                self.assertEqual(action._tap.call_args.args[2], y + 200 + 96)
                self.assertEqual(ctx.entries, [])

    def test_mixed_page_miss_then_two_normal_frames_refresh_then_select(self):
        for pkg in ("base", "cn"):
            with self.subTest(package=pkg):
                mixed = frame("grand", "normal", package=pkg)
                normal = frame("normal", "normal", package=pkg, message=True)
                hit = frame("grand", package=pkg)

                def setup(action, ctx):
                    action._match_ce = Mock(side_effect=lambda img, *args: img is hit[0])

                action, ctx = self.search([mixed, mixed], [normal, normal], [hit, hit],
                                          package=pkg, setup=setup)
                self.assertEqual(ctx.entries, ["助战刷新"])
                self.assertEqual(action._swipe.call_count, 1)
                self.assertTrue(all(call.args[3] == 188 for call in action._match_ce.call_args_list))

    def test_diagnostics_reset_rejections_and_timings_on_refresh(self):
        missed, normal, hit = frame("grand"), frame("normal"), frame("grand")

        def setup(action, ctx):
            action._match_ce = Mock(side_effect=lambda img, *args: img is hit[0])

        with patch.object(support.time, "perf_counter", side_effect=(i / 10 for i in range(100))):
            action, ctx = self.search([missed, missed], [normal, normal], [hit, hit], setup=setup)
        reports = [c.args[0] for c in support.mfaalog.diagnostic.call_args_list if "查找统计" in c.args[0]]
        self.assertEqual(ctx.entries, ["助战刷新"])
        self.assertEqual(len(reports), 2)
        self.assertIn("'页面': 2", reports[0])
        self.assertIn("'礼装未通过': 2", reports[0])
        self.assertIn("'非冠位或未确认': 2", reports[0])
        self.assertIn("'刷新': 100", reports[0])
        self.assertIn("'滑动与稳定': 100", reports[0])
        self.assertNotIn("礼装未通过", reports[1])
        self.assertNotIn("'刷新':", reports[1])
        self.assertIn("轮次=2 结果=选中", reports[1])
        self.assertIn("'有效帧': 2", reports[1])
        action._tap.assert_called_once()
        self.assertEqual(action._tap.call_args.args[1:], (624, 284))

    def test_failed_phase_is_timed_and_reported(self):
        now = [0.]

        def fail_refresh(name):
            self.assertEqual(name, support.REFRESH_TASK)
            now[0] += .25
            raise RuntimeError("refresh failed")

        def setup(action, ctx):
            ctx.run_task = fail_refresh

        normal = frame("normal")
        with patch.object(support.time, "perf_counter", side_effect=lambda: now[0]):
            action, _ = self.search([normal, normal], success=False, setup=setup)
        report = support.mfaalog.diagnostic.call_args.args[0]
        self.assertIn("结果=中断", report)
        self.assertIn("'刷新': 250", report)
        action._tap.assert_not_called()

    def test_npc_rewind_reports_swipe_and_detection_separately(self):
        action, ctx = support.SupportAction(), Context()
        page = NS(at_top=True, matches=Mock(return_value=True))
        action._swipe = Mock(return_value=True)
        action._shot_base = Mock(return_value=object())
        action._npc_support_fingerprint = Mock(return_value=page)
        detector = NS(detect=Mock(return_value=[object(), object()]))
        with patch.object(support.time, "perf_counter", side_effect=[0, 0, .3, .4, .6, .65, .8]):
            stats = support._SearchRound()
            stats.begin("NPC复核")
            self.assertTrue(action._rewind_npc_support(ctx, ctx.tasker.controller, detector,
                                                       NS(last=page, first=page), 1, stats))
            stats.log(1, "选中")
        self.assertEqual(stats.counts["滑动"], 1)
        self.assertEqual(stats.counts["检测行"], 2)
        self.assertAlmostEqual(stats.seconds["滑动与稳定"], .1)
        self.assertAlmostEqual(stats.seconds["取帧与检测"], .05)
        self.assertAlmostEqual(stats.seconds["NPC复核"], .65)

    def test_first_page_and_refreshed_page_can_both_be_normal(self):
        normal, hit = frame("normal"), frame("grand")
        action, ctx = self.search([normal, normal], [normal, normal], [hit, hit])
        self.assertEqual(ctx.entries, ["助战刷新", "助战刷新"])
        action._swipe.assert_not_called()

    def test_unconfirmed_frames_do_not_trigger_early_refresh(self):
        normal, hit = frame("normal"), frame("grand")
        mixed, boxes = frame("normal", "grand")
        dim = (normal[0] // 3, normal[1])
        for name, page in (
            ("missing recheck", [normal]),
            ("empty", [normal, frame()]),
            ("unknown layout", [normal, frame("unknown")]),
            ("uncalibrated", [normal, frame("normal", "unaligned")]),
            ("moving", [normal, frame("normal", y=213)]),
            ("dimmed", [dim, dim]),
            ("missed grand box", [(mixed, boxes[:1])] * 2),
            ("grand in one frame only", [normal, (mixed, boxes[:1])]),
        ):
            with self.subTest(name=name):
                action, ctx = self.search(page, [hit, hit])
                self.assertEqual(ctx.entries, [])
                self.assertEqual(action._swipe.call_count, 1)

    def test_one_grand_frame_can_still_select(self):
        normal, hit = frame("normal"), frame("grand")
        action, ctx = self.search([normal, hit])
        self.assertEqual(ctx.entries, [])
        action._swipe.assert_not_called()

    def test_chaldea_grand_servant_without_equip_excludes_normal_before_face_check(self):
        mixed = frame("normal", "grand")
        share = {"team": {"onFieldSvts": [{"supportType": "friend", "svtId": 304800, "grandSvt": True}],
                          "backupSvts": []}}

        def setup(action, ctx):
            action._match_servant = Mock(return_value=True)

        with patch.object(support, "fetch_share_data", return_value=(share, None, None)):
            action, ctx = self.search([mixed, mixed], mode="chaldea", setup=setup,
                                      chaldea_enabled=True, chaldea_import_source="fixture")
        self.assertEqual([c.args[3] for c in action._match_servant.call_args_list], [388, 388])
        self.assertEqual(action._tap.call_args.args[2], 484)
        self.assertEqual(ctx.entries, [])

    def test_skill_view_change_rechecks_grand_identity(self):
        grand, normal = frame("grand"), frame("normal")
        for passive in (False, True):
            with self.subTest(passive=passive):
                def setup(action, ctx):
                    action._match_servant = Mock(return_value=True)
                    action._check_active_skills = Mock(return_value=True)
                    action._match_passive = Mock(return_value=True)
                    action._restore_active_skill_view = Mock(return_value=True)
                    action._get_detector.return_value.detect.return_value = normal[1]
                    action._ensure_skill_view = Mock(side_effect=(
                        [grand[0], normal[0], grand[0], grand[0]] if passive else [normal[0], grand[0]]))

                action, _ = self.search([grand, grand], [grand, grand], setup=setup,
                                        class_name="", servant="304800", level=0, np_level=0,
                                        skill_active_1=10, skill_passive_1=10 if passive else 0)
                self.assertEqual(action._swipe.call_count, 1)
                action._tap.assert_called_once()
                if passive:
                    action._match_passive.assert_called_once()
                    self.assertIs(action._match_passive.call_args.args[0], grand[0])
                    self.assertEqual(action._restore_active_skill_view.call_count, 2)

    def test_unconfirmed_page_still_uses_swipe_limit(self):
        unknown, hit = frame("unknown"), frame("grand")
        action, ctx = self.search([unknown, unknown], [unknown, unknown], [hit, hit],
                                  max_swipes_before_refresh=1)
        self.assertEqual(action._swipe.call_count, 1)
        self.assertEqual(ctx.entries, ["助战刷新"])

    def test_early_refresh_uses_existing_fallback_limit(self):
        normal = frame("normal")
        action, ctx = self.search(*([[normal, normal]] * 6), fallback=True)
        self.assertEqual(ctx.entries, ["助战刷新"] * 5 + ["助战兜底-选择首个助战"])
        self.assertTrue(support.sessions.support_fallback(ctx.root, ctx.token))
        action._swipe.assert_not_called()

    def test_normal_mode_does_not_require_grand_header_or_refresh_early(self):
        normal = frame("normal")
        action, ctx = self.search([normal, normal], mode="normal")
        self.assertEqual(ctx.entries, [])
        action._tap.assert_called_once()


if __name__ == "__main__":
    unittest.main()

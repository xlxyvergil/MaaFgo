"""助战刷新兜底与战斗会话的离线回归测试，不连接设备。"""
from contextlib import nullcontext
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from formation_test_support import ROOT, battle_action as battle
from support_action import CLASS_TABS, SupportAction, _NpcSupportPage, _NpcSupportScan, _max_swipes_before_refresh
from battle.core.models import FormationSlot, REQUIRED_FRAME_COUNT
from battle.runtime.formation_session import sessions


class Context:
    def __init__(self, enabled=True):
        self.root = 3456
        self.token = sessions.begin(self.root, repeat=True)
        self.tasker = NS(stopping=False, controller=object())
        self.attach = {
            "fallback_after_refresh": enabled,
            "class_name": "剑士", "class_all": "def", "servant": "test",
            "礼装状态": "满破", "普通助战-礼装-满破": "",
            "np_level": 1, "level": 1,
            **{f"skill_active_{i}": 0 for i in range(1, 4)},
            **{f"skill_passive_{i}": 0 for i in range(1, 6)},
        }
        self.refreshes = 0
        self.entries = []
        self.fail_entry = None

    def get_task_job(self):
        return NS(job_id=self.root)

    def get_node_data(self, name):
        if name == "编队身份-会话":
            return {"attach": {"session_id": self.token}}
        if name == "资源包配置":
            return {"attach": {"resource_package": "base"}}
        return {"attach": self.attach}

    def run_task(self, entry, pipeline_override=None):
        self.entries.append(entry)
        if entry == "助战刷新":
            self.refreshes += 1
        return NS(status=NS(succeeded=entry != self.fail_entry))


class SupportSwipeBudgetTests(unittest.TestCase):
    def test_default_and_explicit_bounds(self):
        self.assertEqual(_max_swipes_before_refresh({}), 15)
        for value in (1, 60, 80):
            with self.subTest(value=value):
                self.assertEqual(_max_swipes_before_refresh({"max_swipes_before_refresh": value}), value)

    def test_invalid_budget_is_not_silently_used(self):
        for value in (0, -1, 81, True, False, None, "60", 1.5, [], {}):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "1～80.*请更新资源包"):
                    _max_swipes_before_refresh({"max_swipes_before_refresh": value})


class SupportStarMapParsingTests(unittest.TestCase):
    def test_complete_score_pair_accepts_one_trailing_dash(self):
        for text, expected in (
            ("+62/+16-", (62, 16)), ("56/+16-", (56, 16)),
            (" +52/ 16- ", (52, 16)), ("+45/+16-", (45, 16)),
        ):
            with self.subTest(text=text):
                self.assertEqual(SupportAction._parse_fen_text(text), expected)

    def test_does_not_strip_other_noise_or_repair_incomplete_scores(self):
        for text in ("+62-", "+62/", "+62/+-", "+62/+1O-", "+62/+16?", "+62/+16--",
                     "+12345/+16-", "+62/+12345-"):
            with self.subTest(text=text):
                self.assertIsNone(SupportAction._parse_fen_text(text))

    def test_existing_score_formats(self):
        for text, expected in (
            ("+60", (60, None)), ("+62/+16", (62, 16)),
            ("10+58/+16", (58, 16)), ("58 7+16", (58, 16)),
        ):
            with self.subTest(text=text):
                self.assertEqual(SupportAction._parse_fen_text(text), expected)


class SupportFallbackTests(unittest.TestCase):
    def setUp(self):
        sessions.stop_owner("")
        self.addCleanup(sessions.stop_owner, "")
        for target, value in (
            ("support_action.time.sleep", None),
            ("support_action.mfaalog.info", None),
            ("support_action.mfaalog.error", None),
            ("support_action.MAX_SWIPE_BEFORE_REFRESH", 2),
        ):
            p = patch(target, value) if isinstance(value, int) else patch(target)
            p.start()
            self.addCleanup(p.stop)

    def search(self, context, match=None, *, chaldea=False, grand=False, page_fingerprints=None,
               active_tabs=None, swipe_results=None, shot_sequence=None):
        action = SupportAction()
        attach = context.get_node_data("助战action")["attach"]
        reads_skills = chaldea or any(attach.get(f"skill_passive_{i}", 0) for i in range(1, 6))
        top = 180 if reads_skills else 0
        detector = NS(detect=lambda img: [(0, top, 100, top + 100, .99)])
        mocks = {
            "_get_servant_map": (SupportAction._get_servant_map() if chaldea else
                                 {"test": {"images": ["test.png"]}}),
            "_get_detector": detector, "_init_scale": None, "_tap": None,
            "_swipe": None, "_shot_base": object(), "_ref_shift": (0, 0),
            "_match_ce": True, "_check_active_skills": True,
            "_match_level": True, "_match_np": True,
            "_is_grand_row": True, "_match_bond": True, "_match_passive": True,
            "_restore_active_skill_view": True,
        }
        for name, result in mocks.items():
            setattr(action, name, Mock(return_value=result))
        action._ensure_skill_view = Mock(side_effect=lambda *args: args[-1])
        action._match_servant = Mock(side_effect=match or (lambda *args: False))
        tab_probe = nullcontext()
        if shot_sequence is not None:
            # 按顺序提供每一帧截图，框由帧自带，用于验证复核帧的合并规则。
            action._shot_base.side_effect = list(shot_sequence)
            detector.detect = lambda image: image.boxes
        if page_fingerprints is not None:
            tabs = active_tabs if active_tabs is not None else [CLASS_TABS["MIX"]] * len(page_fingerprints)
            screens = [NS(fingerprint=value, tab=tab)
                       for value, tab in zip(page_fingerprints, tabs, strict=True)]
            shown = {"index": 0, "served": False}
            pending_swipes = list(swipe_results or ())

            def advance():
                # 同一次识别会连拍两帧复核，只有界面动作才换屏。
                shown["index"] = min(shown["index"] + 1, len(screens) - 1)

            def screenshot(_controller, *, on_retry=None):
                shown["served"] = True
                return screens[shown["index"]]

            def swipe(*_args):
                result = pending_swipes.pop(0) if pending_swipes else True
                if result is not False:
                    advance()
                return result

            def tap(*_args):
                # 首屏前的职介页签点击不会产生新画面；之后点击页签才换屏。
                if shown["served"]:
                    advance()
                return None

            original_run_task = context.run_task

            def run_task(entry, pipeline_override=None):
                result = original_run_task(entry, pipeline_override)
                if entry == "助战选择-切换混合栏":
                    advance()
                    shown["served"] = True
                return result

            context.run_task = run_task
            action._shot_base.side_effect = screenshot
            action._swipe.side_effect = swipe
            action._tap.side_effect = tap
            detector.detect = lambda image: [] if image.fingerprint == () else [(0, 0, 100, 100, .99)]

            def fingerprint(_, image, _boxes):
                if isinstance(image.fingerprint, _NpcSupportPage):
                    return image.fingerprint
                if not image.fingerprint:
                    return None
                portraits = np.array(image.fingerprint, dtype=np.uint8)[:, None, None] * 20
                return _NpcSupportPage((284, 484), portraits, None)

            action._npc_support_fingerprint = Mock(side_effect=fingerprint)
            tab_probe = patch("support_action._active_support_tab", side_effect=lambda image: image.tab)
        with tab_probe:
            result = action.run(context, NS(
                node_name="Chaldea助战action" if chaldea else "助战action",
                custom_action_param='{"source_mode":"chaldea"}' if chaldea else
                json.dumps({"support_type": "grand" if grand else "normal"})))
        return result, action

    def chaldea_context(self, enabled=True):
        ctx = Context(enabled=enabled)
        ctx.attach.update(chaldea_enabled=True, chaldea_import_source="test-share")
        return ctx

    def chaldea_share(self, grand=False):
        filename = "太女尼_78119_94149837.json" if grand else "雨暗阿_21086_94061640.json"
        return json.loads((ROOT / "tests/fixtures/chaldea" / filename).read_text("utf-8"))

    def npc_search_context(self, *, restrictions=True, budget=3):
        ctx = Context(enabled=False)
        ctx.attach.update(auto_handle_restrictions=restrictions, search_all_support_slots=True,
                          max_swipes_before_refresh=budget)
        return ctx

    def test_npc_markers_cover_hidden_rows_when_detector_has_no_boxes(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        matches = {
            "助战选择-NPC侧标": NS(hit=True, filtered_results=[
                NS(box=(1190, 240, 20, 20)), NS(box=(1190, 440, 20, 20)),
            ]),
            "助战选择-NPC旗标": NS(hit=True, filtered_results=[NS(box=(1100, 297, 20, 20))]),
        }
        context = NS(run_recognition=lambda node, _: matches.get(node))
        action = SupportAction()
        fingerprint = action._npc_support_fingerprint(context, image, [])
        self.assertEqual(fingerprint.centers, (250, 450))
        self.assertIsNone(action._npc_support_fingerprint(context, image, [(40, 530, 1200, 705, .95)]))
        matches["助战选择-确认按钮锚点"] = NS(hit=True)
        self.assertIsNone(action._npc_support_fingerprint(context, image, []))

    def test_npc_scroll_end_ignores_faded_row_but_checks_full_portraits_and_thumb(self):
        # 国服五名客将，顶端半行仅能看到旗标；两张完整卡片的侧标仍然可靠。
        matches = {
            "助战选择-NPC侧标": NS(hit=True, filtered_results=[
                NS(box=(1192, y, 15, 41)) for y in (365, 565)]),
            "助战选择-NPC旗标": NS(hit=True, filtered_results=[
                NS(box=(1116, y, 55, 41)) for y in (222, 422, 622)]),
        }
        context = NS(run_recognition=lambda node, _: matches.get(node))
        action = SupportAction()
        image = np.zeros((720, 1280, 3), np.uint8)
        boxes = [(38, 290, 1210, 482, .96), (37, 491, 1210, 698, .73)]

        def page():
            return action._npc_support_fingerprint(context, image, boxes)

        for start, end in ((0, 0), (179, 457), (300, 578), (421, 699)):
            with self.subTest(thumb=(start, end)):
                image[:, 1249:1261] = 0
                image[start:end, 1249:1261] = 245
                scan = _NpcSupportScan()
                for _ in range(3):
                    scan.observe(page())
                self.assertFalse(scan.at_bottom)
                self.assertEqual(scan.last.at_top, start == 179)

        image[:, 1249:1261] = 0
        image[426:704, 1249:1261] = 245
        scan = _NpcSupportScan()
        for i in range(3):
            image[165:205, 55:365] = i * 30
            image[340:393, 70:184] = i
            scan.observe(page())
            self.assertEqual(scan.at_bottom, i == 2)
        self.assertFalse(scan.last.at_top)
        image[540:593, 70:184] = 120
        scan.observe(page())
        self.assertFalse(scan.at_bottom)

    def test_npc_short_list_without_thumb_requires_top_aligned_rows(self):
        portraits = np.zeros((2, 16, 32), np.uint8)
        short = _NpcSupportPage((284, 484), portraits, None)
        self.assertTrue(short.at_top and short.at_bottom)
        partial = _NpcSupportPage((385, 585), portraits, None)
        self.assertFalse(partial.at_top or partial.at_bottom)

    def test_npc_class_and_mix_both_reach_bottom_then_rewind_to_first(self):
        ctx = self.npc_search_context(budget=4)
        ctx.attach.update(class_name="狂战士", search_all_support_slots=False)
        ctx.fail_entry = "助战刷新"
        portraits = np.zeros((2, 16, 32), np.uint8)
        top = _NpcSupportPage((284, 484, 684), portraits, (179, 456))
        middle = _NpcSupportPage((216, 416, 616), portraits + 30, (312, 588))
        bottom = _NpcSupportPage((185, 385, 585), portraits + 60, (426, 703))
        scan = (top, middle, bottom, bottom, bottom)
        mix = (top,) + scan + (middle, top, top)
        result, _ = self.search(
            ctx, page_fingerprints=scan + mix,
            active_tabs=(CLASS_TABS["狂战士"],) * len(scan) + (CLASS_TABS["MIX"],) * len(mix),
        )
        self.assertTrue(result.success)
        self.assertEqual(ctx.entries, ["助战选择-切换混合栏", "助战选择-NPC首位"])
        self.assertTrue(sessions.restricted(ctx.root, ctx.token))
        self.assertFalse(sessions.support_fallback(ctx.root, ctx.token))

    def test_all_npc_pages_select_first_and_mark_restriction_before_refresh(self):
        ctx = self.npc_search_context(budget=4)
        result, action = self.search(ctx, page_fingerprints=((1, 2), (2, 3), (2, 3), (2, 3), (1, 2), (1, 2)))
        self.assertTrue(result.success)
        self.assertEqual(ctx.entries, ["助战选择-NPC首位"])
        self.assertEqual(action._swipe.call_count, 5)
        self.assertTrue(sessions.restricted(ctx.root, ctx.token))
        self.assertFalse(sessions.support_fallback(ctx.root, ctx.token))

    def test_npc_restriction_requires_proof_for_entire_list_and_reaching_bottom(self):
        cases = {
            "earlier_player": (None, (2, 3), (2, 3), (2, 3)),
            "ambiguous_row": ((1, 2), None, (2, 3), (2, 3), (2, 3)),
            "empty_page": ((1, 2), (), (2, 3), (2, 3), (2, 3)),
            "short_swipe_budget": ((1, 2), (1, 2)),
        }
        for name, pages in cases.items():
            with self.subTest(name=name):
                ctx = self.npc_search_context(budget=len(pages) - 1)
                ctx.fail_entry = "助战刷新"
                result, _ = self.search(ctx, page_fingerprints=pages)
                self.assertFalse(result.success)
                self.assertEqual(ctx.entries, ["助战刷新"])
                self.assertFalse(sessions.restricted(ctx.root, ctx.token))
                self.assertFalse(sessions.support_fallback(ctx.root, ctx.token))

    def test_player_in_mix_restores_original_class_and_keeps_normal_refresh(self):
        ctx = self.npc_search_context(budget=2)
        ctx.attach.update(class_name="弓兵", search_all_support_slots=False)
        ctx.fail_entry = "助战刷新"
        archer, mix = CLASS_TABS["弓兵"], CLASS_TABS["MIX"]
        result, action = self.search(
            ctx, page_fingerprints=((1, 2),) * 3 + ((3, 4), (3, 4), None, (1, 2)),
            active_tabs=(archer,) * 3 + (mix,) * 3 + (archer,),
        )
        self.assertFalse(result.success)
        self.assertEqual(ctx.entries, ["助战选择-切换混合栏", "助战刷新"])
        self.assertEqual([call.args[-2:] for call in action._tap.call_args_list], [archer] * 6)
        self.assertFalse(sessions.restricted(ctx.root, ctx.token))

    def test_prescrolled_mix_does_not_select_if_upward_swipe_reveals_more_rows(self):
        for preceding_pages in ((None,), ((3, 4), (3, 4))):
            with self.subTest(preceding_pages=preceding_pages):
                ctx = self.npc_search_context(budget=2)
                ctx.fail_entry = "助战刷新"
                result, action = self.search(ctx, page_fingerprints=((1, 2),) * 3 + preceding_pages)
                self.assertFalse(result.success)
                self.assertEqual(ctx.entries, ["助战刷新"])
                self.assertEqual(action._swipe.call_count, 2 + len(preceding_pages))
                self.assertFalse(sessions.restricted(ctx.root, ctx.token))

    def test_disabled_npc_restriction_retains_normal_refresh(self):
        ctx = self.npc_search_context(restrictions=False, budget=2)
        ctx.fail_entry = "助战刷新"
        result, action = self.search(ctx, page_fingerprints=((1, 2),) * 3)
        self.assertFalse(result.success)
        self.assertEqual(ctx.entries, ["助战刷新"])
        self.assertFalse(sessions.restricted(ctx.root, ctx.token))
        action._npc_support_fingerprint.assert_not_called()

    def test_failed_swipe_does_not_count_as_evidence_that_npc_list_ended(self):
        ctx = self.npc_search_context(budget=2)
        ctx.fail_entry = "助战刷新"
        result, _ = self.search(ctx, page_fingerprints=((1, 2),) * 3, swipe_results=(False, True))
        self.assertFalse(result.success)
        self.assertNotIn("助战选择-NPC首位", ctx.entries)
        self.assertFalse(sessions.restricted(ctx.root, ctx.token))

    def test_failed_first_npc_selection_does_not_mark_battle_as_restricted(self):
        ctx = self.npc_search_context(budget=2)
        ctx.fail_entry = "助战选择-NPC首位"
        result, _ = self.search(ctx, page_fingerprints=((1, 2),) * 4)
        self.assertFalse(result.success)
        self.assertEqual(ctx.entries, ["助战选择-NPC首位"])
        self.assertFalse(sessions.restricted(ctx.root, ctx.token))

    def test_refresh_starts_new_npc_only_list_proof(self):
        ctx = self.npc_search_context(budget=2)
        result, _ = self.search(ctx, page_fingerprints=(None,) + ((1, 2),) * 6)
        self.assertTrue(result.success)
        self.assertEqual(ctx.entries, ["助战刷新", "助战选择-NPC首位"])
        self.assertTrue(sessions.restricted(ctx.root, ctx.token))

    def test_matching_npc_still_uses_normal_support_selection(self):
        ctx = self.npc_search_context(budget=2)
        calls = 0

        def match(*_args):
            nonlocal calls
            calls += 1
            return calls >= 5   # 第三次识别(每帧判一次)才命中

        result, action = self.search(ctx, match, page_fingerprints=((1, 2),) * 4)
        self.assertTrue(result.success)
        self.assertEqual(ctx.entries, [])
        self.assertEqual(action._tap.call_args.args[-2:], (50, 50))
        self.assertFalse(sessions.restricted(ctx.root, ctx.token))

    def test_missing_budget_keeps_fifteen_swipes_before_refresh(self):
        ctx = Context(enabled=False)
        ctx.fail_entry = "助战刷新"
        with patch("support_action.MAX_SWIPE_BEFORE_REFRESH", 15):
            result, action = self.search(ctx)
        self.assertFalse(result.success)
        self.assertEqual(ctx.refreshes, 1)
        self.assertEqual(action._swipe.call_count, 15)
        self.assertEqual(action._match_servant.call_count, 32)   # 16 次识别 × 两帧各判一次

    def test_chaldea_extended_budget_can_match_below_the_old_refresh_limit(self):
        ctx = self.chaldea_context(enabled=False)
        ctx.attach["max_swipes_before_refresh"] = 60
        matches = 0

        def match(*args):
            nonlocal matches
            matches += 1
            return matches >= 90   # 每次识别判两帧, 第 45 次识别命中

        with patch("support_action.fetch_share_data", return_value=(self.chaldea_share(), None, None)), \
             patch("support_action.os.path.isfile", return_value=True):
            result, action = self.search(ctx, match, chaldea=True)
        self.assertTrue(result.success)
        self.assertEqual(ctx.refreshes, 0)
        self.assertEqual(action._swipe.call_count, 44)

    def test_configured_budget_restarts_after_each_refresh(self):
        ctx = Context(enabled=False)
        ctx.attach["max_swipes_before_refresh"] = 3
        result, action = self.search(ctx, lambda *args: ctx.refreshes == 2)
        self.assertTrue(result.success)
        self.assertEqual(ctx.refreshes, 2)
        self.assertEqual(action._swipe.call_count, 6)
        # 每轮三次滑动，初始列表及两轮刷新后均另查顶部；每次识别判两帧。
        self.assertEqual(action._match_servant.call_count, 18)

    def test_entries_are_matched_when_either_of_the_two_frames_matches(self):
        # 两帧各判一次取并集: 无论漏检发生在首帧还是复核帧，命中都要落到点击上。
        found = NS(fingerprint=None, boxes=[(0, 180, 100, 280, .99)])
        missed = NS(fingerprint=None, boxes=[])
        for shots in ((found, missed), (missed, found)):
            with self.subTest(sequence=[bool(frame.boxes) for frame in shots]):
                ctx = Context(enabled=False)
                result, action = self.search(ctx, lambda *args: True, shot_sequence=shots)
                self.assertTrue(result.success)
                self.assertEqual(action._tap.call_args.args[-2:], (50, 230))

    def test_entries_are_not_clicked_when_neither_frame_matches(self):
        ctx = Context(enabled=False)
        ctx.attach["max_swipes_before_refresh"] = 1
        ctx.fail_entry = "助战刷新"
        box = (0, 180, 100, 280, .99)
        shots = tuple(NS(fingerprint=None, boxes=[box]) for _ in range(4))
        result, action = self.search(ctx, lambda *args: False, shot_sequence=shots)
        self.assertFalse(result.success)
        self.assertEqual(ctx.entries, ["助战刷新"])
        self.assertEqual(action._tap.call_count, 3)   # 只有开头的职介页签，没有点条目
        self.assertEqual(action._match_servant.call_count, 4)   # 两次识别 × 两帧各判一次

    def test_invalid_budget_stops_before_device_access(self):
        ctx = Context(enabled=False)
        ctx.attach["max_swipes_before_refresh"] = 0
        result, action = self.search(ctx)
        self.assertFalse(result.success)
        action._get_detector.assert_not_called()
        action._swipe.assert_not_called()
        self.assertEqual(ctx.entries, [])

    def test_chaldea_normal_and_grand_five_refreshes_then_fallback(self):
        for grand in (False, True):
            with self.subTest(grand=grand):
                ctx = self.chaldea_context()
                # 此处验证查找兜底而非模板预检，模板缺失另有反例测试。
                with patch("support_action.fetch_share_data", return_value=(self.chaldea_share(grand), None, None)) as fetch, \
                     patch("support_action.os.path.isfile", return_value=True):
                    result, action = self.search(ctx, chaldea=True)
                fetch.assert_called_once_with("test-share")
                self.assertTrue(result.success)
                self.assertEqual(ctx.refreshes, 5)
                self.assertEqual(action._match_servant.call_count, 36)   # 每次识别判两帧
                self.assertEqual(ctx.entries[-1], "助战兜底-选择首个助战")
                self.assertTrue(sessions.support_fallback(ctx.root, ctx.token))

    def test_chaldea_match_on_last_refreshed_list_keeps_normal_flow(self):
        ctx = self.chaldea_context()
        sessions.set_support_fallback(ctx.root, ctx.token, True)
        with patch("support_action.fetch_share_data", return_value=(self.chaldea_share(), None, None)):
            result, _ = self.search(ctx, lambda *args: ctx.refreshes == 5, chaldea=True)
        self.assertTrue(result.success)
        self.assertEqual(ctx.refreshes, 5)
        self.assertNotIn("助战兜底-选择首个助战", ctx.entries)
        self.assertFalse(sessions.support_fallback(ctx.root, ctx.token))

    def test_chaldea_star_map_uses_only_levels_from_the_plan(self):
        for plan_level in (None, 0, 62):
            with self.subTest(plan_level=plan_level):
                ctx = self.chaldea_context(enabled=False)
                ctx.attach.update(star_map_level="旧输入", grand_star_map_level="16")
                share = self.chaldea_share()
                share["team"]["onFieldSvts"][0].update(starMapLevel=plan_level, grandStarMapLevel=None)
                with patch("support_action.fetch_share_data", return_value=(share, None, None)), \
                     patch.object(SupportAction, "_match_fen", return_value=True) as match_fen:
                    result, _ = self.search(ctx, lambda *args: True, chaldea=True)
                self.assertTrue(result.success)
                if plan_level is None:
                    match_fen.assert_not_called()
                else:
                    self.assertEqual(match_fen.call_count, 2)   # 两帧各判一次
                    self.assertEqual(match_fen.call_args.args[-2:], (plan_level, None))

    def test_chaldea_grand_star_map_trailing_dash_in_both_frames(self):
        share = self.chaldea_share(grand=True)
        share["team"]["onFieldSvts"][0].update(starMapLevel=52, grandStarMapLevel=16)
        for text, swipes in (("+62/+16-", 0), ("+52/+16-", 0), ("+45/+16-", 1), ("+62/+15-", 1)):
            with self.subTest(text=text):
                ctx = self.chaldea_context(enabled=False)
                # 首屏两帧均有尾部横杠，只有分值未达标才应滑到下一屏。
                scores = [text, text, "+62/+16", "+62/+16"]
                with patch("support_action.fetch_share_data", return_value=(share, None, None)), \
                     patch("support_action._roi"), \
                     patch.object(SupportAction, "_ocr_fen_text", side_effect=scores) as ocr:
                    result, action = self.search(ctx, lambda *args: True, chaldea=True)
                self.assertTrue(result.success)
                self.assertEqual(action._swipe.call_count, swipes)
                self.assertEqual(ocr.call_count, 2 * (swipes + 1))
                self.assertEqual(ctx.refreshes, 0)

    def test_custom_support_uses_maa_star_map_levels(self):
        for grand, cap in ((False, "16"), (False, "0"), (False, "旧输入"), (True, "16"), (True, "0")):
            with self.subTest(grand=grand, cap=cap):
                ctx = Context(enabled=False)
                ctx.attach.update(star_map_level="62", grand_star_map_level=cap, ce_bond="any",
                                  **{"冠位助战-1号礼装-满破": "", "冠位助战-2号礼装-满破": ""})
                with patch.object(SupportAction, "_match_fen", return_value=True) as match_fen:
                    result, _ = self.search(ctx, lambda *args: True, grand=grand)
                self.assertTrue(result.success)
                self.assertEqual(match_fen.call_count, 2)
                self.assertEqual(match_fen.call_args.args[-2:], (62, int(cap) if grand else None))

    def test_invalid_custom_grand_score_names_its_own_input(self):
        with self.assertRaisesRegex(ValueError, "自定义助战.*冠位星图等级.*留空"):
            SupportAction._parse_fen_level("+16", "冠位星图等级")

    def test_inactive_grand_level_skips_ocr_for_normal_support(self):
        ctx = Context(enabled=False)
        ctx.attach.update(grand_star_map_level="16")
        with patch.object(SupportAction, "_match_fen") as match_fen:
            result, _ = self.search(ctx, lambda *args: True)
        self.assertTrue(result.success)
        match_fen.assert_not_called()

    def test_chaldea_default_disabled_does_not_fallback(self):
        ctx = self.chaldea_context(enabled=False)
        def match(*args):
            if ctx.refreshes > 10:
                ctx.tasker.stopping = True
            return False
        with patch("support_action.fetch_share_data", return_value=(self.chaldea_share(), None, None)):
            result, _ = self.search(ctx, match, chaldea=True)
        self.assertFalse(result.success)
        self.assertEqual(ctx.refreshes, 11)
        self.assertNotIn("助战兜底-选择首个助战", ctx.entries)

    def test_default_disabled_selection_invalidates_verified_formation_in_both_success_branches(self):
        for passive in (False, True):
            with self.subTest(passive=passive):
                ctx = Context(enabled=False)
                ctx.attach["skill_passive_1"] = 10 if passive else 0
                slots = tuple(FormationSlot(i, "identified", "100100", is_support=i == 3)
                              for i in range(1, 7))
                sessions.publish_verified(ctx.root, ctx.token,
                    sessions.begin_update(ctx.root, ctx.token), slots)
                result, action = self.search(ctx, lambda *args: True)
                self.assertTrue(result.success)
                self.assertEqual(action._tap.call_args.args[-2:], (50, 230 if passive else 50))
                self.assertEqual(action._match_passive.call_count, int(passive))
                self.assertIsNone(sessions.verified_snapshot(ctx.root, ctx.token))
                self.assertIsNone(sessions.read(ctx.root, ctx.token)[0])
                self.assertTrue(sessions.valid(ctx.root, ctx.token))
                self.assertFalse(sessions.support_fallback(ctx.root, ctx.token))

    def test_chaldea_default_disabled_selection_also_invalidates_verified_formation(self):
        ctx = self.chaldea_context(enabled=False)
        slots = tuple(FormationSlot(i, "identified", "100100", is_support=i == 3)
                      for i in range(1, 7))
        sessions.publish_verified(ctx.root, ctx.token,
            sessions.begin_update(ctx.root, ctx.token), slots)
        with patch("support_action.fetch_share_data", return_value=(self.chaldea_share(), None, None)), \
             patch("support_action.os.path.isfile", return_value=True):
            result, action = self.search(ctx, lambda *args: True, chaldea=True)
        self.assertTrue(result.success)
        self.assertEqual(action._tap.call_args.args[-2:], (50, 230))
        self.assertIsNone(sessions.verified_snapshot(ctx.root, ctx.token))
        self.assertIsNone(sessions.read(ctx.root, ctx.token)[0])

    def test_default_disabled_without_native_session_does_not_create_one(self):
        for missing_context_api in (False, True):
            with self.subTest(missing_context_api=missing_context_api):
                ctx = Context(enabled=False)
                sessions.finish(ctx.root, ctx.token)
                context = NS(tasker=ctx.tasker, get_node_data=ctx.get_node_data,
                             run_task=ctx.run_task) if missing_context_api else ctx
                with patch("support_action.sessions.begin") as begin:
                    result, action = self.search(context, lambda *args: True)
                self.assertTrue(result.success)
                self.assertEqual(action._tap.call_args.args[-2:], (50, 50))
                begin.assert_not_called()
                self.assertFalse(sessions.valid(ctx.root, ctx.token))

    def test_fallback_enabled_still_requires_a_native_session(self):
        ctx = Context(enabled=True)
        sessions.finish(ctx.root, ctx.token)
        result, action = self.search(ctx, lambda *args: True)
        self.assertFalse(result.success)
        action._get_detector.assert_not_called()
        action._tap.assert_not_called()

    def test_chaldea_config_errors_do_not_fallback(self):
        for error in ("disabled", "blank_source", "invalid_share", "missing_template"):
            with self.subTest(error=error):
                ctx = self.chaldea_context()
                if error == "disabled":
                    ctx.attach["chaldea_enabled"] = False
                if error == "blank_source":
                    ctx.attach["chaldea_import_source"] = ""
                share = None if error == "invalid_share" else self.chaldea_share(grand=True)
                with patch("support_action.fetch_share_data", return_value=(share, None, None)), \
                     patch("support_action.os.path.isfile", return_value=False):
                    result, action = self.search(ctx, chaldea=True)
                self.assertFalse(result.success)
                self.assertEqual(ctx.entries, [])
                self.assertFalse(sessions.support_fallback(ctx.root, ctx.token))
                action._get_detector.assert_not_called()

    def test_five_refreshes_then_fallback_and_clear_stale_formation(self):
        ctx = Context()
        slots = tuple(FormationSlot(i, "unknown", is_support=False) for i in range(1, 7))
        revision = sessions.begin_capture(ctx.root, ctx.token)
        for _ in range(REQUIRED_FRAME_COUNT):
            sessions.append_frame(ctx.root, ctx.token, revision, slots)
        sessions.publish(ctx.root, ctx.token, revision, slots, "test")
        result, action = self.search(ctx)
        self.assertTrue(result.success)
        self.assertEqual(ctx.refreshes, 5)
        self.assertEqual(ctx.entries[-1], "助战兜底-选择首个助战")
        # 初始列表和5次刷新后的列表都检查顶部及两次滑动；每次识别判两帧。
        self.assertEqual(action._match_servant.call_count, 36)
        self.assertTrue(sessions.support_fallback(ctx.root, ctx.token))
        self.assertIsNone(sessions.read(ctx.root, ctx.token)[0])

    def test_target_on_fifth_refreshed_top_row_wins_and_clears_fallback(self):
        ctx = Context()
        sessions.set_support_fallback(ctx.root, ctx.token, True)
        result, _ = self.search(ctx, lambda *args: ctx.refreshes == 5)
        self.assertTrue(result.success)
        self.assertEqual(ctx.refreshes, 5)
        self.assertNotIn("助战兜底-选择首个助战", ctx.entries)
        self.assertFalse(sessions.support_fallback(ctx.root, ctx.token))

    def test_default_disabled_continues_past_ten_until_stopped(self):
        ctx = Context(enabled=False)
        def match(*args):
            if ctx.refreshes > 10:
                ctx.tasker.stopping = True
            return False
        result, _ = self.search(ctx, match)
        self.assertFalse(result.success)
        self.assertEqual(ctx.refreshes, 11)
        self.assertNotIn("助战兜底-选择首个助战", ctx.entries)
        self.assertFalse(sessions.support_fallback(ctx.root, ctx.token))

    def test_refresh_or_first_support_failure_does_not_enable_fallback(self):
        for entry in ("助战刷新", "助战兜底-选择首个助战"):
            with self.subTest(entry=entry):
                ctx = Context()
                ctx.fail_entry = entry
                result, _ = self.search(ctx)
                self.assertFalse(result.success)
                self.assertFalse(sessions.support_fallback(ctx.root, ctx.token))

    def test_stop_before_fallback_does_not_click(self):
        ctx = Context()
        ctx.tasker.stopping = True
        action = SupportAction()
        action._tap = Mock()
        self.assertFalse(action._select_fallback(ctx, object(), ctx.root, ctx.token).success)
        action._tap.assert_not_called()

    def test_runtime_ignores_explicit_plan_share_source_and_policies(self):
        ctx = Context()
        sessions.set_support_fallback(ctx.root, ctx.token, True)
        param = {"chaldea_import_source": "must-not-fetch", "chaldea_share": {"actions": []},
                 "plan": {"turns": [{"np_order": [3]}]},
                 "skill_policy": {"auto_servant_skills": False}}
        with patch.object(battle, "fetch_share_data", side_effect=AssertionError("must not fetch")), \
             patch.object(battle, "_parse_plan", wraps=battle._parse_plan) as parse, \
             patch.object(battle, "AutoBattleRuntime") as runtime:
            runtime.return_value.run.return_value = NS(ok=True, reason="victory", turns=1)
            self.assertTrue(battle.AutoBattleAction().run(ctx, NS(custom_action_param=json.dumps(param))).success)
            parse.assert_called_once_with({})
            self.assertIsNone(runtime.call_args.kwargs["initial_formation"])
            self.assertEqual(runtime.call_args.kwargs["roster_servant_ids"], (None,) * 6)

    def test_repeat_retains_fallback_until_new_support_and_task_end_clears_it(self):
        ctx = Context()
        sessions.set_support_fallback(ctx.root, ctx.token, True)
        sessions.battle_started(ctx.root, ctx.token, 2)
        self.assertTrue(sessions.support_fallback(ctx.root, ctx.token))
        sessions.finish(ctx.root, ctx.token)
        fresh = sessions.begin(ctx.root)
        self.assertFalse(sessions.support_fallback(ctx.root, fresh))

    def test_switch_defaults_by_task_and_is_available_in_both_support_modes(self):
        options = json.loads((ROOT / "assets/options/原生自动战斗助战方式.json").read_text("utf-8"))["option"]
        task_method = "幕间与强化-使用Chaldea队伍"
        tasks_with_fallback_enabled = {"自动幕间副本", "挑战强化本"}
        self.assertEqual({
            task["name"]
            for path in (ROOT / "assets/tasks").glob("*.json")
            for task in json.loads(path.read_text("utf-8"))["task"]
            if task_method in task.get("option", [])
        }, tasks_with_fallback_enabled)

        for method, switch_name, default, mode in (
            ("原生自动战斗助战方式", "多次查找失败随机选择助战", "No", "首个助战"),
            ("原生自动战斗-启用方案助战方式", "多次查找失败随机选择助战", "No", "使用Chaldea配置"),
            ("幕间与强化-启用方案助战方式", "幕间与强化-多次查找失败随机选择助战", "Yes", "使用Chaldea配置"),
        ):
            with self.subTest(method=method):
                self.assertEqual(options[method]["default_case"], mode)
                switch = options[switch_name]
                self.assertEqual(switch["default_case"], default)
                cases = {case["name"]: case for case in options[method]["cases"]}
                for name in ("自定义助战", "使用Chaldea配置"):
                    self.assertIn(switch_name, cases[name]["option"])
                self.assertNotIn(switch_name, cases["首个助战"].get("option", []))
                for case in switch["cases"]:
                    for node in ("助战action", "Chaldea助战action"):
                        self.assertEqual(case["pipeline_override"][node]["attach"]["fallback_after_refresh"],
                                         case["name"] == "Yes")
                self.assertIn("羁绊最大化", switch["description"])

    def test_star_map_inputs_are_only_in_custom_support_options(self):
        options_dir = ROOT / "assets/options"
        methods = json.loads((options_dir / "原生自动战斗助战方式.json").read_text("utf-8"))["option"]
        battle_mode = json.loads((options_dir / "战斗方式.json").read_text("utf-8"))["option"]["battle_mode"]
        star_map = "原生自动战斗星图等级"
        grand_map = "原生自动战斗冠位星图等级"
        fields = json.loads((options_dir / f"{star_map}.json").read_text("utf-8"))["option"]
        types = json.loads((options_dir / "助战类型.json").read_text("utf-8"))["option"]["助战类型"]
        self.assertEqual([case["name"] for case in types["cases"] if grand_map in case["option"]], ["grand"])
        for name, field in ((star_map, "star_map_level"), (grand_map, "grand_star_map_level")):
            self.assertEqual([item["name"] for item in fields[name]["inputs"]], [field])
            self.assertEqual(fields[name]["pipeline_override"]["助战action"]["attach"], {field: "{" + field + "}"})
        for case in battle_mode["cases"]:
            self.assertNotIn(star_map, case.get("option", []))
        for method in (key for key, value in methods.items() if value["label"] == "助战方式"):
            with self.subTest(method=method):
                self.assertEqual([case["name"] for case in methods[method]["cases"]
                                  if star_map in case.get("option", [])], ["自定义助战"])


if __name__ == "__main__":
    unittest.main()

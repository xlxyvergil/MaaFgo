"""虚数大海战的通关判定和入口复核。"""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_main_story import Context
from main_interlude_action import ImaginaryVoyageRunner, MainInterludeAction
from main_story_action import StoryMapTargetNotFound, StoryRunner, StoryStopped


class MainInterludeTests(unittest.TestCase):
    def test_selected_story_creates_runner(self):
        context = Context()
        context.nodes["主线物语-配置"] = {"attach": {"story": "imaginary_voyage"}}
        self.assertIsInstance(MainInterludeAction().create_runner(context), ImaginaryVoyageRunner)

    def test_completion_requires_final_title_and_confirmed_story_return(self):
        for title_hit, kind in ((False, "story"), (True, "battle"), (True, "story")):
            with self.subTest(title_hit=title_hit, kind=kind):
                runner = ImaginaryVoyageRunner(Context())
                runner.frame = Mock()
                current = SimpleNamespace(box=[698, 196, 1, 1])
                runner.reco = Mock(return_value=current)
                runner.ctx.run_recognition = Mock(return_value=SimpleNamespace(hit=title_hit))
                with patch.object(StoryRunner, "enter", return_value=kind) as enter:
                    self.assertEqual(runner.enter(current), kind)
                enter.assert_called_once_with(current)
                self.assertEqual(runner.finished, title_hit and kind == "story")
                recognition_override = runner.ctx.run_recognition.call_args.kwargs["pipeline_override"]
                roi = recognition_override["虚数大海战-暗幕标题"]["recognition"]["param"]["roi"]
                self.assertEqual(roi, [770, 107, 350, 58])

    def test_lost_next_never_clicks_old_position(self):
        runner = ImaginaryVoyageRunner(Context())
        runner.frame = Mock()
        runner.reco = Mock(return_value=None)
        with patch.object(StoryRunner, "enter") as enter:
            with self.assertRaisesRegex(StoryStopped, "下一个"):
                runner.enter(SimpleNamespace(box=[698, 196, 1, 1]))
        enter.assert_not_called()

    def test_scripted_sortie_requires_the_same_quest_with_blue_progress(self):
        runner = ImaginaryVoyageRunner(Context())
        runner.scripted_sortie = True
        title = "虚数大海战-鱼雷手渔场第二节"
        blue_progress = "虚数大海战-鱼雷手首段完成"
        next_node = "主线-地图NEXT"
        target = object()
        map_image = {"虚数大海战-地图", next_node}
        panel = {"虚数大海战-副本列表"}
        runner.reco = Mock(side_effect=lambda node, image: target if node in image else None)
        runner.open_panel = Mock()
        runner.frame = Mock(side_effect=[panel | {blue_progress}, panel | {title, blue_progress}])

        self.assertFalse(runner.finished_during_battle_entry(panel | {title}))
        self.assertFalse(runner.finished_during_battle_entry(map_image))
        self.assertTrue(runner.finished_during_battle_entry(map_image))
        self.assertFalse(runner.finished_during_battle_entry(panel | {title, blue_progress}))
        self.assertEqual(runner.open_panel.call_count, 2)
        runner.open_panel.assert_called_with(target)

    def test_locked_next_closes_list_and_switches_to_scanning_until_threshold(self):
        context = Context()
        runner = ImaginaryVoyageRunner(context)
        runner.pause = Mock()
        lock = "虚数大海战-探查点数解锁提示"
        points = "虚数大海战-当前探查点数"
        tile = "虚数大海战-可扫描地格"
        next_node = "主线-地图NEXT"
        hits = {
            "虚数大海战-地图标题": object(),
            "主线-列表后退": SimpleNamespace(box=[10, 8, 160, 70]),
            lock: SimpleNamespace(best_result=SimpleNamespace(text="虚数探查点数达8,000以上后开放")),
            points: SimpleNamespace(best_result=SimpleNamespace(text="现在 7,500")),
            tile: object(),
            next_node: object(),
        }
        runner.reco = Mock(side_effect=lambda node, image: hits.get(node))

        self.assertTrue(runner.interrupt(set()))
        self.assertEqual([action[0] for action in context.actions], ["主线-列表后退"])
        self.assertEqual(runner.map_target(set()), (tile, hits[tile]))
        hits[points].best_result.text = "现在 8,100"
        self.assertEqual(runner.map_target(set()), (next_node, hits[next_node]))
        self.assertIsNone(runner.scan_goal)

    def test_new_scanner_notice_takes_priority_over_the_scan_menu(self):
        context = Context()
        runner = ImaginaryVoyageRunner(context)
        notice = "虚数大海战-关闭新扫描器说明"
        scan_menu = "虚数大海战-扫描方式"

        self.assertTrue(runner.interrupt({notice, scan_menu}))
        self.assertEqual([action[0] for action in context.actions], [notice])

    def test_fourth_sea_shadow_lock_keeps_scanning_after_the_points_threshold(self):
        runner = ImaginaryVoyageRunner(Context())
        runner.pause = Mock()
        runner.points = Mock(side_effect=[None, 113600, 113600])
        lock = {"虚数大海战-地图标题", "主线-列表后退", "虚数大海战-第四海域敌影解锁提示"}

        self.assertTrue(runner.interrupt(lock))
        self.assertEqual(runner.scan_goal, 113601)
        tile = "虚数大海战-可扫描地格"
        self.assertEqual(runner.map_target({"主线-地图NEXT", tile})[0], tile)

    def test_scan_crossing_threshold_recenters_only_if_next_is_out_of_view(self):
        for next_is_visible in (False, True):
            with self.subTest(next_is_visible=next_is_visible):
                runner = ImaginaryVoyageRunner(Context())
                runner.scan_goal = 8000
                runner.points = Mock(side_effect=[7800, 8200, 8400, 8400])
                runner.frame = Mock(return_value=set())
                runner.pause = Mock()
                runner.on_map = Mock(return_value=True)
                runner.reco = Mock(side_effect=lambda node, image: (
                    object() if node == "主线-地图NEXT" and next_is_visible else None
                ))
                runner.reopen_map = Mock()
                runner.collect_points("虚数大海战-执行扫描", SimpleNamespace(box=[720, 196, 112, 33]), set(), "海域扫描")
                self.assertEqual(runner.reopen_map.call_count, int(not next_is_visible))
                self.assertIsNone(runner.scan_goal)

    def test_recovery_closes_both_command_code_screens_before_checking_points(self):
        context = Context()
        runner = ImaginaryVoyageRunner(context)
        reveal = "虚数大海战-收取指令纹章"
        detail = "虚数大海战-关闭指令纹章详情"
        runner.frame = Mock(side_effect=[{reveal}, {detail}, {"map"}, {"map"}])
        runner.pause = Mock()
        runner.points = Mock(side_effect=[28100, 28700, 28700, None])
        runner.on_map = Mock(side_effect=lambda image: "map" in image)

        start = "虚数大海战-开始回收漂流物"
        runner.collect_points(start, SimpleNamespace(box=[820, 535, 110, 50]), set(), "回收漂流物")

        self.assertEqual([action[0] for action in context.actions], [start, reveal, detail])

    def test_reinforcement_confirms_before_selecting_a_card_behind_the_modal(self):
        context = Context()
        runner = ImaginaryVoyageRunner(context)
        confirmation = "虚数大海战-确认援护并出击"
        recommendation = "虚数大海战-选择推荐援护"
        first = "虚数大海战-选择千代纸突击队"
        menu = {"虚数大海战-援护请求标题", recommendation, first}
        modal = menu | {"虚数大海战-援护确认标题", confirmation}

        self.assertTrue(runner.request_reinforcement(menu))
        self.assertTrue(runner.request_reinforcement(modal))
        self.assertEqual([action[0] for action in context.actions], [recommendation, confirmation])

    def test_torpedo_final_requests_arts_support_and_scopes_strategy_to_its_fixed_party(self):
        context = Context()
        runner = ImaginaryVoyageRunner(context)
        runner.frame = Mock()
        current = SimpleNamespace(box=[698, 196, 1, 1])
        runner.reco = Mock(return_value=current)
        runner.ctx.run_recognition = Mock(side_effect=lambda node, *args, **kwargs: SimpleNamespace(
            hit=(node == "虚数大海战-鱼雷手渔场末节"),
        ))
        with patch.object(StoryRunner, "enter", return_value="battle"):
            runner.enter(current)

        runner.current_restricted = True
        runner.reco.side_effect = lambda node, image: current if node in {
            "虚数大海战-援护请求标题", "虚数大海战-选择齐声呐喊", "虚数大海战-选择推荐援护"
        } else None
        self.assertTrue(runner.request_reinforcement(set()))
        self.assertEqual([action[0] for action in context.actions], ["虚数大海战-选择齐声呐喊"])
        node = runner.battle_override(True)["原生自动战斗入口"]
        self.assertEqual(node["attach"]["native_battle_config_node"], "虚数大海战-鱼雷手渔场末节策略")
        runner.current_restricted = False
        self.assertNotIn("native_battle_config_node", runner.battle_override(False)["原生自动战斗入口"]["attach"])
        runner.reset_restriction_state()
        self.assertFalse(runner.torpedo_final)

    def test_searches_shadow_enemies_only_after_the_free_exploration_pass(self):
        runner = ImaginaryVoyageRunner(Context())
        target = object()
        passes = []

        def locate(_runner):
            passes.append(runner.search_shadows)
            if not runner.search_shadows:
                raise StoryMapTargetNotFound("未找到目标")
            return target

        with patch.object(StoryRunner, "locate", locate):
            with self.assertRaises(StoryMapTargetNotFound):
                runner.locate()
            runner.scan_goal = 13000
            self.assertIs(runner.locate(), target)
        self.assertEqual(passes, [False, False, True])

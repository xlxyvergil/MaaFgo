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

    def test_maintenance_over_visible_map_stops_before_any_click(self):
        context = Context([{"虚数大海战-服务器维护", "虚数大海战-地图", "主线-地图NEXT"}])
        with self.assertRaisesRegex(StoryStopped, "服务器维护中"):
            ImaginaryVoyageRunner(context).locate()
        self.assertFalse(context.actions)

    def test_missing_support_during_loading_stops_without_exiting_game(self):
        runner = ImaginaryVoyageRunner(Context())
        with self.assertRaisesRegex(StoryStopped, "该支援角色不存在"):
            runner.interrupt({"全局-支援不存在"}, entering=True, forming=True)
        self.assertFalse(runner.ctx.actions)
        self.assertFalse(runner.finished)

    def test_terminal_return_requires_final_title_story_and_reward(self):
        for final, story, reward in ((True, True, True), (False, True, True),
                                     (True, False, True), (True, True, False)):
            with self.subTest(final=final, story=story, reward=reward):
                panel = {"虚数大海战-副本列表", "主线-列表NEXT"}
                if final:
                    panel.add("虚数大海战-暗幕标题")
                frames = [panel]
                if story:
                    frames.extend([{"跳过剧情-点击跳过"}, {"跳过剧情-确认跳过"}])
                if reward:
                    frames.append({"主线-任务完成报酬"})
                frames.append({"地图导航-主界面"})
                ctx = Context(frames, {"transition_timeout": 15})
                runner = ImaginaryVoyageRunner(ctx)
                now = [0.0]
                runner.clock = lambda: now[0]
                runner.sleep = lambda dt: now.__setitem__(0, now[0] + dt)
                if final and story and reward:
                    self.assertEqual(runner.enter(None), "story")
                    self.assertTrue(runner.finished)
                    self.assertGreater(ctx.recognitions.count("地图导航-主界面"), 1)
                else:
                    with self.assertRaisesRegex(StoryStopped, "进本超时"):
                        runner.enter(None)
                    self.assertFalse(runner.finished)
                self.assertFalse(runner.final_story)

    def test_lost_next_never_clicks_old_position(self):
        runner = ImaginaryVoyageRunner(Context())
        runner.frame = Mock()
        runner.reco = Mock(return_value=None)
        with patch.object(StoryRunner, "enter") as enter:
            with self.assertRaisesRegex(StoryStopped, "下一个"):
                runner.enter(SimpleNamespace(box=[698, 196, 1, 1]))
        enter.assert_not_called()

    def test_nautilus_is_only_searched_below_a_fresh_map_marker(self):
        context = Context()
        runner = ImaginaryVoyageRunner(context)
        ship = SimpleNamespace(hit=True, box=[1021, 351, 58, 28])
        for scale, x, y in ((0.75, 1104, 358), (1.0, 1050, 304)):
            marker = SimpleNamespace(hit=True, box=[x, y, 1, 1], raw_detail={"best": {"detail": {"scale": scale}}})
            context.run_recognition = Mock(side_effect=[marker, ship])
            image = object()
            self.assertIs(runner.reco("主线-地图NEXT", image), ship)
            node = "虚数大海战-鹦鹉螺号船身"
            context.run_recognition.assert_called_with(node, image, pipeline_override={
                node: {"recognition": {"param": {"roi": [x - 55, y, 100, 90]}}},
            })
            context.run_recognition = Mock(side_effect=[marker, None, None])
            self.assertIs(runner.reco("主线-地图NEXT", image), marker)
            self.assertEqual(context.run_recognition.call_count, 3 if scale == 1.0 else 2)
        context.run_recognition = Mock(return_value=None)
        self.assertIsNone(runner.reco("主线-地图NEXT", image))
        context.run_recognition.assert_called_once_with("主线-地图NEXT", image)

    def test_fifth_act_shadow_must_be_under_a_native_scale_next(self):
        runner = ImaginaryVoyageRunner(Context())
        image = object()
        enemy = SimpleNamespace(hit=True, box=[612, 335, 55, 52])
        for y in (332, 340):
            marker = SimpleNamespace(hit=True, box=[640, y, 1, 1], raw_detail={"best": {"detail": {"scale": 1.0}}})
            runner.ctx.run_recognition = Mock(side_effect=[marker, None, enemy])
            self.assertIs(runner.reco("主线-地图NEXT", image), enemy)
            node = "虚数大海战-主线敌影"
            runner.ctx.run_recognition.assert_called_with(node, image, pipeline_override={
                node: {"recognition": {"param": {"roi": [604, y - 26, 72, 94]}}},
            })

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
        scan_menu = "虚数大海战-选择刑部结界扫描"

        self.assertTrue(runner.map_target_opened({"虚数大海战-新扫描器说明"}))
        self.assertTrue(runner.interrupt({notice, scan_menu}))
        self.assertEqual([action[0] for action in context.actions], [notice])

    def test_map_reads_points_once_and_does_not_probe_modal_titles(self):
        context = Context()
        runner = ImaginaryVoyageRunner(context)
        runner.points = Mock(side_effect=[8000, 7500])
        tile = "虚数大海战-可扫描地格"
        image = {"虚数大海战-地图标题", tile}
        self.assertFalse(runner.interrupt(image))
        self.assertNotIn("虚数大海战-扫描方式", context.recognitions)
        self.assertNotIn("虚数大海战-漂流物确认标题", context.recognitions)
        self.assertEqual(runner.map_target(image)[0], tile)
        self.assertEqual(runner.scan_goal, 8000)
        self.assertEqual(runner.points.call_count, 2)

    def test_scan_waits_for_confirmation_before_collecting(self):
        execute = "虚数大海战-执行扫描"
        menu = "虚数大海战-选择刑部结界扫描"
        context = Context([set(), {"虚数大海战-扫描确认文字", execute}])
        runner = ImaginaryVoyageRunner(context)
        runner.pause = Mock()
        runner.collect_points = Mock()
        self.assertTrue(runner.interrupt({menu}))
        self.assertEqual([name for name, _ in context.actions], [menu])
        self.assertEqual(runner.collect_points.call_args.args[0], execute)

    def test_skip_story_checks_only_while_exploring_a_confirmed_map(self):
        runner = ImaginaryVoyageRunner(Context())
        runner.scan_goal = 40000
        title = {"虚数大海战-地图标题"}
        bare_map = title | {"虚数大海战-返回管理室"}
        with patch.object(StoryRunner, "interrupt", return_value=False) as common:
            self.assertFalse(runner.interrupt(bare_map, forming=True))
            common.assert_not_called()
            runner.interrupt(title, forming=True)
            runner.interrupt(bare_map, forming=True, entering=True)
            runner.interrupt(bare_map | {"主线-编队弹窗关闭保底"}, forming=True)
            runner.scan_goal = None
            runner.interrupt(bare_map, forming=True)
            self.assertEqual(common.call_count, 4)

    def test_reinforcement_notice_over_visible_map_precedes_swiping(self):
        context = Context()
        runner = ImaginaryVoyageRunner(context)
        runner.scan_goal = 57000
        notice = "虚数大海战-关闭海域通知"
        image = {"虚数大海战-地图标题", "虚数大海战-返回管理室", notice}
        self.assertTrue(runner.map_target_opened(image))
        self.assertTrue(runner.interrupt(image, forming=True))
        scanner = "主线-右上公告关闭"
        self.assertTrue(runner.map_target_opened({scanner}))
        self.assertTrue(runner.interrupt({scanner}, forming=True))
        self.assertEqual([name for name, _ in context.actions], [notice, scanner])

    def test_missing_recovery_button_never_clicks_the_row_behind_the_modal(self):
        context = Context()
        runner = ImaginaryVoyageRunner(context)
        image = {"虚数大海战-地图标题", "主线-列表后退",
                 "虚数大海战-漂流物列表", "虚数大海战-漂流物确认标题"}
        with self.assertRaisesRegex(StoryStopped, "任务开始"):
            runner.interrupt(image)
        self.assertFalse(context.actions)

    def test_fourth_sea_shadow_lock_keeps_scanning_after_the_points_threshold(self):
        runner = ImaginaryVoyageRunner(Context())
        runner.pause = Mock()
        runner.points = Mock(side_effect=[None, 113600, 113600])
        lock = {"虚数大海战-地图标题", "主线-列表后退", "虚数大海战-第四海域敌影解锁提示"}

        self.assertTrue(runner.interrupt(lock))
        self.assertEqual(runner.scan_goal, 113601)
        tile = "虚数大海战-可扫描地格"
        self.assertEqual(runner.map_target({"主线-地图NEXT", tile})[0], tile)

    def test_abyss_lock_resumes_exploration_and_ignores_the_locked_ship_marker(self):
        runner = ImaginaryVoyageRunner(Context())
        runner.pause = Mock()
        panel = {"虚数大海战-地图标题", "主线-列表后退", "虚数大海战-深渊解锁提示"}
        self.assertTrue(runner.interrupt(panel, forming=True))
        self.assertTrue(runner.exploring_abyss)
        self.assertEqual([name for name, _ in runner.ctx.actions], ["主线-列表后退"])
        self.assertFalse(runner.finished)
        scan = "虚数大海战-深渊扫描"
        image = {"主线-地图NEXT", "虚数大海战-当前深渊", scan}
        self.assertEqual(runner.map_target(image)[0], scan)
        with self.assertRaisesRegex(StoryStopped, "选择“深渊”"):
            runner.map_target({scan})

    def test_only_the_key_under_next_can_interrupt_abyss_scans(self):
        runner = ImaginaryVoyageRunner(Context())
        runner.exploring_abyss = True
        key = SimpleNamespace(box=[303, 331, 55, 61])
        scan = "虚数大海战-深渊扫描"
        marker = "主线-地图NEXT"
        hits = {"虚数大海战-当前深渊": True, "虚数大海战-幕外入口": key, scan: object()}
        runner.reco = Mock(side_effect=lambda name, image: hits.get(name))
        runner.ctx.run_recognition = Mock(return_value=SimpleNamespace(hit=True))
        self.assertEqual(runner.map_target(None)[0], scan)
        hits[marker] = SimpleNamespace(box=[1050, 320, 1, 1])
        self.assertEqual(runner.map_target(None)[0], scan)
        hits[marker] = SimpleNamespace(box=[330, 332, 1, 1])
        self.assertEqual(runner.map_target(None), (marker, key))
        badge = "虚数大海战-幕外开放角标"
        runner.ctx.run_recognition.assert_called_with(badge, None, pipeline_override={
            badge: {"recognition": {"param": {"roi": [335, 291, 56, 60]}}},
        })
        hits[marker] = SimpleNamespace(box=[330, 279, 1, 1])
        self.assertEqual(runner.map_target(None), (marker, key))
        runner.ctx.run_recognition.return_value = SimpleNamespace(hit=False)
        self.assertEqual(runner.map_target(None)[0], scan)

    def test_map_search_rechecks_late_next_once_without_delaying_exploration(self):
        runner = ImaginaryVoyageRunner(Context())
        nodes = runner.map_swipe_nodes()
        self.assertEqual(next(nodes), "全局空节点")
        self.assertEqual(next(nodes), "虚数大海战-向右下查找")
        runner.scan_goal = 8000
        self.assertEqual(next(runner.map_swipe_nodes()), "虚数大海战-向右下查找")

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

    def test_covered_marker_after_clear_recenters_only_once_per_search(self):
        context = Context()
        runner = ImaginaryVoyageRunner(context)
        runner.points = Mock(side_effect=[113000, 113400] * 2)
        back = "虚数大海战-返回管理室"
        node, result = runner.map_target({back})
        self.assertEqual(node, back)
        runner.open_panel(result, node)
        self.assertEqual([name for name, _ in context.tasks], ["虚数大海战-重新进入剧情地图"])
        self.assertIsNone(runner.map_target({back}))
        self.assertEqual(runner.map_target({back, "主线-地图NEXT"})[0], "主线-地图NEXT")

    def test_recovery_closes_both_command_code_screens_before_checking_points(self):
        context = Context()
        runner = ImaginaryVoyageRunner(context)
        reveal = "虚数大海战-收取卡片奖励"
        detail = "虚数大海战-关闭奖励详情"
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

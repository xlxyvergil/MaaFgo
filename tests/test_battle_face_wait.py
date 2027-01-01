"""Exercise the actual scene recognizer ordering on post-selection frames."""
from collections import Counter
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from battle.core.enums import CardColor, PrimitiveKind, Scene
from battle.core.models import BattleAction, BattleState, CardPick, CommandCard, Confidence
from battle.core.policy import StrategyProfile
from battle.runtime.runtime import AutoBattleRuntime


COMPLETE = "战斗_任务完成"
SKIP = "跳过剧情-点击跳过"
RETRY = "战斗-出卡后下载重试"
MAIN = "战斗_主界面"


class AttackWait(unittest.TestCase):
    def wait(self, frames, *, np_slot=1, guard=True, timeout=30, faces=None, local=False, unavailable_np=False):
        index = iter(range(len(frames)))
        clock = [0.]
        reads, closes = [], []

        def recognize(name, frame, **kwargs):
            reads.append((frame, name))
            return NS(hit=name in frames[frame])

        ctx = NS(tasker=NS(stopping=False), run_recognition=recognize,
                 get_node_data={"结算-羁绊满停止": {"enabled": guard}}.get,
                 run_task=Mock(return_value=NS(status=NS(succeeded=True))))
        ctrl = NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: next(index))))
        rt = AutoBattleRuntime(ctx, ctrl, NS(plan=None), StrategyProfile())
        rt.executor = Mock()
        rt.executor.tap_top_right_close.side_effect = lambda: closes.append(reads[-1][0])
        rt._wait_counts = Counter()
        picks = (CardPick(PrimitiveKind.SELECT_NP, np_slot),
                 CardPick(PrimitiveKind.SELECT_CARD, 2), CardPick(PrimitiveKind.SELECT_CARD, 3))
        if faces is not None:
            picks = tuple(CardPick(PrimitiveKind.SELECT_CARD, i) for i in faces)

        def sleep(seconds):
            clock[0] += seconds

        with patch("battle.runtime.runtime.time.sleep", side_effect=sleep), \
                patch("battle.runtime.runtime.time.monotonic", side_effect=lambda: clock[0]), \
                patch("battle.runtime.runtime.perception.supports_local_victory", return_value=local), \
                patch("battle.runtime.runtime._ANIMATION_TIMEOUT_S", timeout):
            action = BattleAction(None, picks)
            if unavailable_np:
                # Keep validation, NP replacement, submission and animation polling on the real run path.
                hand = BattleState(Scene.COMMAND_SELECTION, Confidence(1), tuple(
                    CommandCard(i, CardColor.BUSTER, None, Confidence(1)) for i in range(1, 6)), (), ())
                rt._observe = Mock(side_effect=[hand, BattleState(Scene.VICTORY, Confidence(1), (), (), ())])
                rt._decide = Mock(return_value=action)
                with patch.object(rt, "_replace_unavailable_np_picks", wraps=rt._replace_unavailable_np_picks) as swap:
                    result = rt.run()
                swap.assert_called_once_with(action, hand)
                self.assertEqual(result.reason, "victory")
                ok = result.ok
            else:
                self.assertTrue(rt._execute_selection(action))
                ok = rt._wait_turn_settled()
        return ok, rt, lambda name: [f for f, n in reads if n == name], closes

    def test_face_attack_only_throttles_fallback_ocr_not_battle_markers(self):
        ok, rt, seen, closes = self.wait([set()] * 12 + [{MAIN}], faces=(2, 5, 1))
        self.assertTrue(ok)
        self.assertEqual(seen(COMPLETE), [0, 4, 8])
        self.assertEqual(seen(SKIP), seen(COMPLETE))
        self.assertEqual(seen(MAIN), list(range(13)))
        for name in ("战斗_胜利", "战斗_失败", RETRY):
            self.assertEqual(seen(name), list(range(12)))
        self.assertEqual(rt._wait_counts["face_light_frames"], 9)
        self.assertFalse(rt._face_attack_submitted)
        self.assertEqual(closes, [])

    def test_light_frames_preserve_local_victory_and_full_fallback(self):
        corner, full = "战斗_战利品下一步", "战斗_胜利"
        for frames, expected in (([set(), {corner}], [0, 1]), ([set(), set(), {full}], [0, 1])):
            ok, rt, seen, closes = self.wait(frames, faces=(1, 2, 3), guard=False, local=True)
            self.assertTrue(ok)
            self.assertEqual(seen(corner), expected)
            self.assertEqual(rt._post_attack_terminal, Scene.VICTORY)
            self.assertEqual(closes, [])

    def test_padded_face_hand_keeps_full_checks(self):
        for picks in [(2, 3), (1, 1, 2), (2, 3, 6)]:
            with self.subTest(picks=picks):
                ok, rt, seen, _ = self.wait([set()] * 3 + [{MAIN}], faces=picks)
                self.assertTrue(ok)
                self.assertEqual(seen(COMPLETE), [0, 1, 2])
                self.assertEqual(seen(SKIP), seen(COMPLETE))
                self.assertFalse(rt._wait_counts["face_light_frames"])

    def test_failed_card_submission_clears_previous_wait_mode(self):
        rt = AutoBattleRuntime(NS(), NS(), NS(plan=None), StrategyProfile())
        rt.executor = Mock()
        picks = tuple(CardPick(PrimitiveKind.SELECT_CARD, i) for i in (1, 2, 3))
        with patch("battle.runtime.runtime.time.sleep"):
            self.assertTrue(rt._execute_selection(BattleAction(None, picks)))
            rt.executor.select_card.side_effect = [True, True, False]
            self.assertFalse(rt._execute_selection(BattleAction(None, picks)))
        self.assertFalse(rt._face_attack_submitted)

    def test_face_terminal_disconnect_and_stuck_submission(self):
        for node, scene in (("战斗_胜利", Scene.VICTORY), ("战斗_失败", Scene.DEFEAT)):
            with self.subTest(node=node):
                ok, rt, _, _ = self.wait([set(), {node}], faces=(1, 2, 3))
                self.assertTrue(ok)
                self.assertEqual(rt._post_attack_terminal, scene)
        ok, rt, seen, _ = self.wait([set(), {RETRY}, {COMPLETE}], faces=(1, 2, 3))
        self.assertTrue(ok)
        rt.ctx.run_task.assert_called_once_with("战斗-出卡后下载重试")
        self.assertEqual(seen(COMPLETE), [0, 2])
        ok, rt, _, _ = self.wait([set()] + [{"战斗_选卡场景"}] * 8, faces=(2, 4, 5))
        self.assertFalse(ok)
        self.assertEqual(rt._post_attack_failure_reason, "card_selection_not_submitted")

    def test_face_story_reverts_to_full_checks_and_light_frames_never_tap(self):
        ok, rt, seen, closes = self.wait([set()] * 4 + [{SKIP}, {SKIP}, {COMPLETE}],
                                          guard=False, faces=(1, 2, 3))
        self.assertTrue(ok)
        self.assertEqual(seen(SKIP), [0, 4, 5])
        self.assertEqual(rt.ctx.run_task.call_count, 2)
        self.assertEqual(closes, [0])
        ok, rt, seen, _ = self.wait([set(), {COMPLETE}], timeout=1.7, faces=(1, 2, 3))
        self.assertTrue(ok)
        self.assertEqual(seen(COMPLETE), [0, 1])

    def test_unavailable_np_replaced_during_battle_keeps_full_polling(self):
        ok, rt, seen, _ = self.wait([set()] * 3 + [{"战斗_胜利"}], unavailable_np=True)
        self.assertTrue(ok)
        rt.executor.select_np.assert_not_called()
        self.assertEqual([c.args[0] for c in rt.executor.select_card.call_args_list], [2, 3, 1])
        self.assertEqual(seen(COMPLETE), [0, 1, 2])
        self.assertEqual(seen(SKIP), [0, 1, 2])

    def test_out_of_range_np_normalization_keeps_full_polling(self):
        ok, rt, seen, _ = self.wait([set()] * 3 + [{MAIN}], np_slot=4)
        self.assertTrue(ok)
        rt.executor.select_np.assert_not_called()
        self.assertEqual(seen(COMPLETE), [0, 1, 2])
        self.assertEqual(seen(SKIP), seen(COMPLETE))

    def test_np_hand_keeps_full_checks(self):
        ok, _, seen, _ = self.wait([set()] * 3 + [{MAIN}])
        self.assertTrue(ok)
        self.assertEqual(seen(COMPLETE), [0, 1, 2])

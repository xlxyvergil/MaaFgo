import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from agent.battle_editor.ai_team.training import list_training, update_training
from agent.battle_editor.storage import EditorError


class TrainingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_patch_clear_and_delete(self):
        self.assertEqual(list_training(self.root), [])
        update_training(self.root, 604200, {"np": 1})
        row = update_training(self.root, 604200, {"skills": [10, 9, 8]})
        self.assertEqual((row["np"], row["skills"]), (1, [10, 9, 8]))
        self.assertTrue(row["updatedAt"])
        self.assertEqual(list_training(self.root), [row])
        file = self.root / "config/BattleEditor/ai-team/training.json"
        self.assertEqual(json.loads(file.read_text("utf-8"))["source"], "declared")
        self.assertIsNone(update_training(self.root, 604200, {"np": None})["np"])
        self.assertEqual(update_training(self.root, 604200, {})["deleted"], True)
        self.assertEqual(list_training(self.root), [])

    def test_only_valid_declared_levels_reach_disk(self):
        for fields in ({"np": 0}, {"np": 6}, {"np": True}, {"skills": [10, 9]},
                       {"skills": [11, 10, 10]}, {"skills": [1, False, 2]}, {"level": 1}):
            with self.subTest(fields=fields), self.assertRaises(EditorError):
                update_training(self.root, 604200, fields)
        self.assertEqual(list_training(self.root), [])

    def test_chat_and_manual_updates_preserve_both_fields(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(update_training, self.root, 604200, data)
                       for data in ({"np": 2}, {"skills": [8, 9, 10]})]
            for result in results:
                result.result()
        row, = list_training(self.root)
        self.assertEqual((row["np"], row["skills"]), (2, [8, 9, 10]))

    def test_invalid_stored_declaration_is_not_overwritten(self):
        update_training(self.root, 604200, {"np": 1})
        file = self.root / "config/BattleEditor/ai-team/training.json"
        file.write_text('{"entries": {}}', "utf-8")
        with self.assertRaisesRegex(EditorError, "格式有误"):
            update_training(self.root, 604200, {"np": 3})
        self.assertEqual(file.read_text("utf-8"), '{"entries": {}}')

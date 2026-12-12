"""Quest lookup uses selected records from saved Atlas CN responses, with no network."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from agent.battle_editor import common_teams
from agent.battle_editor.ai_team import quests


FIXTURE = Path(__file__).parent / "fixtures/ai_team/atlas-cn.json"


class PublicQuestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.recorded = json.loads(FIXTURE.read_text("utf-8"))["responses"]
        self.reads = []

        def saved_response(url, expected, label):
            path = url.removeprefix(common_teams.ATLAS_URL)
            self.reads.append(path)
            return self.recorded[path]

        self.remote = self.enterContext(patch.object(common_teams, "_event_json", side_effect=saved_response))
        self.enterContext(patch.object(common_teams, "common_team_event_catalog", return_value={"events": []}))

    def find(self, query):
        return quests.search_quests(query, project_root=self.root)

    def by_key(self, key):
        return quests.quest_by_key(key, project_root=self.root)

    def test_local_alias_requested_section_and_chaldea_last_phase(self):
        quest, = self.find("帮我配一下小次郎的幕间物语第一节，助战借美狄亚")
        self.assertEqual(quest["name"], "LEGEND OF THE SAMURAI")
        self.assertEqual(quest["key"], "interlude:91600101:phase:1")
        self.assertEqual(quest["questIds"], [91600101])
        self.assertEqual(quest["phase"], 2)
        self.assertIn("小次郎", quest["detail"])
        self.assertIn("第 1 小节", quest["detail"])
        self.assertIn("分享查询第 2 小节", quest["detail"])
        self.assertEqual(self.by_key(quest["key"])["phase"], 2)
        self.assertNotIn("/nice/CN/servant/500100", self.reads)
        self.assertEqual(self.find("小次郎的幕间物语第三节"), [])

    def test_second_section_is_distinct_from_second_interlude_and_rankups_are_excluded(self):
        sections = self.find("剑阶阿尔托莉雅·潘德拉贡的幕间物语第二小节")
        self.assertEqual([q["questIds"] for q in sections], [[91100101], [91100102]])
        second, = self.find("剑阶阿尔托莉雅·潘德拉贡的第二篇幕间")
        self.assertEqual(second["key"], "interlude:91100102")
        self.assertEqual(second["phase"], 3)
        self.assertEqual(self.by_key("interlude:100100:2"), second)
        self.assertIsNone(self.by_key("interlude:100100:3"))

    def test_real_empty_morgan_relations_and_direct_title(self):
        self.assertEqual(self.find("摩根的幕间物语第二节"), [])
        self.assertIn("/nice/CN/servant/704000", self.reads)
        match, = self.find("帮我找幕间物语《圣剑觉醒》第2节")
        self.assertEqual((match["questIds"], match["phase"]), ([91100102], 3))
        self.assertIsNone(self.by_key("interlude:91100102:phase:4"))
        self.assertIsNone(self.by_key("interlude:94026514"))
        short, = self.find("幕间物语《他》")
        self.assertEqual(short["key"], "interlude:91402501")
        self.assertEqual(self.find("把他换掉"), [])

    def test_local_public_nicknames_can_identify_training_subjects_and_interludes(self):
        self.assertEqual(quests.mentioned_servant_ids("光狐是宝1，请换术呆毛"), [504500, 604200])
        self.assertEqual(quests.mentioned_servant_ids("C呆毛", exact=True), [504500])
        self.assertFalse(self.reads)
        quest, = self.find("C妈的幕间物语")
        self.assertEqual(quest["key"], "interlude:91500101")

    def test_main_chapter_title_spot_and_canonical_keys(self):
        group = self.find("冬木的主线 Free 本")
        self.assertEqual({q["key"] for q in group}, {"main:93000001", "main:93000002"})
        first, = self.find("主线冬木的未确认坐标Ｘ－Ａ")
        self.assertEqual(first["name"], "宅邸残迹")
        exact, = self.find("奥尔良的贞德诞生之地")
        self.assertEqual(self.by_key(exact["key"]), exact)
        self.assertEqual((exact["kind"], exact["questIds"], exact["phase"]), ("main", [93000101], 3))
        self.assertIsNone(self.by_key("main:94024970"))  # Free type, but the war is an event.
        self.assertIsNone(self.by_key("main:93000001:phase:2"))

    def test_grand_and_event_reuse_original_catalogues_and_event_quest_last_phase(self):
        archer = self.find("弓冠 100++")
        self.assertTrue(archer)
        self.assertTrue(all(q["key"].startswith("archer-") and q["detail"] == "弓 · 100++" for q in archer))
        self.assertEqual(self.by_key(archer[0]["key"]), archer[0])
        self.assertFalse(self.reads)
        events = {"events": [{"id": "42", "name": "示例活动"}]}
        free = {"99": {"id": "99", "name": "活动关卡", "phase": 3, "questIds": [99], "level": "90++"}}
        with patch.object(common_teams, "common_team_event_catalog", return_value=events), \
                patch.object(common_teams, "_quests_for_event", return_value=free) as lookup:
            item, = self.find("示例活动 90++")
            self.assertEqual(item["key"], "event:42:99")
            self.assertEqual(self.by_key(item["key"]), item)
            self.assertEqual(item["phase"], 3)
            lookup.assert_called_with("42")

    def test_public_project_cache_and_existing_common_team_pagination(self):
        q, = self.find("美狄亚的幕间物语")
        self.remote.side_effect = AssertionError("warm lookup made a network call")
        self.assertEqual(self.find("美狄亚的幕间物语"), [q])
        cache = self.root / "config/BattleEditor/ai-team/atlas"
        self.assertEqual(set(json.loads((cache / "servant-500100.json").read_text("utf-8"))),
                         {"id", "relateQuestIds"})
        self.enterContext(patch.dict(common_teams._cache, clear=True))
        with patch.object(common_teams, "_request_json", return_value={"data": [], "total": 0}) as get:
            page = common_teams.search_common_teams(q["key"], offset=12, resolved_quest=q)
        args = get.call_args.args[0]
        self.assertIn(("questId", 91500101), args)
        self.assertIn(("phase", 3), args)
        self.assertIn(("offset", 12), args)
        self.assertEqual(page["total"], 0)

    def test_absent_cn_servant_is_distinct_from_public_service_failure(self):
        def missing(*args):
            cause = HTTPError("https://api.atlas.chaldea.center/nice/CN/servant/205600", 404,
                              "Svt not found", {}, None)
            cause.close()
            raise common_teams.CommonTeamsError("common_teams_event_remote", "无法读取", 502) from cause

        # Prime the recorded index. Only the JP-inclusive local servant record is absent in CN.
        self.by_key("interlude:91100101")
        self.remote.side_effect = missing
        self.assertEqual(self.find("小野小町的幕间物语"), [])
        self.remote.side_effect = common_teams.CommonTeamsError("common_teams_event_network", "网络异常", 502)
        with self.assertRaisesRegex(common_teams.CommonTeamsError, "网络异常"):
            self.find("小野小町的幕间物语")

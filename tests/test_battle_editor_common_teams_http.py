"""Common-team browsing keeps the authenticated editor boundary and draft-only import."""
import copy
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from agent.battle_editor.server import create_server
from agent.battle_editor.storage import EditorError


class CommonTeamsHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="common teams 中文 ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        web = self.root / "assets/web/battle-editor"
        web.mkdir(parents=True)
        (web / "index.html").write_text("editor", encoding="utf-8")
        self.server = create_server(self.root, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)

    def close(self):
        self.server.stop()
        self.thread.join(5)
        self.server.server_close()

    def request(self, path, *, token=True, origin=None, project=None, method="GET", body=None, extra_headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Editor-Token"] = self.server.token
        if origin:
            headers["Origin"] = origin
        if project:
            headers["X-Editor-Project"] = project
        headers.update(extra_headers or {})
        conn.request(method, path, None if body is None else json.dumps(body), headers)
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    def test_catalog_is_local_and_search_passes_only_bounded_parameters(self):
        catalog = {"classes": [{"id": "archer", "label": "弓"}], "quests": []}
        page = {"teams": [{"id": 16017}], "offset": 12, "total": 30, "hasMore": True}
        with patch("agent.battle_editor.common_teams.common_team_catalog", return_value=catalog) as local, \
             patch("agent.battle_editor.common_teams.search_common_teams", return_value=page) as search:
            self.assertEqual(self.request("/api/common-teams/catalog"), (200, catalog))
            local.assert_called_once_with()
            search.assert_not_called()
            self.assertEqual(self.request("/api/common-teams?quest=archer-vii&sort=created&offset=12"), (200, page))
            search.assert_called_once_with("archer-vii", sort="created", offset=12)
        self.assertFalse(list(self.server.storage.battle_dir.glob("*.json")))

    def test_auth_origin_and_project_checked_before_upstream(self):
        with patch("agent.battle_editor.common_teams.search_common_teams") as search:
            path = "/api/common-teams?quest=archer-vii"
            for options in ({"token": False}, {"origin": "https://untrusted.invalid"}, {"project": "f" * 64}):
                with self.subTest(options=options):
                    self.assertIn(self.request(path, **options)[0], (403, 409))
            search.assert_not_called()

    def test_activity_routes_require_editor_auth_and_forward_selection(self):
        activity_id = "80627"
        catalog = {"events": [{"id": activity_id, "name": "万圣节活动"}]}
        quests = {"eventId": activity_id, "quests": [{"id": "94161108", "name": "示例 Free 本", "level": "90++"}]}
        page = {"eventId": activity_id, "questId": "94161108", "teams": []}
        catalog_path = "/api/common-teams/events"
        quests_path = f"/api/common-teams/event-quests?eventId={activity_id}"
        teams_path = f"/api/common-teams?eventId={activity_id}&quest=94161108&sort=created&offset=12"
        with patch("agent.battle_editor.common_teams.common_team_event_catalog", return_value=catalog) as fetch_events, \
             patch("agent.battle_editor.common_teams.common_team_event_quests", return_value=quests) as fetch_quests, \
             patch("agent.battle_editor.common_teams.search_common_teams", return_value=page) as fetch_teams:
            for path in (catalog_path, quests_path, teams_path):
                with self.subTest(path=path):
                    self.assertEqual(self.request(path, token=False)[0], 403)
                    self.assertEqual(self.request(path, origin="https://untrusted.invalid")[0], 403)
                    self.assertEqual(self.request(path, project="f" * 64)[0], 409)
                    self.assertEqual(self.request(path, extra_headers={"Host": "untrusted.invalid"})[0], 403)
                    self.assertEqual(self.request(path, extra_headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
                    self.assertEqual(self.request(path, extra_headers={"X-Editor-Token": "é"})[0], 403)
            self.assertEqual(self.request(quests_path + "&eventId=100")[0], 400)
            self.assertEqual(self.request(quests_path + "&url=https://untrusted.invalid")[0], 400)
            fetch_events.assert_not_called()
            fetch_quests.assert_not_called()
            fetch_teams.assert_not_called()
            self.assertEqual(self.request(catalog_path), (200, catalog))
            self.assertEqual(self.request(quests_path), (200, quests))
            self.assertEqual(self.request(teams_path), (200, page))
            # 不带区服的旧页面仍按日服全部活动查询。
            fetch_events.assert_called_once_with("JP", "all")
            fetch_quests.assert_called_once_with(activity_id, "JP")
            fetch_teams.assert_called_once_with("94161108", event_id=activity_id, region="JP", sort="created", offset=12)

    def test_activity_routes_forward_region_and_scope(self):
        with patch("agent.battle_editor.common_teams.common_team_event_catalog", return_value={"events": []}) as fetch_events,              patch("agent.battle_editor.common_teams.common_team_event_quests", return_value={"quests": []}) as fetch_quests,              patch("agent.battle_editor.common_teams.search_common_teams", return_value={"teams": []}) as fetch_teams:
            for path in ("/api/common-teams/events?region=CN&scope=active&url=x",
                         "/api/common-teams/events?region=CN&region=JP",
                         "/api/common-teams/event-quests?region=CN",
                         "/api/common-teams/event-quests?eventId=1&region=CN&scope=all",
                         "/api/common-teams?quest=archer-vii&region=CN"):
                with self.subTest(path=path):
                    self.assertEqual(self.request(path)[0], 400)
            fetch_events.assert_not_called()
            fetch_quests.assert_not_called()
            fetch_teams.assert_not_called()
            self.assertEqual(self.request("/api/common-teams/events?region=CN&scope=active")[0], 200)
            self.assertEqual(self.request("/api/common-teams/event-quests?eventId=80586&region=CN")[0], 200)
            self.assertEqual(self.request("/api/common-teams?eventId=80586&region=CN&quest=94160001")[0], 200)
            fetch_events.assert_called_once_with("CN", "active")
            fetch_quests.assert_called_once_with("80586", "CN")
            fetch_teams.assert_called_once_with("94160001", event_id="80586", region="CN", sort="upvotes", offset=0)

    def test_ambiguous_or_excess_query_rejected_before_upstream(self):
        queries = ("quest=a&quest=b", "quest=a&url=https://untrusted.invalid", "quest=a&offset=-1",
                   "quest=a&offset=1.5", "quest=a&offset=9999999", "quest=a&sort=upvotes&sort=created",
                   "&".join("quest=a" for _ in range(10)))
        with patch("agent.battle_editor.common_teams.search_common_teams") as search:
            for query in queries:
                with self.subTest(query=query):
                    self.assertEqual(self.request("/api/common-teams?" + query)[0], 400)
            search.assert_not_called()

    def test_upstream_error_keeps_message_and_status(self):
        message = "Chaldea 暂时无法连接，无法查询队伍。请检查网络后点击“重试”。"
        with patch("agent.battle_editor.common_teams.search_common_teams", side_effect=EditorError("common_teams_network", message, 502)):
            status, body = self.request("/api/common-teams?quest=archer-vii")
        self.assertEqual(status, 502)
        self.assertEqual(body["error"]["message"], message)
        self.assertFalse(list(self.server.storage.battle_dir.glob("*.json")))

    def test_existing_import_preserves_unknown_fields_validation_and_does_not_save(self):
        data = {"team": {"name": "冠位队伍", "onFieldSvts": [None] * 3, "backupSvts": [None] * 3},
                "actions": [], "future": {"opaque": [None, True, "中文"]}}
        record = {"data": data, "teamId": 16017, "validation": {"valid": False, "issues": []}}
        before = copy.deepcopy(record)
        with patch.object(self.server, "import_source", return_value=record) as importer:
            source = "https://link.chaldea.center/laplace/share?id=16017"
            self.assertEqual(self.request("/api/import", method="POST", body={"source": source}), (200, before))
            importer.assert_called_once_with(source)
        self.assertEqual(record, before)
        self.assertFalse(list(self.server.storage.battle_dir.glob("*.json")))


if __name__ == "__main__":
    unittest.main()

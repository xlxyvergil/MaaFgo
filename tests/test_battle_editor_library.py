"""Library favourites and creation dates live beside, never inside, battle scripts."""
import concurrent.futures
import copy
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agent.battle_editor.server import create_server
from agent.battle_editor.storage import BattleStorage, EditorError, _birth_time, digest


def battle():
    return {"team": {"name": "中文方案", "onFieldSvts": [{"svtId": 100100}], "backupSvts": []},
            "actions": [{"type": "attack", "attacks": []}], "future": [None, {"keep": True}]}


class LibraryStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="library 中文 ")
        self.addCleanup(self.temp.cleanup)
        self.store = BattleStorage(self.temp.name)

    def fixture(self, name="方案.json", *, raw=None):
        path = self.store.battle_dir / name
        path.write_bytes(raw if raw is not None else json.dumps(battle(), ensure_ascii=False).encode("utf-8"))
        return path

    def rows(self, store=None):
        return {row["name"]: row for row in (store or self.store).list_battles()["battles"]}

    def test_extra_turns_are_listed_separately_and_survive_reopening(self):
        data = battle()
        data["actions"][0]["maaExtraTurns"] = [
            {"actions": [{"type": "attack", "attacks": []}]},
            {"actions": [{"type": "skill", "skill": 0, "svt": 0}, {"type": "attack", "attacks": []}]},
        ]
        path = self.fixture(raw=json.dumps(data).encode())
        row = self.rows()[path.name]
        self.assertEqual((row["turnCount"], row["extraTurnCount"]), (1, 2))
        self.assertEqual(self.store.read_battle(path.name)["data"], data)

    def test_favorite_survives_reopening_and_cancels_without_modifying_script(self):
        path = self.fixture()
        original = path.read_bytes(), path.stat().st_mtime_ns
        self.assertEqual(self.store.set_favorite(path.name, True), {"name": path.name, "favorite": True})
        reopened = BattleStorage(self.temp.name)
        self.assertTrue(self.rows(reopened)[path.name]["favorite"])
        self.assertEqual(reopened.set_favorite(path.name, False), {"name": path.name, "favorite": False})
        self.assertFalse(self.rows()[path.name]["favorite"])
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), original)
        metadata = json.loads((self.store.editor_dir / "library.json").read_text(encoding="utf-8"))
        self.assertFalse(metadata["files"][os.path.normcase(path.name)]["favorite"])
        self.assertNotIn("favorite", json.loads(path.read_bytes()))

    def test_damaged_script_can_be_favorited_and_stays_visible_as_damaged(self):
        path = self.fixture("损坏.json", raw=b"not JSON")
        self.store.set_favorite(path.name, True)
        row = self.rows()[path.name]
        self.assertTrue(row["favorite"])
        self.assertIn("error", row)
        self.assertEqual(path.read_bytes(), b"not JSON")

    def test_delete_backs_up_exact_bytes_and_only_forgets_the_selected_file(self):
        path = self.fixture("方案 A.json")
        other = self.fixture("方案 B.json")
        original = path.read_bytes()
        for item in (path, other):
            self.store.set_favorite(item.name, True)
        row = self.rows()[path.name]
        draft = self.store.save_draft("editing", {
            "revision": 0, "data": battle(), "sourceName": path.name, "sourceHash": row["hash"]})
        self.assertEqual(self.store.delete_battle(path.name, row["hash"]), {"name": path.name})
        self.assertFalse(path.exists())
        backup, = self.store.backup_dir.glob("*.json")
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(other.read_bytes(), original)
        self.assertEqual(self.store.read_draft("editing"), draft)
        metadata = json.loads((self.store.editor_dir / "library.json").read_bytes())
        self.assertEqual(set(metadata["files"]), {os.path.normcase(other.name)})
        self.assertTrue(self.rows()[other.name]["favorite"])
        self.fixture(path.name)
        self.assertFalse(self.rows()[path.name]["favorite"])

    def test_damaged_script_can_be_deleted_by_its_listed_hash(self):
        path = self.fixture("损坏.json", raw=b"not JSON")
        row = self.rows()[path.name]
        self.assertIn("error", row)
        self.store.delete_battle(path.name, row["hash"])
        self.assertFalse(path.exists())
        self.assertEqual(next(self.store.backup_dir.glob("*.json")).read_bytes(), b"not JSON")

    def test_delete_rejects_missing_or_stale_hash_and_inexact_names(self):
        path = self.fixture("ABC.json")
        old = self.rows()[path.name]["hash"]
        path.write_bytes(b"changed")
        for name in ("../outside.json", "..\\outside.json", "ABC", "abc.json", ".hidden.json"):
            with self.subTest(name=name), self.assertRaises(EditorError):
                self.store.delete_battle(name, digest(path.read_bytes()))
        for value in (None, 1, "", old):
            with self.subTest(value=value), self.assertRaises(EditorError) as error:
                self.store.delete_battle(path.name, value)
            self.assertEqual(error.exception.code, "file_conflict" if value == old else "hash_required")
        self.assertEqual(path.read_bytes(), b"changed")
        self.assertEqual(list(self.store.backup_dir.iterdir()), [])

    def test_delete_never_resolves_a_link_to_another_battle(self):
        target = self.fixture()
        alias = self.store.battle_dir / "链接.json"
        try:
            alias.symlink_to(target)
        except OSError:
            # Windows accounts without symlink privileges can still create NTFS hard links.
            try:
                alias.hardlink_to(target)
            except OSError:
                self.skipTest("当前环境不支持符号链接或硬链接")
        with self.assertRaises(EditorError) as error:
            self.store.delete_battle(alias.name, digest(target.read_bytes()))
        self.assertEqual(error.exception.code, "unsafe_path")
        self.assertTrue(alias.samefile(target))
        self.assertTrue(target.is_file())

    def test_delete_aborts_on_backup_failure_or_late_file_change(self):
        path = self.fixture()
        self.store.set_favorite(path.name, True)
        before = path.read_bytes()
        with patch.object(self.store, "_atomic", side_effect=PermissionError()), self.assertRaises(EditorError) as error:
            self.store.delete_battle(path.name, digest(before))
        self.assertEqual(error.exception.code, "backup_failed")
        self.assertEqual(path.read_bytes(), before)
        backup = self.store._backup_document

        def edit_during_backup(source, raw):
            backup(source, raw)
            source.write_bytes(b"new version")

        with patch.object(self.store, "_backup_document", side_effect=edit_during_backup), self.assertRaises(EditorError) as error:
            self.store.delete_battle(path.name, digest(before))
        self.assertEqual(error.exception.code, "file_conflict")
        self.assertEqual(path.read_bytes(), b"new version")
        self.assertTrue(self.rows()[path.name]["favorite"])

    def test_delete_warns_without_rewriting_corrupt_metadata(self):
        path = self.fixture()
        meta = self.store.editor_dir / "library.json"
        meta.write_bytes(b"broken")
        result = self.store.delete_battle(path.name, digest(path.read_bytes()))
        self.assertIn("libraryWarning", result)
        self.assertFalse(path.exists())
        self.assertEqual(meta.read_bytes(), b"broken")

    def test_draft_delete_keeps_same_named_battle_and_other_drafts(self):
        path = self.fixture("Draft-ABC.json")
        self.store.set_favorite(path.name, True)
        before = path.read_bytes()
        self.store.save_draft(path.stem, {"data": battle(), "sourceName": path.name, "revision": 0})
        row = self.store.list_drafts()["drafts"][0]
        raw = (self.store.draft_dir / path.name).read_bytes()
        self.assertEqual(row["hash"], digest(raw))
        other = self.store.save_draft("other", {"data": battle(), "sourceName": path.name, "revision": 0})
        self.assertEqual(self.store.delete_draft(path.stem, row["hash"]), {"id": path.stem})
        self.assertEqual(self.store.read_draft("other"), other)
        self.assertEqual([d["id"] for d in self.store.list_drafts()["drafts"]], ["other"])
        backup, = self.store.backup_dir.glob("*.json")
        self.assertEqual(backup.read_bytes(), raw)
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(self.rows()[path.name]["favorite"])

    def test_draft_delete_rejects_aliases_and_protects_autosaves_in_both_orders(self):
        self.store.save_draft("Draft", {"data": battle(), "revision": 0})
        row = self.store.list_drafts()["drafts"][0]
        for draft_id in ("draft", "../Draft", "Draft.json", "", None):
            with self.subTest(draft_id=draft_id), self.assertRaises(EditorError):
                self.store.delete_draft(draft_id, row["hash"])
        current = self.store.save_draft("Draft", {"data": battle(), "revision": 1})
        with self.assertRaises(EditorError) as conflict:
            self.store.delete_draft("Draft", row["hash"])
        self.assertEqual(conflict.exception.code, "file_conflict")
        self.assertEqual(self.store.read_draft("Draft"), current)
        self.assertEqual(list(self.store.backup_dir.iterdir()), [])
        latest = self.store.list_drafts()["drafts"][0]
        self.store.delete_draft("Draft", latest["hash"])
        with self.assertRaises(EditorError) as stale:
            self.store.save_draft("Draft", {"data": battle(), "revision": 2})
        self.assertEqual(stale.exception.code, "draft_conflict")
        self.assertEqual(self.store.list_drafts()["drafts"], [])

    def test_bad_names_missing_files_and_non_boolean_updates_do_not_write_metadata(self):
        self.fixture()
        for name in ("../outside.json", "..\\outside.json", "/outside.json", "a/b.json", "CON.json", ".private.json"):
            with self.subTest(name=name), self.assertRaises(EditorError):
                self.store.set_favorite(name, True)
        for value in (None, 1, 0, "true", [], {}):
            with self.subTest(value=value), self.assertRaises(EditorError):
                self.store.set_favorite("方案.json", value)
        with self.assertRaises(EditorError) as missing:
            self.store.set_favorite("不存在.json", True)
        self.assertEqual(missing.exception.status, 404)
        self.assertFalse((self.store.editor_dir / "library.json").exists())

    def test_parallel_updates_from_two_storage_objects_preserve_every_favorite(self):
        files = [self.fixture(f"方案{index}.json") for index in range(18)]
        stores = (self.store, BattleStorage(self.temp.name))
        original = {file.name: digest(file.read_bytes()) for file in files}
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda index: stores[index % 2].set_favorite(files[index].name, True), range(len(files))))
        self.assertEqual({row["name"] for row in self.rows().values() if row["favorite"]}, set(original))
        self.assertEqual({file.name: digest(file.read_bytes()) for file in files}, original)
        self.assertEqual(list(self.store.editor_dir.glob(".editor-*")), [])

    def test_creation_uses_birthtime_and_never_posix_change_time(self):
        expected = datetime.fromtimestamp(1_000_000_000, timezone.utc).isoformat()
        self.assertEqual(_birth_time(SimpleNamespace(st_birthtime=1_000_000_000, st_ctime=2_000_000_000)), expected)
        self.assertIsNone(_birth_time(SimpleNamespace(st_ctime=2_000_000_000)))
        for value in (True, "1000000000", float("nan"), float("inf"), -1, 0):
            with self.subTest(value=value):
                self.assertIsNone(_birth_time(SimpleNamespace(st_birthtime=value)))

    def test_first_seen_fallback_is_persisted_and_stable_after_metadata_changes(self):
        path = self.fixture()
        first = "2020-01-02T03:04:05.000+00:00"
        with patch("agent.battle_editor.storage._birth_time", return_value=None), \
             patch("agent.battle_editor.storage.utc_now", return_value=first):
            row = self.rows()[path.name]
        self.assertEqual((row["createdAt"], row["createdAtSource"]), (first, "firstSeen"))
        os.utime(path, (1_500_000_000, 1_500_000_000))
        with patch("agent.battle_editor.storage._birth_time", return_value=None), \
             patch("agent.battle_editor.storage.utc_now", return_value="2030-01-01T00:00:00+00:00"):
            next_row = self.rows(BattleStorage(self.temp.name))[path.name]
        self.assertEqual(next_row["createdAt"], first)
        self.assertEqual(next_row["modifiedAt"], datetime.fromtimestamp(1_500_000_000, timezone.utc).isoformat())

    def test_overwrite_keeps_original_creation_time_even_when_filesystem_birth_changes(self):
        path = self.fixture()
        first = "2001-09-09T01:46:40+00:00"
        with patch("agent.battle_editor.storage._birth_time", return_value=first):
            self.assertEqual(self.rows()[path.name]["createdAt"], first)
        original = self.store.read_battle(path.name)
        edited = copy.deepcopy(original["data"])
        edited["team"]["name"] = "修改后"
        with patch("agent.battle_editor.storage._birth_time", return_value="2030-01-01T00:00:00+00:00"):
            self.store.save_battle(path.name, edited, original["hash"])
            row = self.rows()[path.name]
        self.assertEqual((row["createdAt"], row["createdAtSource"]), (first, "birthtime"))
        self.assertEqual(json.loads(path.read_bytes()), edited)

    def test_direct_overwrite_records_creation_before_first_library_listing(self):
        path = self.fixture()
        original = self.store.read_battle(path.name)
        first = "2001-09-09T01:46:40+00:00"
        with patch("agent.battle_editor.storage._birth_time", return_value=first):
            self.store.save_battle(path.name, battle(), original["hash"])
        with patch("agent.battle_editor.storage._birth_time", return_value="2030-01-01T00:00:00+00:00"):
            self.assertEqual(self.rows()[path.name]["createdAt"], first)

    def test_corrupt_metadata_does_not_break_listing_or_get_silently_replaced(self):
        path = self.fixture()
        meta = self.store.editor_dir / "library.json"
        for raw in (b"broken", b'{"version": true, "files": {}}', b'{"version": 1, "files": {"../x.json": {}}}'):
            with self.subTest(raw=raw):
                meta.write_bytes(raw)
                result = self.store.list_battles()
                self.assertEqual(result["battles"][0]["name"], path.name)
                self.assertIn("libraryWarning", result)
                self.assertNotIn("error", result["battles"][0])
                with self.assertRaises(EditorError):
                    self.store.set_favorite(path.name, True)
                self.assertEqual(meta.read_bytes(), raw)

    def test_unwritable_metadata_preserves_read_only_browsing_and_unknown_birth_dates(self):
        path = self.fixture()
        original = path.read_bytes(), path.stat().st_mtime_ns
        with patch("agent.battle_editor.storage._birth_time", return_value=None), \
             patch.object(self.store, "_atomic", side_effect=PermissionError("read only")):
            result = self.store.list_battles()
            self.assertIn("libraryWarning", result)
            row = result["battles"][0]
            self.assertIsNone(row["createdAt"])
            self.assertEqual(row["createdAtSource"], "unknown")
            with self.assertRaises(EditorError) as error:
                self.store.set_favorite(path.name, True)
            self.assertEqual(error.exception.code, "library_metadata_write")
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), original)

    def test_unreadable_existing_metadata_is_not_mistaken_for_an_empty_library(self):
        path = self.fixture()
        self.store.set_favorite(path.name, True)
        meta = self.store.editor_dir / "library.json"
        original = meta.read_bytes()
        read = self.store._read
        def denied(target):
            if target == meta:
                raise PermissionError("metadata is unreadable")
            return read(target)
        with patch.object(self.store, "_read", side_effect=denied):
            result = self.store.list_battles()
            self.assertIn("libraryWarning", result)
            self.assertNotIn("error", result["battles"][0])
            with self.assertRaises(EditorError) as error:
                self.store.set_favorite(path.name, False)
            self.assertEqual(error.exception.code, "library_metadata_read")
        self.assertEqual(meta.read_bytes(), original)
        self.assertTrue(self.rows()[path.name]["favorite"])


class LibraryHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="library HTTP 中文 ")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        static = root / "assets/web/battle-editor"
        static.mkdir(parents=True)
        (static / "index.html").write_text("editor", encoding="utf-8")
        self.server = create_server(root, 0)
        self.name = "方案 测试.json"
        self.path = self.server.storage.battle_dir / self.name
        self.path.write_text(json.dumps(battle(), ensure_ascii=False), encoding="utf-8")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)

    def close(self):
        self.server.stop()
        self.thread.join(5)
        self.server.server_close()

    def request(self, path="/api/library/favorite", *, method="PUT", data=None, token=True, origin=None, project=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Editor-Token"] = self.server.token
        if origin:
            headers["Origin"] = origin
        if project:
            headers["X-Editor-Project"] = project
        connection.request(method, path, None if data is None else json.dumps(data), headers)
        response = connection.getresponse()
        result = response.status, json.loads(response.read())
        connection.close()
        return result

    def test_favorite_route_and_listing_keep_existing_script_and_hash(self):
        before = self.path.read_bytes(), self.path.stat().st_mtime_ns
        self.assertEqual(self.request(data={"name": self.name, "favorite": True}),
                         (200, {"name": self.name, "favorite": True}))
        status, result = self.request("/api/battles", method="GET")
        self.assertEqual(status, 200)
        row = result["battles"][0]
        self.assertTrue(row["favorite"])
        self.assertIsInstance(row["createdAt"], str)
        self.assertEqual(row["hash"], digest(before[0]))
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), before)

    def test_security_is_checked_before_changing_favorites(self):
        for options in ({"token": False}, {"origin": "https://untrusted.invalid"}, {"project": "f" * 64}):
            with self.subTest(options=options):
                status, _ = self.request(data={"name": self.name, "favorite": True}, **options)
                self.assertIn(status, (403, 409))
        self.assertFalse((self.server.storage.editor_dir / "library.json").exists())

    def test_delete_requires_trusted_session_and_matching_listed_hash(self):
        route = "/api/library/delete"
        row = self.request("/api/battles", method="GET")[1]["battles"][0]
        data = {"name": row["name"], "expectedHash": row["hash"]}
        for options in ({"token": False}, {"origin": "https://untrusted.invalid"}, {"project": "f" * 64}):
            with self.subTest(options=options):
                status, _ = self.request(route, method="POST", data=data, **options)
                self.assertIn(status, (403, 409))
        self.assertEqual(self.request(route, method="POST", data={"name": self.name})[0], 400)
        self.assertEqual(self.request(route, method="POST", data=data | {"expectedHash": "0" * 64})[0], 409)
        self.assertTrue(self.path.is_file())
        self.assertEqual(self.request(route, method="POST", data=data), (200, {"name": self.name}))
        self.assertFalse(self.path.exists())
        self.assertEqual(self.request("/api/battles", method="GET")[1]["battles"], [])
        status, result = self.request(route, method="POST", data=data)
        self.assertEqual((status, result["error"]["code"]), (404, "delete_not_found"))
        self.assertEqual(len(list(self.server.storage.backup_dir.glob("*.json"))), 1)

    def test_damaged_draft_delete_requires_session_and_listed_hash(self):
        route = "/api/library/delete-draft"
        path = self.server.storage.draft_dir / "damaged.json"
        path.write_bytes(b"broken")
        row = self.request("/api/drafts", method="GET")[1]["drafts"][0]
        self.assertIn("error", row)
        data = {"id": row["id"], "expectedHash": row["hash"]}
        for options in ({"token": False}, {"origin": "https://untrusted.invalid"}, {"project": "f" * 64}):
            with self.subTest(options=options):
                self.assertIn(self.request(route, method="POST", data=data, **options)[0], (403, 409))
        self.assertEqual(self.request(route, method="POST", data={"id": row["id"]})[0], 400)
        self.assertTrue(path.exists())
        self.assertEqual(self.request(route, method="POST", data=data), (200, {"id": "damaged"}))
        self.assertFalse(path.exists())
        self.assertEqual(next(self.server.storage.backup_dir.glob("*.json")).read_bytes(), b"broken")
        status, result = self.request(route, method="POST", data=data)
        self.assertEqual((status, result["error"]["code"]), (404, "delete_not_found"))

    def test_bad_favorite_and_paths_are_rejected_without_rewriting_the_battle(self):
        before = self.path.read_bytes()
        for payload in ({"name": "../outside.json", "favorite": True}, {"name": self.name, "favorite": 1}, {"name": self.name}):
            with self.subTest(payload=payload):
                self.assertEqual(self.request(data=payload)[0], 400)
        self.assertEqual(self.path.read_bytes(), before)

    def test_corrupt_sidecar_is_a_listing_warning_and_a_precise_write_failure(self):
        meta = self.server.storage.editor_dir / "library.json"
        meta.write_bytes(b"broken")
        status, listing = self.request("/api/battles", method="GET")
        self.assertEqual(status, 200)
        self.assertIn("libraryWarning", listing)
        status, result = self.request(data={"name": self.name, "favorite": True})
        self.assertEqual((status, result["error"]["code"]), (500, "library_metadata_invalid"))
        self.assertEqual(meta.read_bytes(), b"broken")


if __name__ == "__main__":
    unittest.main()

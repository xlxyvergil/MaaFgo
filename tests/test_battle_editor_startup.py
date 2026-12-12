"""Staged catalog HTTP contract, invalidation and foreground access during indexing."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from agent.battle_editor import catalog
from agent.battle_editor.server import create_server


class EditorStartupTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        web = self.root / "assets/web/battle-editor"
        web.mkdir(parents=True)
        (web / "index.html").write_text("<title>test</title>", encoding="utf-8")
        self.server = create_server(self.root, 0)
        thread = Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.stop)
        self.first = {"servants": [{"id": 1, "name": "A"}], "equips": [{"id": 2, "name": "B"}]}
        self.full = {"servants": [{"id": 1, "name": "A", "statusImage": "image"}],
                     "equips": [{"id": 2, "name": "B", "recognizable": True}]}

    def get(self, path, token=True):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request("GET", path, headers={"X-Editor-Token": self.server.token} if token else {})
            response = connection.getresponse()
            raw = response.read()
            self.assertEqual(response.status, 200 if token else 403)
            return raw if path == "/" else json.loads(raw)
        finally:
            connection.close()

    def test_auth_first_paint_supplement_and_repeat_open(self):
        with patch.object(catalog, "build_initial_catalog", return_value=self.first) as first, \
                patch.object(catalog, "build_catalog", return_value=self.full) as full:
            for path in ("/api/catalog/initial", "/api/catalog/update"):
                self.get(path, token=False)
            first.assert_not_called()
            full.assert_not_called()
            self.get("/")
            capabilities = self.get("/api/capabilities")
            self.assertTrue(capabilities["stagedCatalog"])
            self.assertEqual(capabilities["libraryCounts"], {"battles": 0, "drafts": 0})
            initial = self.get("/api/catalog/initial")
            self.assertTrue(initial["partial"])
            self.assertEqual(initial["catalog"], self.first)
            first.assert_called_once()
            full.assert_not_called()
            update = self.get("/api/catalog/update?revision=" + initial["revision"])
            self.assertNotIn("catalog", update)
            for key, changes in update["changes"].items():
                self.assertNotIn("name", changes[0])
                self.assertEqual([a | b for a, b in zip(self.first[key], changes)], self.full[key])
            self.assertEqual(self.get("/api/catalog/update?revision=" + update["revision"]),
                             {"revision": update["revision"]})
            self.assertEqual(self.get("/api/catalog/initial")["catalog"], self.full)
            self.assertEqual(self.get("/api/catalog"), self.full)
            full.assert_called_once()

    def test_changed_inventory_or_different_ids_never_patch_a_stale_snapshot(self):
        with patch.object(catalog, "build_initial_catalog", return_value=self.first), \
                patch.object(catalog, "build_catalog", return_value=self.full):
            initial = self.server.initial_catalog()
            self.full["equips"][0]["id"] = 3
            update = self.server.catalog_update(initial["revision"])
            self.assertEqual(update["catalog"], self.full)
            inventory = self.root / "config/Inventory/player_servants.json"
            inventory.parent.mkdir()
            inventory.write_text("{}", encoding="utf-8")
            self.full["equips"][0]["id"] = 2
            self.assertTrue(self.server.initial_catalog()["partial"])
            refreshed = self.server.catalog_update(initial["revision"])
            self.assertNotEqual(update["revision"], refreshed["revision"])
            self.assertEqual(refreshed["catalog"], self.full)

    def test_validation_and_first_paint_do_not_wait_for_background_scan(self):
        started, release = Event(), Event()

        def slow(_root):
            started.set()
            self.assertTrue(release.wait(8))
            return self.full

        with patch.object(catalog, "build_initial_catalog", return_value=self.first), \
                patch.object(catalog, "build_catalog", side_effect=slow) as build, \
                ThreadPoolExecutor(max_workers=3) as pool:
            first = self.server.initial_catalog()
            background = pool.submit(self.server.catalog_update, first["revision"])
            try:
                self.assertTrue(started.wait(2))
                second = pool.submit(self.server.catalog_update, first["revision"])
                self.assertEqual(pool.submit(self.server.initial_catalog).result(2), first)
                report = pool.submit(self.server.validate, {"team": {}, "actions": []}).result(2)
                self.assertIn("valid", report)
            finally:
                release.set()
            self.assertEqual(background.result(2), second.result(2))
            build.assert_called_once()

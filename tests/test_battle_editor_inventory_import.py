import base64
import gzip
import http.client
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from urllib.parse import quote_from_bytes

from agent.battle_editor.inventory_storage import save_capture_inventory
from agent.battle_editor.server import create_server
from agent.battle_editor.storage import EditorError


SERVANTS = 'player_servants.json'
EQUIPS = 'player_equips.json'


class CaptureInventoryStorageTests(unittest.TestCase):
    def test_second_replace_failure_rolls_back_first_file(self):
        capture = {'servants': [{'id': 100100, 'bond_level': 4, 'bond_limit': 10}], 'equips': [{'id': 9400010}]}
        for first_exists in (True, False):
            with self.subTest(first_exists=first_exists), TemporaryDirectory() as temp:
                root = Path(temp)
                inventory = root / 'config/Inventory'
                inventory.mkdir(parents=True)
                if first_exists:
                    (inventory / SERVANTS).write_bytes(b'old servants\n')
                (inventory / EQUIPS).write_bytes(b'old equips\n')
                real_replace = os.replace

                def fail_equip(source, destination):
                    if destination.name == EQUIPS:
                        raise PermissionError('fixture: equip file is in use')
                    real_replace(source, destination)

                with patch('agent.battle_editor.inventory_storage.os.replace', side_effect=fail_equip):
                    with self.assertRaisesRegex(EditorError, '原库存已保留'):
                        save_capture_inventory(root, capture)
                self.assertEqual((inventory / EQUIPS).read_bytes(), b'old equips\n')
                if first_exists:
                    self.assertEqual((inventory / SERVANTS).read_bytes(), b'old servants\n')
                else:
                    self.assertFalse((inventory / SERVANTS).exists())


class CaptureInventoryHTTPTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        web = self.root / 'assets/web/battle-editor'
        web.mkdir(parents=True)
        (web / 'index.html').write_text('<title>Editor</title>', encoding='utf-8')
        self.server = create_server(self.root, 0)
        self.server._catalog = self.catalog()
        worker = threading.Thread(target=self.server.serve_forever)
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join, 5)
        self.addCleanup(self.server.stop)

    @staticmethod
    def catalog():
        return {'servants': [{'id': 100100, 'name': '测试从者'}], 'equips': [{'id': 9400010, 'name': '测试礼装'}]}

    @staticmethod
    def capture(rank=10, padding=0):
        return json.dumps({
            'response': [{'nid': 'login', 'resCode': 0, 'usk': 'private-session-fixture'}],
            'cache': {'serverTime': 1786100000, 'replaced': {
                'userGame': [{'friendCode': '123456789', 'private': 'private-account-fixture'}],
                'userSvt': [{'id': 11, 'svtId': 100100}, {'id': 12, 'svtId': 9400010, 'limitCount': 0}],
                'userSvtStorage': [{'id': 13, 'svtId': 9400010, 'limitCount': 4}],
                'userSvtCollection': [{'svtId': 100100, 'friendshipRank': rank, 'friendshipExceedCount': 0}],
            }},
            'irrelevant': 'x' * padding,
        }).encode('utf-8')

    def post(self, data, *, token=True, **headers):
        port = self.server.server_address[1]
        request_headers = {'Content-Type': 'application/json'}
        if token:
            request_headers['X-Editor-Token'] = self.server.token
        with patch('agent.battle_editor.catalog.build_catalog', return_value=self.catalog()):
            connection = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
            try:
                connection.request('POST', '/api/bond/import-inventory', data, request_headers | headers)
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

    def test_import_accepts_capture_over_standard_json_limit_and_backs_up_previous_inventory(self):
        status, first = self.post(self.capture(padding=4 * 1024 * 1024))
        self.assertEqual(status, 200, first)
        self.assertEqual(first['imported']['bondKnown'], 1)
        self.assertEqual(first['inventory']['servants']['source'], 'capture')
        self.assertEqual(first['inventory']['equips']['region'], 'JP')
        self.assertFalse(first['imported']['backupCreated'])
        inventory = self.root / 'config/Inventory'
        original = {name: (inventory / name).read_bytes() for name in (SERVANTS, EQUIPS)}
        for raw in original.values():
            self.assertNotIn(b'private-', raw)
            self.assertNotIn(b'friendCode', raw)
        self.assertFalse(json.loads(original[EQUIPS])['equips'][0]['limit_break'])

        status, second = self.post(self.capture(rank=9))
        self.assertEqual(status, 200, second)
        self.assertTrue(second['imported']['backupCreated'])
        backup, = (inventory / 'capture_backups').iterdir()
        self.assertEqual({name: (backup / name).read_bytes() for name in original}, original)
        servants = json.loads((inventory / SERVANTS).read_bytes())['servants']
        self.assertEqual((servants[0]['bond_level'], servants[0]['bond_limit']), (9, 10))

    def test_catalog_refresh_replaces_bond_levels_after_capture_and_scan(self):
        custom = self.root / 'agent/custom'
        custom.mkdir(parents=True)
        (custom / 'servant_list.json').write_text(json.dumps(self.catalog()), encoding='utf-8')
        self.assertEqual(self.post(self.capture(rank=0))[0], 200)
        initial = self.server.initial_catalog()
        self.assertEqual(initial['catalog']['inventory']['servantBondLevels'], {'100100': 0})
        full = self.server.catalog_update(initial['revision'])
        self.assertEqual(full['changes']['inventory']['servantBondLevels'], {'100100': 0})

        self.assertEqual(self.post(self.capture(rank=9))[0], 200)
        refreshed = self.server.catalog_update(full['revision'])
        self.assertEqual(refreshed['catalog']['inventory']['servantBondLevels'], {'100100': 9})

        # An external scan replaces the file without notifying the editor.
        inventory = self.root / 'config/Inventory' / SERVANTS
        inventory.write_text(json.dumps({
            'schema_version': 1, 'kind': 'servants', 'scan_complete': True, 'source': 'scan',
            'count': 1, 'servants': [{'id': '100100', 'bond_level': 0, 'bond_limit': None}],
        }), encoding='utf-8')
        self.assertEqual(self.server.initial_catalog()['catalog']['inventory']['servantBondLevels'], {})
        self.assertEqual(self.server.catalog_update(refreshed['revision'])['catalog']['inventory']['servantBondLevels'], {})

    def test_import_accepts_percent_encoded_base64_capture(self):
        # The final whitespace is part of the JSON and ensures Base64 padding.
        capture = self.capture(rank=8)
        capture += b' ' * ((1 - len(capture)) % 3)
        encoded = quote_from_bytes(base64.b64encode(capture), safe='').encode('ascii')
        self.assertIn(b'%3D', encoded)

        for body in (encoded, gzip.compress(encoded)):
            with self.subTest(gzip=body != encoded):
                status, result = self.post(body)
                self.assertEqual(status, 200, result)
                self.assertEqual(result['imported']['servants'], 1)
                self.assertEqual(result['imported']['equips'], 1)
                inventory = self.root / 'config/Inventory'
                servant, = json.loads((inventory / SERVANTS).read_bytes())['servants']
                self.assertEqual((servant['bond_level'], servant['bond_limit']), (8, 10))

    def test_invalid_unauthorized_and_busy_imports_leave_existing_inventory_untouched(self):
        self.assertEqual(self.post(self.capture())[0], 200)
        inventory = self.root / 'config/Inventory'
        paths = [inventory / name for name in (SERVANTS, EQUIPS)]
        original = [path.read_bytes() for path in paths]
        status, response = self.post(gzip.compress(self.capture())[:-1])
        self.assertEqual(status, 400)
        self.assertEqual(response['error']['code'], 'capture_inventory_invalid_gzip')
        self.assertEqual(self.post(b'{')[0], 400)
        status, response = self.post(b'eyJ9%3D%ZZ')
        self.assertEqual(status, 400)
        self.assertEqual(response['error']['code'], 'capture_inventory_not_json')
        self.assertEqual(self.post(self.capture(), token=False)[0], 403)
        self.assertEqual(self.post(self.capture(), Origin='https://outside.example')[0], 403)
        self.assertEqual(self.post(self.capture(), **{'Content-Type': 'text/plain'})[0], 415)
        with patch('agent.battle_editor.server.MAX_CAPTURE_BYTES', 4):
            self.assertEqual(self.post(self.capture())[0], 413)
        with self.server._bond_planning:
            status, response = self.post(self.capture())
        self.assertEqual(status, 409)
        self.assertEqual(response['error']['code'], 'bond_busy')
        self.assertEqual([path.read_bytes() for path in paths], original)
        self.assertFalse((inventory / 'capture_backups').exists())

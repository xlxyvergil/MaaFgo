import gzip
import json
import unittest
from unittest.mock import patch

from agent.battle_editor.capture_inventory import parse_capture_inventory
from agent.battle_editor.storage import EditorError


class CaptureInventoryTests(unittest.TestCase):
    catalog = {
        'servants': [
            {'id': 100100, 'name': '剑阶', 'classKey': 'saber', 'aliases': [100101], 'collectionNo': 2, 'rarity': 5},
            {'id': 200100, 'name': '弓阶', 'classKey': 'archer', 'rarity': 4},
            {'id': 800100, 'name': '玛修', 'classKey': 'shielder', 'rarity': 4},
        ],
        'equips': [
            {'id': 9300010, 'name': '礼装甲', 'rarity': 5},
            {'id': 9300020, 'name': '礼装乙', 'rarity': 4},
            {'id': 9300030, 'name': '礼装丙', 'rarity': 3},
        ],
    }

    @staticmethod
    def response(*, string_numbers=False):
        def card(instance, identity, status=0, upgrades=0):
            return {'id': instance, 'svtId': identity, 'status': status, 'limitCount': upgrades, 'userId': 'fixture-user-identifier'}

        def bond(identity, level, unlocks):
            return {'svtId': identity, 'friendshipRank': level, 'friendshipExceedCount': unlocks}

        result = {
            'response': [{'nid': 'login', 'resCode': '00', 'usk': 'fixture-session-key'}],
            'sign': 'fixture-signature',
            'cache': {
                'serverTime': 1786100000,
                'replaced': {
                    'userGame': [{'friendCode': '123456789012' if string_numbers else '123456789', 'name': 'fixture-account-name'}],
                    'userSvt': [card(1, 100101), card(2, 100101, -111), card(3, 800100), card(4, 9300010),
                                card(5, 9300010, upgrades=4), card(6, 9300020), card(7, 9770400)],
                    'userSvtStorage': [card(8, 200100), card(9, 9300030, upgrades=4), card(10, 9300020, upgrades=4)],
                    'userSvtCollection': [bond(100101, 10, 0), bond(200100, 10, 3), bond(800100, 13, 9)],
                },
            },
        }
        if string_numbers:
            def stringify(value):
                if isinstance(value, dict):
                    return {key: stringify(item) for key, item in value.items()}
                if isinstance(value, list):
                    return [stringify(item) for item in value]
                return str(value) if type(value) is int else value
            return stringify(result)
        return result

    def parse(self, data):
        return parse_capture_inventory(json.dumps(data).encode('utf-8'), self.catalog)

    def test_gzip_json_respects_decompressed_size_limit(self):
        data = self.response(string_numbers=True)
        raw = json.dumps(data).encode()
        expected = self.parse(data)
        with patch('agent.battle_editor.capture_inventory.MAX_CAPTURE_BYTES', len(raw)):
            self.assertEqual(parse_capture_inventory(gzip.compress(raw), self.catalog), expected)
            with self.assertRaisesRegex(EditorError, '解压后超过') as error:
                parse_capture_inventory(gzip.compress(raw + b' '), self.catalog)
            self.assertEqual(error.exception.status, 413)

    def test_corrupt_gzip_does_not_expose_capture_or_accept_partial_json(self):
        compressed = gzip.compress(json.dumps(self.response()).encode())
        for raw in (compressed[:-1], compressed[:-8] + bytes(8), compressed[:10] + b'\xff'):
            with self.subTest(size=len(raw)), self.assertRaises(EditorError) as error:
                parse_capture_inventory(raw, self.catalog)
            self.assertEqual(error.exception.code, 'capture_inventory_invalid_gzip')
            self.assertNotIn('fixture-session-key', str(error.exception))

    def test_cn_and_jp_full_inventory_uses_held_copies_and_projects_only_safe_fields(self):
        for string_numbers in (False, True):
            with self.subTest(string_numbers=string_numbers):
                parsed = self.parse(self.response(string_numbers=string_numbers))
                self.assertEqual(parsed['region'], 'CN' if string_numbers else 'JP')
                self.assertEqual(parsed['captured_at'], '2026-08-07T10:53:20+00:00')
                self.assertEqual(parsed['unmatched_card_count'], 1)
                self.assertFalse(parsed['catalog_complete'])
                self.assertEqual([(s['id'], s['copies'], s['bond_level'], s['bond_limit']) for s in parsed['servants']],
                                 [(100100, 2, 10, 10), (800100, 1, 13, 14)])
                self.assertEqual([(e['id'], e['copies'], e['limit_break'], e['limit_break_known']) for e in parsed['equips']],
                                 [(9300010, 2, True, True), (9300020, 1, False, True)])
                output = json.dumps(parsed)
                for private in ('fixture-user-identifier', 'fixture-session-key', 'fixture-signature',
                                'fixture-account-name', '123456789'):
                    self.assertNotIn(private, output)

    def test_storage_only_and_withdrawn_servants_are_excluded_even_when_listed_in_collection(self):
        data = self.response()
        snapshot = data['cache']['replaced']
        snapshot['userSvt'].append({'id': 11, 'svtId': 200100, 'status': 6})
        snapshot['userSvtCollection'] = [{'svtId': 100100, 'friendshipRank': 4, 'friendshipExceedCount': 0}]
        parsed = self.parse(data)
        self.assertEqual([(s['id'], s['bond_level'], s['bond_limit']) for s in parsed['servants']],
                         [(100100, 4, 10), (800100, 0, None)])

    def test_unknown_bond_and_limit_break_are_not_invented(self):
        data = self.response()
        snapshot = data['cache']['replaced']
        snapshot['userSvtCollection'][0]['friendshipExceedCount'] = True
        snapshot['userSvtCollection'][-1]['friendshipRank'] = 15  # Beyond the recorded limit of 14.
        snapshot['userSvt'][-2]['limitCount'] = -1
        parsed = self.parse(data)
        self.assertEqual([(s['bond_level'], s['bond_limit']) for s in parsed['servants']], [(10, None), (15, None)])
        self.assertIsNone(parsed['equips'][1]['limit_break'])
        self.assertFalse(parsed['equips'][1]['limit_break_known'])

    def test_complete_replacement_overrides_deltas_and_unmatched_hand_fails(self):
        data = self.response()
        cache = data['cache']
        cache['updated'] = {'userSvt': [{'id': 4, 'svtId': 9300030, 'limitCount': 4}],
                            'userSvtCollection': [{'svtId': 100101, 'friendshipRank': 2}]}
        cache['deleted'] = {'userSvt': [{'id': 1}]}
        snapshot = cache['replaced']
        unknown = snapshot['userSvt'].pop()
        parsed = self.parse(data)
        self.assertTrue(parsed['catalog_complete'])
        self.assertEqual(parsed['servants'][0]['bond_level'], 10)
        self.assertEqual(parsed['servants'][0]['copies'], 2)
        self.assertEqual([row['id'] for row in parsed['equips']], [9300010, 9300020])
        snapshot['userSvt'] = [unknown]
        with self.assertRaisesRegex(EditorError, '均无法与当前图鉴匹配'):
            self.parse(data)

    def test_partial_unsuccessful_or_inconsistent_capture_does_not_produce_inventory(self):
        data = self.response()
        snapshot = data['cache']['replaced']
        with self.assertRaisesRegex(EditorError, '成功登录'):
            self.parse({**data, 'response': [{'nid': 'login', 'resCode': '03'}]})
        with self.assertRaisesRegex(EditorError, '缺少完整'):
            self.parse({**data, 'cache': {'updated': snapshot}})
        snapshot['userSvt'].append(snapshot['userSvt'][0])
        with self.assertRaisesRegex(EditorError, '记录不完整或重复'):
            self.parse(data)
        snapshot['userSvt'].pop()
        snapshot['userSvt'][0]['svtId'] = True
        with self.assertRaisesRegex(EditorError, '手持卡片缺少编号'):
            self.parse(data)

    def test_bad_or_oversized_json_does_not_include_uploaded_content_in_error(self):
        with self.assertRaisesRegex(EditorError, '无法读取抓包 JSON') as error:
            parse_capture_inventory(b'{"token":"fixture-session-key"', self.catalog)
        self.assertNotIn('fixture-session-key', str(error.exception))
        with patch('agent.battle_editor.capture_inventory.MAX_CAPTURE_BYTES', 1):
            with self.assertRaisesRegex(EditorError, '超过 64 MiB') as error:
                parse_capture_inventory(b'{}', self.catalog)
        self.assertEqual(error.exception.status, 413)


if __name__ == '__main__':
    unittest.main()

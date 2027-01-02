"""The offline editor adapter must keep combat data and locked formation intact."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agent.battle_editor.bond_optimizer import BondPlanner
from agent.battle_editor.storage import EditorError


class BondEditorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.servants = [{'id':str(i),'name':f'从者{i}','class':class_key,'rarity':star,
                          'images':[f'f_{i}.png'],'bond':{'tags':tags}}
                         for i,class_key,star,tags in [(100,'saber',5,['female']),(200,'saber',5,['male']),
                             (300,'archer',4,['female']),(400,'lancer',0,['male']),(500,'caster',5,['female'])]]
        self.equips = [
            {'id':'10','name':'全体','images':['f_10.png'],'bond':{'bonus_type':'percent','bonus':10,'target':'all',
              'atlas_effects':[{'strength_status':1,'percent_bonus':2},{'strength_status':99,'percent_bonus':10}]}},
            {'id':'20','name':'女性','images':['f_20.png'],'bond':{'bonus_type':'percent','bonus':20,'target':'female',
              'atlas_effects':[{'strength_status':1,'percent_bonus':4},{'strength_status':99,'percent_bonus':20}]}},
            {'id':'30','name':'固定','images':['f_30.png'],'bond':{'bonus_type':'flat_per_servant','bonus':50,'target':'all'}},
            {'id':'40','name':'活动','images':['f_40.png'],'bond':{'bonus_type':'percent','bonus':100,'target':'all','event_id':1}},
            {'id':'50','name':'战斗礼装','images':['f_50.png'],'bond':{'bonus_type':'none','bonus':0}},
        ]
        self.write('agent/custom/servant_list.json', {'servants':self.servants})
        self.write('agent/custom/equip_list.json', {'equips':self.equips})
        self.write('agent/custom/bond_completion_costs.json', {'servants':{'100':16,'200':16,'300':12,'400':0,'500':16},
                                                              'equips':{'10':12,'20':12,'30':5,'40':0,'50':12,'99':9}})
        for row in self.servants:
            self.png('servant_face/' + row['images'][0])
        for row in self.equips:
            self.png('EquipFaces/list/' + row['images'][0])
            self.png('EquipFaces/team/' + row['images'][0])
        for kind,rows in [('servants',self.servants),('equips',self.equips)]:
            self.write(f'config/Inventory/player_{kind}.json', {'schema_version':1,'kind':kind,'scan_complete':True,
                       'catalog_complete':True,'count':len(rows),'generated_at':'2026-10-24T00:00:00+08:00',
                       kind:[{'id':x['id'],'limit_break_known':x['id']=='10','limit_break':x['id']=='10'} for x in rows]})
        self.catalog = {'servants':[{'id':int(x['id']),'name':x['name'],'classKey':x['class'],
                                     'aliases':[101] if x['id']=='100' else []} for x in self.servants],
                        'equips':[{'id':int(x['id']),'name':x['name']} for x in self.equips]}

    def write(self, relative, value):
        path = self.root / relative
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(value),'utf-8')

    def png(self, relative):
        path = self.root / 'assets/resource/base/image' / relative
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(b'template present')

    def planner(self): return BondPlanner(self.root,self.catalog)
    def data(self):
        return {'team':{'name':'测试','onFieldSvts':[{'svtId':100,'future':{'keep':[1,None]},'skillIds':[11,12,13],
                 'equip1':{'id':50,'futureCe':{'keep':True}}},None,None], 'backupSvts':[None,None,None],
                 'mysticCode':{'mysticCodeId':210,'level':10},'unknownTeam':{'keep':1}},
                'actions':[{'type':'future-action','unknown':{'a':[1,None]}},{'type':'skill','svt':0,'skill':0}],
                'unknownRoot':{'text':'保留'}}

    @staticmethod
    def members(data): return data['team']['onFieldSvts'] + data['team']['backupSvts']

    def test_fillers_do_not_require_max_skills(self):
        data = self.data()
        data['team']['onFieldSvts'][0]['skillLvs'] = [6, 9, 10]
        before = copy.deepcopy(data)
        members = self.members(self.planner().optimize(data, {})['data'])
        self.assertEqual(data, before)
        self.assertEqual(members[0]['skillLvs'], [6, 9, 10])
        fillers = [member for member in members[1:] if member]
        self.assertEqual(len(fillers), 4)
        from agent.chaldea.bbc_formatter import _convert_svt_info
        for i, member in enumerate(fillers, 1):
            self.assertEqual(member['skillLvs'], [0, 0, 0])
            self.assertEqual(_convert_svt_info(member, i, i < 3).skill_lvs, [0, 0, 0])

    def test_preserves_all_existing_data_and_commits_only_new_slots(self):
        data=self.data(); before=copy.deepcopy(data)
        files={str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        result=self.planner().optimize(data,{})
        self.assertEqual(data,before)
        self.assertEqual(result['data']['actions'],data['actions'])
        self.assertEqual(result['data']['unknownRoot'],data['unknownRoot'])
        self.assertEqual(result['data']['team']['unknownTeam'],data['team']['unknownTeam'])
        self.assertEqual(result['data']['team']['onFieldSvts'][0],data['team']['onFieldSvts'][0])
        self.assertIsNone(result['data']['team']['backupSvts'][2])
        self.assertEqual(result['summary']['addedServants'],4)
        ids=[m['svtId'] for m in self.members(result['data']) if m]
        self.assertEqual(len(ids),len(set(ids)))
        self.assertLessEqual(result['summary']['afterCost'],117)
        self.assertGreater(result['summary']['gain'],0)
        self.assertEqual(files,{str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file()})
        for stage, team in (('before', data), ('after', result['data'])):
            rows = result['breakdown'][stage]
            members = self.members(team)
            self.assertEqual(sum(row['total'] for row in rows), result['summary'][stage+'Bond'])
            self.assertEqual([(row['slot'], row['servantId']) for row in rows],
                             [(i, m['svtId']) for i, m in enumerate(members) if m])
            for row in rows:
                for bonus in row['bonuses']:
                    equipped = members[bonus['slot']][bonus['equipKey']]
                    self.assertEqual(bonus['equipId'], equipped['id'])
                    self.assertFalse(bonus['support'])
                    if bonus['equipId'] in (10, 20):
                        self.assertIs(bonus['limitBreak'], True)

    def test_breakdown_rounds_position_before_combining_matching_percentages(self):
        data = self.data()
        data['team']['onFieldSvts'][0]['equip1'] = {'id':20, 'limitBreak':True}
        data['team']['onFieldSvts'][1] = {'svtId':200, 'supportType':'friend',
                                         'equip1':{'id':10, 'limitBreak':True}}
        data['team']['backupSvts'][0] = {'svtId':400, 'equip1':{'id':30}}
        result = self.planner().optimize(data, {'costLimit':33, 'bondBase':103})
        details = result['breakdown']
        self.assertEqual((details['bondBase'], details['frontSupportPercent']), (103, 4))
        # 103 × 124% → 127，再算 127 × (20% + 10%) → 38。逐张取整会少 1 点。
        self.assertEqual([(r['slot'], r['frontPercent'], r['basePoints'], r['percent'],
                           r['percentPoints'], r['flatPoints'], r['total']) for r in details['after']],
                         [(0, 20, 127, 30, 38, 50, 215), (3, 0, 107, 10, 10, 50, 167)])
        self.assertEqual([{b['equipId'] for b in r['bonuses']} for r in details['after']],
                         [{10, 20, 30}, {10, 30}])

    def test_breakdown_discards_weaker_proposal_when_original_team_is_retained(self):
        data = self.data()
        data['team']['onFieldSvts'][0]['equip1'] = {'id':30}
        planner = self.planner()
        del planner.owned_equips[30]
        # 释放礼装后能补入 0 COST 从者，但两人的总收益仍低于原来一人带固定 +50。
        result = planner.optimize(data, {'costLimit':21, 'bondBase':10, 'modifyEquips':True})
        self.assertEqual(result['data'], data)
        self.assertEqual(result['breakdown']['after'], result['breakdown']['before'])
        row, = result['breakdown']['after']
        self.assertEqual((row['servantId'], row['total'], row['bonuses'][0]['equipId']), (100, 62, 30))

    def test_breakdown_distinguishes_trait_variants_and_uses_adjusted_rate(self):
        planner = self.planner()
        planner.servants[100]['bond']['tags_by_ascension'] = {'2':['lawful']}
        planner.equips[20]['bond'].update(target='lawful_female', effect_desc='秩序的女性+20%')
        data = self.data()
        data['team']['onFieldSvts'][0]['equip1'] = {'id':20}
        data['team']['onFieldSvts'][1] = {'svtId':200, 'supportType':'friend', 'equip1':{'id':10}}
        row, = planner.optimize(data, {'costLimit':28})['breakdown']['before']
        self.assertEqual([(b['targetLabel'], b['percent'], b['conditional']) for b in row['bonuses']],
                         [('秩序的女性', 4, True), ('全体', 2, False)])

    def test_grand_class_is_optional_and_checks_existing_support_and_candidates(self):
        for row in self.catalog["servants"]:
            row["classKey"] = "saber" if row["id"] <= 200 else "caster"
        data = self.data()
        planner = self.planner()
        generic = planner.optimize(data, {})
        restricted = planner.optimize(data, {"allowedClassKeys": ["saber"]})
        self.assertGreater(generic["summary"]["addedServants"], restricted["summary"]["addedServants"])
        self.assertEqual({row["svtId"] for row in self.members(restricted["data"]) if row}, {100, 200})
        data["team"]["onFieldSvts"][1] = {"svtId": 300, "supportType": "friend"}
        with self.assertRaisesRegex(EditorError, "第2槽"):
            planner.optimize(data, {"allowedClassKeys": ["saber"]})

    def test_owner_bond_card_uses_free_grand_slot_without_disturbing_other_equipment(self):
        self.catalog["equips"][-1]["filters"] = {"bondOwner": 100}
        data = self.data()
        original = data["team"]["onFieldSvts"][0]
        original.update(grandSvt=True, equip1={"id": 10}, equip3={"id": 30})
        default = self.planner().optimize(data, {})
        optimized = self.planner().optimize(data, {"preferOwnerBond": True})
        row = optimized["data"]["team"]["onFieldSvts"][0]
        self.assertEqual(row, original | {"equip2": {"id": 50}})
        self.assertEqual(default["data"]["team"]["onFieldSvts"][0], original)
        self.assertEqual(optimized["summary"]["afterCost"], default["summary"]["afterCost"])
        self.catalog["equips"][-1]["recognizable"] = False
        self.assertNotIn("equip2", self.planner().optimize(data, {"preferOwnerBond": True})["data"]["team"]["onFieldSvts"][0])
        self.catalog["equips"][-1]["recognizable"] = True
        original["classBoardData"] = {"grandBondEquipSkillChange": True}
        self.assertNotIn("equip2", self.planner().optimize(data, {"preferOwnerBond": True})["data"]["team"]["onFieldSvts"][0])

    def test_owner_bond_bonus_is_attributed_to_the_grand_slot_only_after_optimization(self):
        self.catalog["equips"][1]["filters"] = {"bondOwner": 100}
        data = self.data()
        data["team"]["onFieldSvts"][0]["grandSvt"] = True
        result = self.planner().optimize(data, {"preferOwnerBond": True})
        self.assertNotIn("equip2", data["team"]["onFieldSvts"][0])
        self.assertEqual(result["data"]["team"]["onFieldSvts"][0]["equip2"]["id"], 20)
        self.assertEqual(result["breakdown"]["before"][0]["bonuses"], [])
        bonuses = result["breakdown"]["after"][0]["bonuses"]
        personal, = [item for item in bonuses if item["equipId"] == 20]
        self.assertEqual((personal["slot"], personal["equipKey"]), (0, "equip2"))
        for stage in ("before", "after"):
            total = sum(row["total"] for row in result["breakdown"][stage])
            self.assertEqual(total, result["summary"][stage + "Bond"])

    def test_only_explicit_front_support_or_guest_adds_four_percent_to_bond_estimate(self):
        planner = self.planner()
        for prefer_full in (False, True):
            for slot, kind, expected in ((1, 'friend', 137), (1, 'npc', 137), (1, 'fixed', 137),
                                         (4, 'friend', 133), (1, None, 133)):
                with self.subTest(prefer_full=prefer_full, slot=slot, kind=kind):
                    data = self.data()
                    data['team']['onFieldSvts'][0]['equip1'] = {'id':10, 'limitBreak':True}
                    rows = data['team']['onFieldSvts' if slot < 3 else 'backupSvts']
                    if kind:
                        rows[slot % 3] = {'svtId':100, 'supportType':kind, 'equip1':{'id':50},
                                          'grandSvt':True, 'unknown':[1,2]}
                    result = planner.optimize(data, {'costLimit':28, 'bondBase':101,
                                             'reservedSupportSlot':slot, 'preferFullEquips':prefer_full})
                    self.assertEqual(self.members(result['data'])[slot], rows[slot % 3])
                    self.assertEqual(result['summary']['beforeCost'], 28)
                    self.assertEqual(result['summary']['beforeBond'], expected)
                    self.assertEqual(result['summary']['afterBond'], 2 * expected)
                    self.assertEqual(result['summary']['reservedSupportSlot'], slot)
                    self.assertEqual(result['breakdown']['frontSupportPercent'], 4 if kind and slot < 3 else 0)

    def test_normal_support_counts_primary_only_and_inherits_legacy_mlb(self):
        data = self.data()
        support = {'supportType':'friend', 'ceId':10, 'ceLimitBreak':True,
                   'equip1':{'candidates':[{'id':20, 'limitBreak':True}, {'id':30}]}}
        data['team']['onFieldSvts'][1] = support
        before = copy.deepcopy(data)
        planner = self.planner()
        result = planner.optimize(data, {'costLimit':28})
        self.assertEqual(result['summary']['beforeCost'], 28)
        self.assertEqual(result['summary']['beforeBond'], 1636)
        self.assertEqual(result['summary']['afterBond'], 3272)
        self.assertEqual(result['data']['team']['onFieldSvts'][1], support)
        self.assertEqual(data, before)
        self.assertTrue(any('首选礼装估算' in text for text in result['warnings']))

        support['equip1']['id'] = 0
        result = planner.optimize(data, {'costLimit':28})
        self.assertEqual(result['summary']['beforeBond'], 1488)
        self.assertEqual(result['data']['team']['onFieldSvts'][1], support)

    def test_grand_support_scores_three_primaries_with_borrowed_bonus_and_np50(self):
        planner = self.planner()
        planner.equips[9403520] = {'id':'9403520', 'cost':12,
            'bond':{'bonus_type':'percent', 'bonus':5, 'target':'all',
                    'atlas_effects':[{'strength_status':1, 'percent_bonus':1},
                                     {'strength_status':99, 'percent_bonus':5}]}}
        for np50, expected in ((False, 2058), (True, 2008)):
            with self.subTest(np50=np50):
                data = self.data()
                support = {'svtId':500, 'supportType':'friend', 'grandSvt':True,
                           'classBoardData':{'grandBondEquipSkillChange':np50, 'future':True},
                           'equip1':{'id':9403520, 'limitBreak':True, 'candidates':[{'id':10}]},
                           'equip2':{'id':30},
                           'equip3':{'id':20, 'limitBreak':True, 'candidates':[{'id':50}]}}
                data['team']['onFieldSvts'][1] = support
                result = planner.optimize(data, {'costLimit':28, 'preferFullEquips':True})
                self.assertEqual(result['summary']['afterCost'], 28)
                self.assertEqual(result['summary']['beforeBond'], expected)
                self.assertEqual(result['data']['team']['onFieldSvts'][1], support)
                row, = result['breakdown']['before']
                bonuses = row['bonuses']
                self.assertTrue(all(b['support'] and b['slot'] == 1 for b in bonuses))
                expected_slots = {'equip1':(9403520, 15, 0), 'equip3':(20, 20, 0)}
                if not np50:
                    expected_slots['equip2'] = (30, 0, 50)
                self.assertEqual({b['equipKey']:(b['equipId'], b['percent'], b['flat']) for b in bonuses},
                                 expected_slots)

    def test_support_flags_on_empty_slots_do_not_reserve_or_conflict(self):
        data = self.data()
        data['team']['onFieldSvts'][1] = {'svtId': 500, 'supportType': 'friend'}
        data['team']['onFieldSvts'][2] = {'supportType': 'friend', 'svtId': 0}
        data['team']['backupSvts'] = [{'supportType': 'npc'}, {'supportType': 'fixed'}, None]
        before = copy.deepcopy(data)
        result = self.planner().optimize(data, {})
        self.assertEqual(result['summary']['reservedSupportSlot'], 1)
        self.assertEqual(result['summary']['addedServants'], 4)
        self.assertEqual(data, before)

    def test_cost_shortage_falls_back_to_zero_star(self):
        result=self.planner().optimize(self.data(),{'costLimit':28})
        ids=[m['svtId'] for m in self.members(result['data']) if m]
        self.assertEqual(ids,[100,400])
        self.assertLessEqual(result['summary']['afterCost'],28)

    def test_preferred_rarity_is_applied_before_other_stars(self):
        result=self.planner().optimize(self.data(),{'preferredRarity':4})
        self.assertEqual(result['data']['team']['onFieldSvts'][1]['svtId'],300)

    def test_class_filter_applies_to_both_strategies_and_rarity_fallback(self):
        planner = self.planner()
        data = self.data()
        data['team']['onFieldSvts'] = [None, None, None]
        for prefer_full in (False, True):
            for classes, expected in ((['archer'], {300}), (['archer', 'lancer'], {300, 400}),
                                      ([], {100, 200, 300, 400, 500})):
                with self.subTest(prefer_full=prefer_full, classes=classes):
                    result = planner.optimize(data, {'allowedClassKeys': classes, 'preferFullEquips': prefer_full})
                    self.assertEqual({m['svtId'] for m in self.members(result['data']) if m}, expected)
                    self.assertIsNone(self.members(result['data'])[5])
                    self.assertEqual(result['data']['actions'], data['actions'])

    def test_class_filter_never_uses_other_classes_when_allowed_candidates_run_out(self):
        data = self.data()
        planner = self.planner()
        options = {'allowedClassKeys': ['saber']}
        for filters in ({'excludeServantIds': [200]}, {'costLimit': 28}):
            with self.subTest(filters=filters):
                result = planner.optimize(data, {**options, **filters})
                self.assertEqual(result['summary']['addedServants'], 0)
                self.assertTrue(any('仍有4个可补槽位' in warning for warning in result['warnings']))
        del planner.owned_servants[200]
        self.assertEqual(planner.optimize(data, options)['summary']['addedServants'], 0)

    def test_class_filter_and_servant_exclusions_apply_together_to_empty_slots(self):
        data = self.data()
        data['team']['onFieldSvts'][0]['svtId'] = 300
        before = copy.deepcopy(data)
        planner = self.planner()
        for prefer_full in (False, True):
            with self.subTest(prefer_full=prefer_full):
                result = planner.optimize(data, {
                    'allowedClassKeys': ['saber', 'archer'],
                    'excludeServantIds': [101, 300],  # Alias of Saber 100 and the preselected Archer.
                    'preferFullEquips': prefer_full,
                })
                roster = self.members(result['data'])
                self.assertEqual(roster[0], self.members(before)[0])
                self.assertEqual([member['svtId'] for member in roster[1:] if member], [200])
                self.assertEqual(result['summary']['addedServants'], 1)
                self.assertEqual(result['data']['actions'], before['actions'])
                self.assertEqual(data, before)

    def test_unscored_slots_still_use_cost_and_identity_and_supply_equipment_bonuses(self):
        planner = self.planner()
        data = self.data()
        data['team']['onFieldSvts'][0].update(svtId=101, equip1={'id':20, 'limitBreak':True})
        data['team']['onFieldSvts'][1] = {'svtId':200, 'supportType':'friend'}
        data['team']['backupSvts'] = [{'svtId':400, 'equip1':{'id':30}}, None,
                                     {'svtId':300, 'equip1':{'id':50}}]
        before = copy.deepcopy(data)
        # 1 号位是 100 的别名。即便有空位和足够 COST，也不能补入 100 或 400。
        options = {'excludeBondSlots':[3, 0], 'excludeServantIds':[200, 500], 'bondBase':1000}
        for prefer_full in (False, True):
            with self.subTest(prefer_full=prefer_full):
                result = planner.optimize(data, {**options, 'preferFullEquips':prefer_full})
                self.assertEqual(result['data'], before)
                self.assertEqual(result['summary']['gain'], 0)
                self.assertEqual(result['breakdown']['excludeBondSlots'], [0, 3])
                for stage in ('before', 'after'):
                    self.assertEqual(result['summary'][stage+'Cost'], 57)
                    self.assertEqual(result['summary'][stage+'Bond'], 1298)
                    row, = result['breakdown'][stage]
                    # 6 号位保留后排身份，前排助战 +4%，再算女性 +20% 和固定 +50。
                    self.assertEqual((row['slot'], row['basePoints'], row['total']), (5, 1040, 1298))
                    self.assertEqual({(b['slot'], b['equipId']) for b in row['bonuses']}, {(0, 20), (3, 30)})
        with self.assertRaisesRegex(EditorError, 'COST'):
            planner.optimize(data, {**options, 'costLimit':56})
        with self.assertRaisesRegex(EditorError, '职阶'):
            planner.optimize(data, {**options, 'allowedClassKeys':['saber', 'archer']})
        self.assertEqual(data, before)

    def test_unscored_wearer_changes_best_recruit_and_equipment_in_both_strategies(self):
        planner = self.planner()
        planner.equips[10]['bond'] = {'bonus_type':'percent', 'bonus':25, 'target':'male'}
        data = self.data()
        data['team']['onFieldSvts'][0]['equip1'] = {'id':20, 'limitBreak':True}
        # 预算只够再补一名五星和全队一张礼装。两位女性各 +20% 优于单人 +25%。
        options = {'costLimit':44, 'bondBase':1000, 'modifyEquips':True, 'excludeServantIds':[300, 400]}
        for prefer_full in (False, True):
            with self.subTest(prefer_full=prefer_full):
                opts = {**options, 'preferFullEquips':prefer_full}
                normal = planner.optimize(data, opts)
                first, second = self.members(normal['data'])[:2]
                self.assertEqual((first['equip1']['id'], second['svtId']), (20, 500))
                # 排除 1 号位收益后，仍可用她的礼装位给新补入的男性 +25%。
                result = planner.optimize(data, {**opts, 'excludeBondSlots':[0]})
                first, second = self.members(result['data'])[:2]
                self.assertEqual((first['svtId'], first['equip1']['id'], second['svtId']), (100, 10, 200))
                self.assertEqual(result['breakdown']['before'], [])
                row, = result['breakdown']['after']
                self.assertEqual((row['slot'], row['total']), (1, 1500))
                summary = result['summary']
                self.assertEqual((summary['beforeBond'], summary['afterBond'], summary['gain']), (0, 1500, 1500))

    def test_excluding_only_capped_member_without_recruits_keeps_the_original_equipment(self):
        planner = self.planner()
        planner.owned_servants[100].update(bond_level=15, bond_limit=15)
        data = self.data()
        before = copy.deepcopy(data)
        options = {'excludeServantIds':[200, 300, 400, 500]}
        normal = planner.optimize(data, options)
        self.assertNotIn('excludeBondSlots', normal['breakdown'])
        self.assertGreater(normal['summary']['afterBond'], 0)
        self.assertTrue(any('羁绊上限' in text for text in normal['warnings']))
        for prefer_full in (False, True):
            with self.subTest(prefer_full=prefer_full):
                result = planner.optimize(data, {**options, 'excludeBondSlots':[0], 'modifyEquips':True,
                                                 'preferFullEquips':prefer_full})
                self.assertEqual(result['data'], before)
                self.assertEqual(result['changes'], [])
                self.assertEqual(result['breakdown']['before'], [])
                self.assertEqual(result['breakdown']['after'], [])
                self.assertEqual(result['summary']['afterBond'], 0)
                self.assertFalse(any('羁绊上限' in text for text in result['warnings']))
        with self.assertRaisesRegex(EditorError, 'COST'):
            planner.optimize(data, {**options, 'excludeBondSlots':[0], 'modifyEquips':True, 'costLimit':16})

    def test_excluding_bond_requires_distinct_occupied_own_slots(self):
        planner = self.planner()
        data = self.data()
        data['team']['onFieldSvts'][1] = {'svtId':200, 'supportType':'friend'}
        before = copy.deepcopy(data)
        self.assertEqual(planner.settings()['defaults']['excludeBondSlots'], [])
        for slots in (None, 0, [False], ['0'], [0.0], [-1], [6], [0, 0], [1], [0, 3]):
            with self.subTest(slots=slots), self.assertRaisesRegex(EditorError, '号位'):
                planner.optimize(data, {'excludeBondSlots':slots})
        self.assertEqual(data, before)

    def test_default_bond_cap_filter_applies_to_both_strategies_and_retains_current_members(self):
        self.assertEqual(self.planner().settings()['inventory']['servants']['bondKnown'], 0)
        rows = [
            {'id':101,'bond_level':15,'bond_limit':15},  # Alias of 100.
            {'id':200,'bond_level':10,'bond_limit':10},
            {'id':300,'bond_level':10,'bond_limit':11},
            {'id':400,'bond_level':0,'bond_limit':None},
            {'id':500,'bond_level':True,'bond_limit':1},
        ]
        self.write('config/Inventory/player_servants.json', {
            'schema_version':1,'kind':'servants','scan_complete':True,'count':len(rows),
            'source':'capture','region':'CN','captured_at':'2026-08-07T21:55:50+08:00','servants':rows,
        })
        data = self.data()
        own = data['team']['onFieldSvts'][0]
        own['svtId'] = 200
        support = {'svtId':100,'supportType':'friend'}
        data['team']['onFieldSvts'][1] = support
        planner = self.planner()
        settings = planner.settings()
        self.assertIs(settings['defaults']['excludeMaxBondServants'], True)
        status = settings['inventory']['servants']
        self.assertEqual((status['source'], status['region'], status['bondKnown']), ('capture', 'CN', 3))
        self.assertEqual(status['capturedAt'], '2026-08-07T21:55:50+08:00')
        for prefer_full in (False, True):
            for owned_only in (False, True):
                with self.subTest(prefer_full=prefer_full, owned_only=owned_only):
                    options = {'ownedServantsOnly':owned_only, 'preferFullEquips':prefer_full}
                    result = planner.optimize(data, options)
                    roster = self.members(result['data'])
                    self.assertEqual(roster[:2], [own, support])
                    self.assertEqual({row['svtId'] for row in roster[2:] if row}, {300, 400, 500})
                    self.assertTrue(any('跳过了1名已达羁绊上限的补位候选' in text for text in result['warnings']))
                    result = planner.optimize(data, {**options, 'excludeMaxBondServants':False})
                    self.assertEqual({row['svtId'] for row in self.members(result['data'])[2:] if row}, {100, 300, 400, 500})

    def test_bond_cap_filter_keeps_servants_with_conflicting_or_invalid_progress(self):
        planner = self.planner()
        planner.owned_servants[100].update(bond_level=10, bond_limit=10)
        planner.owned_servants[101] = {'id':101,'bond_level':10,'bond_limit':11}
        planner.owned_servants[200].update(bond_level=0, bond_limit=0)
        planner.owned_servants[300].update(bond_level=12, bond_limit=10)
        planner.owned_servants[500].update(bond_level='10', bond_limit=10)
        data = self.data()
        data['team']['onFieldSvts'][0] = None
        result = planner.optimize(data, {})
        self.assertEqual({row['svtId'] for row in self.members(result['data']) if row}, {100, 200, 300, 400, 500})

    def test_class_conflict_reports_existing_member_and_support_without_changing_team(self):
        data = self.data()
        data['team']['onFieldSvts'][0]['svtId'] = 101  # Alias of the Saber member.
        data['team']['onFieldSvts'][1] = {'svtId': 500, 'supportType': 'friend'}
        before = copy.deepcopy(data)
        planner = self.planner()
        with self.assertRaisesRegex(EditorError, '第1槽从者100.*第2槽从者500.*调整对应槽位'):
            planner.optimize(data, {'allowedClassKeys': ['archer']})
        self.assertEqual(data, before)
        result = planner.optimize(data, {'allowedClassKeys': ['saber', 'caster']})
        self.assertEqual(self.members(result['data'])[:2], self.members(data)[:2])

    def test_class_filter_explains_unconfirmed_support(self):
        data = self.data()
        data['team']['onFieldSvts'][1] = {'supportType': 'friend', 'ceId': 10}
        planner = self.planner()
        result = planner.optimize(data, {'allowedClassKeys': ['saber']})
        self.assertEqual(self.members(result['data'])[1], self.members(data)[1])
        self.assertTrue(any('第2槽的助战尚未指定从者' in warning for warning in result['warnings']))

        data['team']['onFieldSvts'][1]['svtId'] = 999
        with self.assertRaisesRegex(EditorError, '无法确认第2槽从者#999的职阶'):
            planner.optimize(data, {'allowedClassKeys': ['saber']})

    def test_full_equips_reserves_cost_across_multiple_empty_slots(self):
        data = self.data()
        data['team']['onFieldSvts'][1] = {'svtId':200, 'equip1':{'id':99}}
        planner = self.planner()
        self.png('servant_face/f_600.png')
        planner.servants[600] = {**copy.deepcopy(planner.servants[300]),
                                 'id':'600', 'rarity':1, 'cost':4, 'images':['f_600.png']}
        planner.public[600] = {'id':600, 'name':'从者600'}
        planner.owned_servants[600] = {'id':600}

        legacy = planner.optimize(data, {'costLimit':98})
        default = self.members(legacy['data'])
        self.assertEqual(default[2]['svtId'], 500)
        self.assertLess(sum(bool(m and m.get('equip1')) for m in default), 5)

        full = planner.optimize(data, {'costLimit':98, 'preferFullEquips':True})
        members = self.members(full['data'])
        self.assertEqual(members[:2], self.members(data)[:2])
        self.assertEqual([m['svtId'] for m in members[2:5]], [300, 600, 400])
        self.assertEqual({m['equip1']['id'] for m in members[2:5]}, {10, 20, 30})
        self.assertIsNone(members[5])
        self.assertGreater(full['summary']['afterBond'], legacy['summary']['afterBond'])
        self.assertEqual(full['summary']['afterCost'], 98)

        roomy = planner.optimize(data, {'costLimit':102, 'preferFullEquips':True})
        members = self.members(roomy['data'])
        self.assertEqual(members[2]['svtId'], 500)
        self.assertEqual({m['equip1']['id'] for m in members[2:5]}, {10, 20, 30})

        partial = planner.optimize(data, {'costLimit':91, 'preferFullEquips':True})
        members = self.members(partial['data'])
        self.assertEqual([m['svtId'] for m in members[2:5]], [500, 600, 400])
        self.assertEqual(sum(bool(m.get('equip1')) for m in members[2:5]), 2)
        self.assertLessEqual(partial['summary']['afterCost'], 91)

    def test_full_equips_retains_stronger_equip_when_two_cards_would_reduce_bond(self):
        data = self.data()
        data['team']['onFieldSvts'][0]['equip1'] = {'id':20, 'limitBreak':True}
        data['team']['onFieldSvts'][1] = {'svtId':300}
        planner = self.planner()
        planner.equips[10].update(cost=4, bond={'bonus_type':'flat_per_servant', 'bonus':1})
        planner.equips[30]['bond']['bonus'] = 1
        options = {'costLimit':40, 'modifyEquips':True, 'excludeServantIds':[200, 400, 500]}

        default = planner.optimize(data, options)
        self.assertEqual(default['summary']['gain'], 0)
        full = planner.optimize(data, {**options, 'preferFullEquips':True})
        members = self.members(full['data'])
        self.assertEqual(members[0]['equip1'], data['team']['onFieldSvts'][0]['equip1'])
        self.assertNotIn('equip1', members[1])
        self.assertEqual(full['summary']['gain'], 0)
        self.assertEqual(full['summary']['afterCost'], 40)

    def test_full_equips_at_117_combines_high_bond_cards_with_one_owned_portrait(self):
        data = self.data()
        support = {'svtId':500, 'supportType':'friend', 'equip1':{'id':9400970}}
        data['team']['onFieldSvts'] = [{'svtId':100}, {'svtId':200}, {'svtId':300}]
        data['team']['backupSvts'] = [{'svtId':400}, {'svtId':500}, support]
        planner = self.planner()
        planner.servants[400].update(cost=7, rarity=3)
        for identity in (100, 300, 500):
            planner.servants[identity]['bond']['tags'].append('fsn')
        planner.equips[30].update(cost=12, bond={'bonus_type':'percent', 'bonus':5, 'target':'all'})
        for identity, bonus_type, bonus, target, cost in (
            (9400970, 'flat_per_servant', 50, 'all', 5),
            (9400980, 'flat_per_servant', 50, 'all', 5),
            (9308100, 'percent', 10, 'fsn', 9),
            (9308110, 'percent', 10, 'fsn', 9),
        ):
            image = f'f_{identity}.png'
            for purpose in ('list', 'team'):
                self.png(f'EquipFaces/{purpose}/{image}')
            planner.equips[identity] = {'id':str(identity), 'cost':cost, 'images':[image],
                                       'bond':{'bonus_type':bonus_type, 'bonus':bonus, 'target':target}}
            if identity != 9400970:
                planner.owned_equips[identity] = {'id':identity}

        for owned, portrait in ((False, 9400970), (True, 9400980)):
            with self.subTest(owned=owned):
                result = planner.optimize(data, {'preferFullEquips':True, 'ownedEquipsOnly':owned})
                members = self.members(result['data'])
                self.assertEqual({m['equip1']['id'] for m in members[:5]}, {10, 20, 30, 9308100, portrait})
                self.assertEqual(members[5], support)
                self.assertEqual(result['summary']['afterCost'], 117)
                self.assertEqual(result['summary']['beforeBond'], 6970)
                self.assertGreater(result['summary']['gain'], 1000)

        # 清理旧版留下的同组礼装不会损失羁绊，也不该被算作少铺了一格。
        data['team']['onFieldSvts'][0]['equip1'] = {'id':9400970}
        data['team']['onFieldSvts'][1]['equip1'] = {'id':9400980}
        planner.owned_equips = {9400970:{'id':9400970}}
        result = planner.optimize(data, {'preferFullEquips':True, 'modifyEquips':True})
        equipped = [m['equip1']['id'] for m in self.members(result['data'])[:5] if m.get('equip1')]
        self.assertEqual(equipped, [9400970])
        self.assertEqual(result['summary']['gain'], 0)
        for stage in ('before', 'after'):
            for row in result['breakdown'][stage]:
                self.assertEqual(row['flatPoints'], 100)
                self.assertCountEqual([b['support'] for b in row['bonuses']], [False, True])

    def test_explicit_exclusions_and_alias_deduplication(self):
        data=self.data(); data['team']['onFieldSvts'][0]['svtId']=101
        result=self.planner().optimize(data,{'excludeServantIds':[500,200]})
        ids=[m['svtId'] for m in self.members(result['data']) if m]
        self.assertNotIn(100,ids); self.assertNotIn(200,ids); self.assertNotIn(500,ids)
        self.assertIn(101,ids)

    def test_replace_equips_is_explicit_and_preserves_unknown_equip_fields(self):
        result=self.planner().optimize(self.data(),{'modifyEquips':True})
        member=result['data']['team']['onFieldSvts'][0]
        self.assertNotEqual(member.get('equip1',{}).get('id'),50)
        self.assertEqual(member['equip1']['futureCe'],{'keep':True})
        self.assertEqual(member['future'],{'keep':[1,None]})

    def test_event_equips_excluded_and_mlb_requirements_written(self):
        result=self.planner().optimize(self.data(),{})
        equips=[m['equip1'] for m in self.members(result['data']) if m and m.get('equip1')]
        self.assertNotIn(40,[e['id'] for e in equips])
        for e in equips:
            if e['id'] in (10,20): self.assertIs(e['limitBreak'],True)

    def test_confirmed_mlb_filter_rejects_unknown_mlb(self):
        result=self.planner().optimize(self.data(),{'confirmedMlbOnly':True})
        ids=[m['equip1']['id'] for m in self.members(result['data']) if m and m.get('equip1')]
        self.assertIn(10,ids); self.assertNotIn(20,ids)

    def test_protected_unmlb_equip_scores_base_and_not_added_twice(self):
        data=self.data(); data['team']['onFieldSvts'][0]['equip1']={'id':10,'limitBreak':False}
        result=self.planner().optimize(data,{})
        self.assertEqual(result['summary']['beforeBond'],1468)
        bonus, = result['breakdown']['before'][0]['bonuses']
        self.assertEqual((bonus['equipId'], bonus['limitBreak'], bonus['percent']), (10, False, 2))
        ids=[m['equip1']['id'] for m in self.members(result['data']) if m and m.get('equip1')]
        self.assertEqual(ids.count(10),1)

    def test_legacy_equip_and_limit_break_are_protected(self):
        data=self.data(); m=data['team']['onFieldSvts'][0]; m.pop('equip1');m.update(ceId=10,ceLimitBreak=True)
        result=self.planner().optimize(data,{})
        self.assertEqual(result['data']['team']['onFieldSvts'][0],m)
        self.assertEqual(result['summary']['beforeBond'],1584)

    def test_grand_automatically_prices_only_main_equip_and_keeps_three_equips(self):
        data=self.data(); m=data['team']['onFieldSvts'][0];m.update(grandSvt=True,equip2={'id':10,'limitBreak':True},equip3={'id':20,'limitBreak':True},classBoardData={'future':3})
        result=self.planner().optimize(data,{'modifyEquips':True})
        self.assertEqual(result['data']['team']['onFieldSvts'][0],m)
        self.assertEqual(result['summary']['beforeCost'],28)
        # The two extra slots contribute 10% and 20%, and the cards stay occupied.
        self.assertEqual(result['summary']['beforeBond'],1872)
        self.assertNotIn(10, [member['equip1']['id'] for member in self.members(result['data'])[1:]
                              if member and member.get('equip1')])
        self.assertLessEqual(result['summary']['afterCost'],117)

    def test_free_grand_slots_do_not_require_cost_catalog_entries(self):
        data=self.data(); m=data['team']['onFieldSvts'][0]
        m.update(grandSvt=True,equip2={'id':987654321},equip3={'id':987654322})
        result=self.planner().optimize(data,{})
        self.assertEqual(result['summary']['beforeCost'],28)
        self.assertEqual(result['data']['team']['onFieldSvts'][0],m)
        self.assertEqual(result['summary']['beforeBond'],1440)
        self.assertTrue(any('987654321' in text and '零加成' in text for text in result['warnings']))
        self.assertTrue(any('987654322' in text and '零加成' in text for text in result['warnings']))

    def test_multiple_grand_members_charge_only_servants_and_main_equips(self):
        data=self.data()
        data['team']['onFieldSvts'][0].update(grandSvt=True,equip2={'id':10},equip3={'id':20})
        data['team']['onFieldSvts'][1]={'svtId':200,'grandSvt':True,'equip1':{'id':30},'equip2':{'id':20},'equip3':{'id':10}}
        result=self.planner().optimize(data,{})
        self.assertEqual(result['summary']['beforeCost'],49)
        self.assertEqual(result['data']['team']['onFieldSvts'][:2],data['team']['onFieldSvts'][:2])

    def test_unknown_fixed_equip_effect_keeps_known_cost(self):
        data=self.data();data['team']['onFieldSvts'][0]['equip1']={'id':99,'future':1}
        result=self.planner().optimize(data,{})
        self.assertEqual(result['summary']['beforeCost'],25)
        self.assertEqual(result['data']['team']['onFieldSvts'][0]['equip1'],{'id':99,'future':1})
        self.assertTrue(any('零加成' in s for s in result['warnings']))

    def test_missing_templates_never_become_candidates(self):
        (self.root/'assets/resource/base/image/servant_face/f_500.png').unlink()
        (self.root/'assets/resource/base/image/EquipFaces/list/f_20.png').unlink()
        result=self.planner().optimize(self.data(),{})
        self.assertNotIn(500,[m['svtId'] for m in self.members(result['data']) if m])
        self.assertNotIn(20,[m['equip1']['id'] for m in self.members(result['data']) if m and m.get('equip1')])

    def test_editor_only_picture_cannot_replace_missing_team_template(self):
        (self.root/'assets/resource/base/image/EquipFaces/team/f_20.png').unlink()
        preview=self.root/'agent/battle_editor/data/ui/media/f_20.png'
        preview.parent.mkdir(parents=True)
        preview.write_bytes(b'editor preview only')
        result=self.planner().optimize(self.data(),{'ownedEquipsOnly':False})
        self.assertNotIn(20,[m['equip1']['id'] for m in self.members(result['data']) if m and m.get('equip1')])

    def test_invalid_inventory_requires_explicit_opt_out(self):
        for corruption in ({'schema_version':0}, {'schema_version':1,'kind':'servants','scan_complete':False},
                           {'schema_version':1,'kind':'servants','scan_complete':True,'count':2,'servants':[{'id':100},{'id':100}]}):
            self.write('config/Inventory/player_servants.json',corruption)
            with self.assertRaisesRegex(EditorError,'本地从者库不可用'): self.planner().optimize(self.data(),{})
            result=self.planner().optimize(self.data(),{'ownedServantsOnly':False})
            self.assertTrue(any('全图鉴' in s for s in result['warnings']))

    def test_incomplete_inventory_warnings_distinguish_capture_from_scan(self):
        planner = self.planner()
        planner.servant_status.update(source='capture', catalogComplete=False)
        planner.equip_status.update(source='scan', catalogComplete=False)
        warnings = planner.optimize(self.data(), {})['warnings']
        self.assertTrue(any('抓包中的部分卡片未纳入库存' in warning for warning in warnings))
        self.assertTrue(any('本地礼装库可能遗漏缺模板对象' in warning for warning in warnings))
        self.assertFalse(any('本地从者库可能遗漏缺模板对象' in warning for warning in warnings))

    def test_options_and_team_shape_fail_without_mutating_input(self):
        for patch in ({'costLimit':True},{'costLimit':0},{'preferredRarity':6},{'bondBase':-1},{'ownedEquipsOnly':'true'},
                      {'preferFullEquips':'true'},{'preferOwnerBond':'true'},{'excludeMaxBondServants':'true'},
                      {'reservedSupportSlot':6},{'excludeServantIds':[True]},{'unknown':1},{'currentCost':0}):
            data=self.data();before=copy.deepcopy(data)
            with self.subTest(patch=patch), self.assertRaises(EditorError): self.planner().optimize(data,patch)
            self.assertEqual(data,before)
        for rows in ({},False,[{'svtId':''},None,None],[{'svtId':100,'supportType':'other'},None,None]):
            data=self.data();data['team']['onFieldSvts']=rows
            with self.assertRaises(EditorError): self.planner().optimize(data,{})

    def test_class_filter_rejects_invalid_values_instead_of_running_unrestricted(self):
        planner = self.planner()
        for classes in (None, 'saber', {'saber': True}, [''], ['Saber'], ['saber', 'unlisted'], [True], [{}]):
            with self.subTest(classes=classes), self.assertRaisesRegex(EditorError, '允许出战的职阶'):
                planner.optimize(self.data(), {'allowedClassKeys': classes})

    def test_invalid_support_and_retained_cost_are_rejected(self):
        data=self.data()
        with self.assertRaisesRegex(EditorError,'空位'): self.planner().optimize(data,{'reservedSupportSlot':0})
        with self.assertRaisesRegex(EditorError,'超过上限'): self.planner().optimize(data,{'costLimit':27})
        data['team']['backupSvts']=[{'svtId':200,'supportType':'friend'},{'svtId':300,'supportType':'npc'},None]
        with self.assertRaisesRegex(EditorError,'一个助战'): self.planner().optimize(data,{})

    def test_no_local_duplicate_and_no_more_than_five(self):
        data=self.data(); data['team']['onFieldSvts'][1]={'svtId':101}
        with self.assertRaisesRegex(EditorError,'重复自有'): self.planner().optimize(data,{})
        data['team']['onFieldSvts']=[{'svtId':100},{'svtId':200},{'svtId':300}]
        data['team']['backupSvts']=[{'svtId':400},{'svtId':500},{'svtId':100}]
        with self.assertRaisesRegex(EditorError,'空位'): self.planner().optimize(data,{})

    def test_empty_candidate_range_returns_clear_warning(self):
        self.write('config/Inventory/player_equips.json',{'schema_version':1,'kind':'equips','scan_complete':True,'count':0,'equips':[]})
        result=self.planner().optimize(self.data(),{})
        self.assertEqual(result['summary']['candidateEquips'],0)
        self.assertTrue(any('没有可用' in s for s in result['warnings']))


class Chaldea94255RegressionTests(unittest.TestCase):
    def test_real_share_import_and_bond_plan_preserve_combat_and_grand_slots(self):
        from agent.battle_editor.validation import validate_battle
        root=Path(__file__).resolve().parents[1]
        data=json.loads((root/'tests/fixtures/battle_editor/chaldea_94255.json').read_text('utf-8'))
        before=copy.deepcopy(data)
        planner=BondPlanner(root)
        report=validate_battle(data,planner.catalog)
        self.assertTrue(report['valid'],report)
        result=planner.optimize(data,{'ownedServantsOnly':False,'ownedEquipsOnly':False})
        self.assertEqual(result['summary']['beforeCost'],40)
        self.assertLessEqual(result['summary']['afterCost'],117)
        self.assertEqual(result['summary']['addedServants'],3)
        self.assertEqual(result['data']['team']['onFieldSvts'][:2],data['team']['onFieldSvts'][:2])
        self.assertEqual(result['data']['actions'],data['actions'])
        self.assertEqual(result['data']['delegate'],{'actWeightSelections':[-1,-1]})
        self.assertEqual(data,before)


    def test_full_catalog_can_match_a_legal_high_bond_team_at_cost_117(self):
        root = Path(__file__).resolve().parents[1]
        planner = BondPlanner(root)
        data = {'team': {'onFieldSvts': [None] * 3, 'backupSvts': [None] * 3}}
        result = planner.optimize(data, {
            'costLimit': 117, 'ownedServantsOnly': False, 'ownedEquipsOnly': False, 'preferFullEquips': True,
        })
        # 前五个槽位的合法基准由独立整数规划找到。只要求达到此基准，图鉴扩大后可以更高。
        from agent.battle_editor.bond_optimizer import matcher
        witness = [{**planner.servants[sid], 'slot': slot}
                   for slot, sid in enumerate((2300900, 901100, 303000, 106700, 800100))]
        ce_rows = [planner.equips[eid] for eid in (9401970, 9407740, 9407850, 9408390, 9408590)]
        self.assertLessEqual(sum(row['cost'] for row in [*witness, *ce_rows]), 117)
        self.assertGreaterEqual(result['summary']['afterBond'], matcher.team_bond_score(witness, ce_rows))
        self.assertLessEqual(result['summary']['afterCost'], 117)


class BondWorkerTests(unittest.TestCase):
    def server(self):
        return SimpleNamespace(root=Path(__file__).resolve().parents[1],_bond_planning=threading.BoundedSemaphore(1))

    def test_worker_timeout_releases_planner_and_never_returns_partial_data(self):
        from agent.battle_editor.server import EditorHTTPServer as EditorServer
        server=self.server()
        with patch('agent.battle_editor.server.subprocess.run',side_effect=subprocess.TimeoutExpired('worker',45)) as run:
            with self.assertRaisesRegex(EditorError,'超过45秒'): EditorServer.optimize_bond(server,{}, {})
        self.assertEqual(run.call_args.kwargs['timeout'],45)
        self.assertTrue(server._bond_planning.acquire(False))
        server._bond_planning.release()

    def test_busy_worker_does_not_launch_another_process(self):
        from agent.battle_editor.server import EditorHTTPServer as EditorServer
        server=self.server();server._bond_planning.acquire()
        with patch('agent.battle_editor.server.subprocess.run') as run:
            with self.assertRaisesRegex(EditorError,'已有羁绊规划'): EditorServer.optimize_bond(server,{}, {})
            run.assert_not_called()
        server._bond_planning.release()

    def test_worker_errors_preserve_actionable_code(self):
        from agent.battle_editor.server import EditorHTTPServer as EditorServer
        server=self.server()
        response={'ok':False,'error':{'code':'bond_inventory_unavailable','message':'库存不可用','status':422}}
        with patch('agent.battle_editor.server.subprocess.run',return_value=SimpleNamespace(returncode=0,stdout=json.dumps(response))):
            with self.assertRaises(EditorError) as raised: EditorServer.optimize_bond(server,{}, {})
        self.assertEqual(raised.exception.code,'bond_inventory_unavailable')
        self.assertEqual(raised.exception.status,422)
        self.assertTrue(server._bond_planning.acquire(False));server._bond_planning.release()


if __name__=='__main__': unittest.main()

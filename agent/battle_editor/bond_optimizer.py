"""Offline, non-mutating adapter for the project's existing bond planner.

No Custom Action, device connection, network, storage write or Maa import belongs
here. The editor sends a snapshot and commits its returned tree as one edit.
"""
from __future__ import annotations

import copy
from contextlib import nullcontext
import importlib.util
import json
import math
from pathlib import Path
import sys

from .inventory_storage import bond_progress as _bond_progress, inventory_document_status, positive_id as _id
from .storage import EditorError, within
try:
    from ..inventory_lock import inventory_lock
except ImportError:
    from inventory_lock import inventory_lock
try:
    from ..battle.data.chaldea_roster import is_empty_member
except ImportError:
    from battle.data.chaldea_roster import is_empty_member
try:
    from support_ce import resolve_external_image
except ModuleNotFoundError:
    from ..support_ce import resolve_external_image

_name = '_maafgo_editor_bond_matcher'
if _name not in sys.modules:
    _spec = importlib.util.spec_from_file_location(_name, Path(__file__).resolve().parents[1] / 'custom/bond_matcher.py')
    _module = importlib.util.module_from_spec(_spec)
    sys.modules[_name] = _module
    _spec.loader.exec_module(_module)
matcher = sys.modules[_name]

DEFAULT_OPTIONS = {'costLimit':117, 'bondBase':1200, 'preferredRarity':5,
                   'preferFullEquips':False, 'preferOwnerBond':False, 'allowedClassKeys':[],
                   'ownedServantsOnly':True, 'ownedEquipsOnly':True,
                   'modifyEquips':False, 'confirmedMlbOnly':False,
                   'excludeMaxBondServants':True,
                   'reservedSupportSlot':None, 'excludeServantIds':[], 'excludeBondSlots':[], 'currentCost':None}


def _integer(value, label, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise EditorError('bond_option_invalid', f'{label}必须是{minimum}～{maximum}的整数')
    return value


def _excluded_bond_slots(value, roster, supports):
    label = '“本次不计羁绊的号位”'
    if not isinstance(value, list) or any(type(slot) is not int or not 0 <= slot < len(roster) for slot in value):
        raise EditorError('bond_option_invalid', f'无法读取{label}，请重新打开“自动羁绊最大化”，从 1～6 号位中勾选已上阵的自有从者。')
    slots = set()
    for slot in value:
        if slot in slots:
            raise EditorError('bond_option_invalid', f'{label}中第{slot+1}号位重复。请重新打开“自动羁绊最大化”，每个号位只勾选一次。')
        if slot in supports:
            raise EditorError('bond_option_invalid', f'第{slot+1}号位是助战，本来就不计入自身羁绊。请在{label}中只勾选自有从者。')
        if not roster[slot]:
            raise EditorError('bond_option_invalid', f'第{slot+1}号位是空位，无法排除尚未上阵的从者。请在{label}中只勾选已上阵的自有从者。')
        slots.add(slot)
    return slots


def _read_roster(data):
    if not isinstance(data, dict) or not isinstance(data.get('team'), dict):
        raise EditorError('bond_team_invalid', '需要有效的当前编队')
    roster = []
    for key in ('onFieldSvts','backupSvts'):
        rows = data['team'].get(key)
        if rows is None: rows = []
        if not isinstance(rows, list) or len(rows) > 3 or any(x is not None and not isinstance(x, dict) for x in rows):
            raise EditorError('bond_team_invalid', '编队必须是六个有效槽位')
        rows = [None if is_empty_member(member) else member for member in rows]
        if any(m is not None and (
            (_id(m.get('svtId')) is None and not (
                m.get('supportType') == 'friend' and (m.get('svtId') is None
                or type(m.get('svtId')) is int and m['svtId'] == 0)))
            or m.get('supportType') not in (None,'none','friend','npc','fixed')) for m in rows):
            raise EditorError('bond_team_invalid', '已有成员的从者ID或类型无效，请先修正编队')
        roster.extend([*rows, *([None] * (3-len(rows)))])
    supports = [i for i,m in enumerate(roster) if m and m.get('supportType') in ('friend','npc','fixed')]
    if len(supports) > 1:
        raise EditorError('bond_team_invalid', '编队只能包含一个助战槽位')
    return roster, supports


def _first_equip(member, key):
    stored = member.get(key) or {}
    if not isinstance(stored, dict):
        raise EditorError('bond_team_invalid', '礼装字段必须是对象')
    # The top-level equipment is the primary choice. `candidates` contains alternates.
    legacy = member if key == 'equip1' else {}
    raw_id = stored.get('id')
    if raw_id is None:
        raw_id = legacy.get('ceId')
    limit_break = stored.get('limitBreak', legacy.get('ceLimitBreak')) is True
    return stored, _id(raw_id), limit_break


def _json(root, relative):
    path = within(root / relative, root)
    if not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError(f'文件缺失或过大：{relative}')
    return json.loads(path.read_text('utf-8-sig'))


def _inventory(root, kind):
    try:
        document = _json(root, f'config/Inventory/player_{kind}.json')
        return inventory_document_status(document, kind)
    except (OSError, ValueError, UnicodeError, EditorError) as error:
        return {'available':False, 'count':0, 'message':str(error)}, {}


def read_inventory(root):
    """Read both inventories under the same lock as capture replacement."""
    root = Path(root).resolve()
    directory = (root / 'config/Inventory').resolve()
    lock = inventory_lock(directory) if directory.is_relative_to(root) else nullcontext()
    try:
        with lock:
            return {kind:_inventory(root, kind) for kind in ('servants', 'equips')}
    except TimeoutError as error:
        raise EditorError('bond_inventory_busy', '个人库存正在更新，无法读取完整的从者库和礼装库。请等导入或构建库存完成后，重新打开“自动羁绊最大化”。', 409) from error


def _requires_mlb(equip):
    return any(isinstance(e, dict) and e.get('strength_status') == 99
               for e in (equip.get('bond') or {}).get('atlas_effects') or [])


_BOND_TARGET_LABELS = {
    'all':'全体', 'female':'女性', 'male':'男性',
    'saber_class':'剑阶', 'archer_class':'弓阶', 'lancer_class':'枪阶', 'rider_class':'骑阶',
    'caster_class':'术阶', 'assassin_class':'杀阶', 'berserker_class':'狂阶',
}


def _with_bond_source(equip, slot, key, limit_break):
    """Keep the wearer on this copy only. Owned and borrowed copies can share an ID."""
    bond = equip['bond']
    # The description may quote a different (e.g. owned, MLB) amount. Use only its target.
    target = str(bond.get('effect_desc') or '').partition('+')[0].strip()
    source = {
        'slot':slot, 'equipKey':key, 'equipId':int(equip['id']), 'name':equip.get('name'),
        'support':equip.get('_bond_support') is True,
        'limitBreak':limit_break if _requires_mlb(equip) else None,
        'targetLabel':_BOND_TARGET_LABELS.get(bond.get('target'), target or '符合条件的从者'),
    }
    return {**equip, '_bond_source':source}


def _bond_breakdown(servants, equips, bond_base, front_supports, *, front_bonus=True):
    """Explain only the two displayed teams, using the planner's adjusted effects and rounding."""
    effects = sorted(matcher._unique_family_equips(equips),
                     key=lambda e: (e['_bond_source']['slot'], e['_bond_source']['equipKey']))
    rows = []
    for servant in sorted(servants, key=lambda s: s['slot']):
        bonuses = []
        for equip in effects:
            percent = matcher._best_percent(equip, servant)
            flat = matcher._flat_bonus(equip)
            if not (percent or flat):
                continue
            conditional = bool(percent) and not matcher.target_matches(
                equip['bond'].get('target'), (servant.get('bond') or {}).get('tags') or [])
            bonuses.append({**equip['_bond_source'], 'percent':percent, 'flat':flat, 'conditional':conditional})
        base = matcher._base_points(bond_base, servant, front_supports) if front_bonus else bond_base
        percent = sum(b['percent'] for b in bonuses)
        flat = math.floor(sum(b['flat'] for b in bonuses))
        total = matcher._bond_points(base, percent, flat)
        rows.append({
            'slot':servant['slot'], 'servantId':int(servant['id']),
            'frontPercent':matcher.front_bond_percent(servant) if front_bonus else 0, 'basePoints':base,
            'percent':percent, 'percentPoints':total - base - flat, 'flatPoints':flat,
            'total':total, 'bonuses':bonuses,
        })
    return rows


class BondPlanner:
    def __init__(self, project_root, catalog=None, *, use_inventory=True):
        self.root = Path(project_root).resolve()
        if catalog is None:
            from .catalog import build_catalog, build_initial_catalog
            catalog = (build_catalog(self.root) if use_inventory else
                       build_initial_catalog(self.root, include_inventory=False))
        self.catalog = catalog
        self.public = {s['id']:s for s in catalog.get('servants', [])}
        self.canonical = {int(alias):s['id'] for s in self.public.values()
                          for alias in [s['id'], *(s.get('aliases') or [])] if _id(alias)}
        try:
            costs = _json(self.root, 'agent/custom/bond_completion_costs.json')
            if not isinstance(costs, dict): raise ValueError('COST索引无效')
            self.servants = self._database('servant', costs.get('servants') or {})
            self.equips = self._database('equip', costs.get('equips') or {})
        except (OSError, ValueError, UnicodeError, EditorError) as error:
            raise EditorError('bond_data_missing', f'羁绊规划资料不可用：{error}', 503) from error
        inventory = (read_inventory(self.root) if use_inventory else
                     {key: ({"available": False}, {}) for key in ("servants", "equips")})
        self.servant_status, self.owned_servants = inventory['servants']
        self.equip_status, self.owned_equips = inventory['equips']
        # The UI has additional atlas thumbnails which the recognition catalog
        # may not yet know. Keep their known COST without inventing bond effects.
        public_equips = {e['id']:e for e in catalog.get('equips',[])}
        for key,cost in (costs.get('equips') or {}).items():
            eid = _id(key)
            if eid and eid not in self.equips and type(cost) is int and 0 <= cost <= 100:
                self.equips[eid] = {'id':str(eid),'cost':cost,'name':public_equips.get(eid,{}).get('name',f'#{eid}'),
                                    'bond':{'bonus_type':'none','bonus':0},'_bond_unknown':True}

    def _database(self, kind, costs):
        document = _json(self.root, f'agent/custom/{kind}_list.json')
        rows = document.get(kind + 's') if isinstance(document, dict) else None
        if not isinstance(rows, list):
            raise ValueError(f'{kind}目录无效')
        result = {}
        for row in rows:
            identity = _id(row.get('id')) if isinstance(row, dict) else None
            cost = costs.get(str(identity))
            if identity and type(cost) is int and 0 <= cost <= 100:
                result[identity] = {**copy.deepcopy(row), 'id':str(identity), 'cost':cost}
        return result

    def settings(self):
        return {'defaults':copy.deepcopy(DEFAULT_OPTIONS),
                'inventory':{'servants':self.servant_status, 'equips':self.equip_status},
                'method':'按补位优先级选择从者与礼装，按普通羁绊公式估算'}

    def _max_bond_servants(self):
        at_limit, below_limit = set(), set()
        for sid, row in self.owned_servants.items():
            progress = _bond_progress(row)
            if progress is None:
                continue
            level, limit = progress
            ids = at_limit if level == limit else below_limit
            ids.add(self.canonical.get(sid, sid))
        # Conflicting records for one identity cannot establish that it is full.
        return at_limit - below_limit

    def _templates(self, item, kind):
        images = [name for name in item.get('images') or [] if isinstance(name, str) and Path(name).name == name]
        roots = [self.root / 'assets/resource/base/image', self.root / 'resource/base/image']
        folders = [('servant_face', 'ServantFaces')] if kind == 'servant' else [('EquipFaces/list',), ('EquipFaces/team',)]
        if not images:
            return False
        for alternatives in folders:
            if any(within(base / folder / name, self.root).is_file()
                   for base in roots for folder in alternatives for name in images):
                continue
            # Only the declared canonical appearance can use a manifest's ID
            # mapping; a custom variant must not silently become another image.
            canonical = f"f_{item.get('id')}0.png"
            purpose = alternatives[0].rsplit('/', 1)[-1]
            if (kind != 'equip' or canonical not in images
                    or resolve_external_image(self.root, item.get('id'), purpose) is None):
                return False
        return True

    def _mash_form(self, sid, member=None, *, slot=None, default=False, allow_unknown=False):
        """Project retained COST facts only; the exported member remains untouched."""
        identity = self.canonical.get(sid, sid)
        if identity != 800100:
            return None
        public = self.public.get(identity, {})
        forms = public.get('forms')
        if not isinstance(forms, list) or not forms:
            if allow_unknown:
                return None  # The user-supplied actual team COST already covers it.
            raise EditorError('bond_form_data_missing', '玛修的形态资料尚未加载，无法准确计算COST。请点击页面底部“停止服务”，重新启动编队与战斗编辑器后再试。')
        if default:
            choices = [form for form in forms if isinstance(form, dict) and form.get('key') == public.get('defaultFormKey')]
        else:
            # Chaldea defaults omitted or null limitCount to ascension four.
            limit = (member or {}).get('limitCount')
            if limit is None:
                limit = 4
            choices = [form for form in forms if isinstance(form, dict) and type(limit) is int
                       and limit in (form.get('limitCounts') or [])]
        if not choices:
            if allow_unknown:
                return None
            position = f'第{slot+1}槽' if slot is not None else ''
            raise EditorError('bond_mash_form_unknown', f'{position}玛修的形态无法确认，无法准确计算COST。请在该槽的编队属性中点击“切换马修形态”，选择形态后再执行“自动羁绊最大化”。')
        form = next((item for item in choices if item.get('defaultForLimit') is True), choices[0])
        if (type(form.get('cost')) is not int or not 0 <= form['cost'] <= 100
                or type(form.get('rarity')) is not int or not 0 <= form['rarity'] <= 5):
            raise EditorError('bond_form_data_missing', '玛修的形态COST资料不完整，无法继续羁绊规划。请更新编队编辑器后重试。')
        return form

    def _equip(self, eid, slot, limit_break, warnings, *, free=False, support=False):
        raw = self.equips.get(eid)
        if raw is None:
            if not free:
                raise EditorError('bond_cost_unknown', f'槽位{slot+1}礼装#{eid}缺少COST资料')
            # Support and Grand extra slots are free even without a catalog entry.
            raw = {'id':str(eid), 'cost':0, 'bond':{'bonus_type':'none','bonus':0}, '_bond_unknown':True}
        item = matcher.bond_equip_effects(raw, limit_break=limit_break, support=support)
        if free: item['cost'] = 0
        if item.get('_bond_unknown'):
            cost_note = '该助战不计COST' if support else '该冠位额外礼装不计COST' if free else '计入COST'
            warnings.append(f'槽位{slot+1}礼装#{eid}缺少常驻羁绊公式，{cost_note}，羁绊按零加成估算。')
        if matcher.equip_is_permanent_bond(raw) and _requires_mlb(raw) and not limit_break:
            warnings.append(f'槽位{slot+1}礼装未要求满破，按未满破/已知保守效果估算。')
        return item

    def _equipped(self, member, slot, support, warnings):
        grand = bool(member.get('grandSvt'))
        board = member.get('classBoardData')
        np50 = isinstance(board, dict) and board.get('grandBondEquipSkillChange') is True
        keys = ('equip1','equip2','equip3') if grand else ('equip1',)
        for key in keys:
            stored, eid, limit_break = _first_equip(member, key)
            existing = (self._equip(eid, slot, limit_break, warnings, free=support or key != 'equip1', support=support)
                        if eid and (key != 'equip2' or not np50) else None)
            contributes = existing is not None and matcher.equip_is_permanent_bond(existing)
            if contributes:
                existing = _with_bond_source(existing, slot, key, limit_break)
            yield key, stored, eid, existing, contributes

    def optimize(self, data, supplied=None):
        if not isinstance(supplied, dict) or set(supplied) - set(DEFAULT_OPTIONS):
            raise EditorError('bond_option_invalid', '羁绊选项格式无效')
        options = copy.deepcopy(DEFAULT_OPTIONS) | supplied
        for key, label, low, high in (('costLimit','队伍COST上限',1,300), ('bondBase','基础羁绊',1,1000000), ('preferredRarity','优先星级',0,5)):
            _integer(options[key], label, low, high)
        for key in ('ownedServantsOnly','ownedEquipsOnly','modifyEquips','confirmedMlbOnly','preferOwnerBond'):
            if type(options[key]) is not bool:
                raise EditorError('bond_option_invalid', f'{key}必须是开关值')
        prefer_full_equips = options['preferFullEquips']
        if type(prefer_full_equips) is not bool:
            raise EditorError('bond_option_invalid', '无法读取“优先铺满礼装”的勾选状态，请重新打开“自动羁绊最大化”后重试。')
        exclude_max_bond = options['excludeMaxBondServants']
        if type(exclude_max_bond) is not bool:
            raise EditorError('bond_option_invalid', '无法读取“排除已达羁绊上限的从者”的勾选状态，请重新打开“自动羁绊最大化”后重试。')
        reserved = options['reservedSupportSlot']
        if reserved is not None:
            _integer(reserved, '预留助战槽位', 0, 5)
        if options['currentCost'] is not None:
            _integer(options['currentCost'], '已有编队实际COST', 0, 1000)
        excluded = options['excludeServantIds']
        if not isinstance(excluded, list) or len(excluded) > 1000 or any(type(i) is not int or i <= 0 for i in excluded):
            raise EditorError('bond_option_invalid', '排除从者需要有效的ID列表')
        allowed_classes = options['allowedClassKeys']
        known_classes = {s.get('classKey') for s in self.public.values()} - {None, '', 'unknown'}
        if not isinstance(allowed_classes, list) or any(
            not isinstance(key, str) or key not in known_classes for key in allowed_classes
        ):
            raise EditorError('bond_option_invalid', '“允许出战的职阶”含有无法使用的选项，无法按职阶补齐队伍。请重新打开“自动羁绊最大化”并选择职阶后重试。')
        allowed_classes = set(allowed_classes)
        if options['ownedServantsOnly'] and not self.servant_status['available']:
            raise EditorError('bond_inventory_unavailable', '本地从者库不可用，请先构建库存或明确选择全部图鉴')
        if options['ownedEquipsOnly'] and not self.equip_status['available']:
            raise EditorError('bond_inventory_unavailable', '本地礼装库不可用，请先构建库存或明确选择全部图鉴')
        before = copy.deepcopy(data)
        result = copy.deepcopy(data)
        roster, supports = _read_roster(result)
        excluded_bond_slots = _excluded_bond_slots(options['excludeBondSlots'], roster, supports)
        if supports:
            reserved = supports[0]
        elif reserved is None:
            reserved = next((i for i in range(5,-1,-1) if not roster[i] or not roster[i].get('svtId')), None)
        if reserved is None or (not supports and roster[reserved] and roster[reserved].get('svtId')):
            raise EditorError('bond_support_required', '请先保留一个空位或指定助战；最多规划五名自有从者')
        front_supports = int(bool(supports) and supports[0] < 3)
        warnings = ['按工程当前算法进行有界优化，羁绊结果为估算。活动加成未计入。']
        if not supports:
            support_hint = '请选择符合“允许出战的职阶”的助战。' if allowed_classes else ''
            warnings.append(f'第{reserved+1}槽保持空位，供后续手动选择助战。{support_hint}')
        if allowed_classes:
            conflicts = []
            for slot, member in enumerate(roster):
                if member is None:
                    continue
                sid = _id(member.get('svtId'))
                if sid is None:
                    warnings.append(f'第{slot+1}槽的助战尚未指定从者，借用时请选择符合“允许出战的职阶”的助战。')
                    continue
                servant = self.public.get(self.canonical.get(sid, sid), {})
                class_key = servant.get('classKey')
                name = servant.get('name') or f'从者#{sid}'
                if class_key not in known_classes:
                    raise EditorError('bond_class_unknown', f'无法确认第{slot+1}槽{name}的职阶。请先在编队中重新选择该槽的从者或助战，再执行“自动羁绊最大化”。')
                if class_key not in allowed_classes:
                    conflicts.append(f'第{slot+1}槽{name}（{servant.get("className") or class_key}）')
            if conflicts:
                raise EditorError('bond_class_conflict', f'{"、".join(conflicts)}超出允许出战的职阶。请先在编队中调整对应槽位，或在“允许出战的职阶”中补选该职阶后重试。')
        if not options['ownedServantsOnly'] or not options['ownedEquipsOnly']:
            warnings.append('本次包含全图鉴候选，请核对实际持有。')
        for name,status in (('从者',self.servant_status), ('礼装',self.equip_status)):
            if status.get('available') and status.get('catalogComplete') is False:
                if status.get('source') == 'capture':
                    warnings.append('抓包中的部分卡片未纳入库存，可能包括强化素材或当前图鉴未收录的卡片。请在游戏中核对需要使用的从者和礼装。')
                else:
                    warnings.append(f'本地{name}库可能遗漏缺模板对象，优化范围限于已记录持有。')
        has_grand = any(m and m.get('grandSvt') for i,m in enumerate(roster) if i != reserved)
        if has_grand:
            warnings.append('已保留冠位从者及三种礼装。COST 只计入自有从者与普通礼装。')
        elif options['currentCost'] is not None:
            raise EditorError('bond_option_invalid', '普通编队自动计算COST，不使用冠位实际COST覆盖')

        recipients, fixed, original_equips, equip_slots = [], [], [], []
        locked_equip_ids = set()
        baseline_coverage, locked_coverage = set(), set()
        current_cost = 0
        used_ids = set()
        changes = []
        personal_cards = {}
        if options['preferOwnerBond']:
            for item in self.catalog.get('equips', ()):
                owner = (item.get('filters') or {}).get('bondOwner')
                if owner is not None:
                    personal_cards[item['id']] = self.canonical.get(owner, owner)
        owned_personal = {owner: eid for eid, owner in personal_cards.items() if eid in self.owned_equips}
        grand_bond_assignments = []
        def identity(sid): return self.canonical.get(sid, sid)
        def servant(sid, slot):
            record = self.servants.get(sid) or self.servants.get(identity(sid))
            if record is None:
                raise EditorError('bond_cost_unknown', f'槽位{slot+1}从者#{sid}缺少COST资料')
            form = self._mash_form(sid, roster[slot], slot=slot, allow_unknown=has_grand and options['currentCost'] is not None)
            return {**record, **({'cost':form['cost'], 'rarity':form['rarity']} if form else {}), 'slot':slot}
        for slot, member in enumerate(roster):
            support = bool(supports) and slot == reserved
            if not member or (not support and (slot == reserved or not member.get('svtId'))):
                continue
            if not support:
                sid = _id(member.get('svtId'))
                if identity(sid) in used_ids:
                    raise EditorError('bond_duplicate_servant', '已有编队包含重复自有从者，请先检查成员类型')
                used_ids.add(identity(sid))
                row = servant(sid,slot)
                current_cost += row['cost']
                # An excluded wearer still occupies a slot, uses COST and supplies CE effects.
                if slot not in excluded_bond_slots:
                    recipients.append(row)
                    if row.get('bond', {}).get('tags_by_ascension') or row.get('bond', {}).get('tags_by_costume'):
                        warnings.append('存在灵基/灵衣条件，沿用工程最高可能匹配加成；请核对实际形态。')
            grand = bool(member.get('grandSvt'))
            board = member.get('classBoardData')
            np50 = isinstance(board, dict) and board.get('grandBondEquipSkillChange') is True
            if owned_personal and grand and not support and not np50 and not _first_equip(member, 'equip2')[1]:
                eid = owned_personal.get(identity(sid))
                if eid is not None:
                    grand_bond_assignments.append((slot, eid))
            locked = grand or not options['modifyEquips']
            for key, stored, eid, existing, contributes in self._equipped(member, slot, support, warnings):
                if contributes:
                    original_equips.append(existing)
                if support:
                    if contributes:
                        fixed.append(existing)
                    if stored.get('candidates'):
                        warnings.append('助战的同槽多候选按首选礼装估算，实际借到其他候选时收益可能不同。')
                    continue
                if existing:
                    current_cost += existing['cost']
                if eid and key == 'equip1':
                    coverage_key = matcher.bond_equip_family(existing) or slot
                    baseline_coverage.add(coverage_key)
                    if locked:
                        locked_coverage.add(coverage_key)
                if locked and eid:
                    locked_equip_ids.add(eid)
                    if contributes: fixed.append(existing)
                elif not grand:
                    equip_slots.append(slot)
        if len(used_ids) > 5:
            raise EditorError('bond_team_invalid', '最多规划五名自有从者')
        fixed_families = [family for row in fixed if not row.get('_bond_support')
                          and (family := matcher.bond_equip_family(row))]
        if len(set(fixed_families)) < len(fixed_families):
            warnings.append('已保留的编队有同系列英灵肖像或英灵逢魔，羁绊各只计一张。普通槽已有重复时，可勾选“允许更换已有普通礼装”后重新规划。')
        if options['currentCost'] is not None:
            current_cost = options['currentCost']
        baseline_cost = current_cost
        before_rows = _bond_breakdown(recipients, original_equips, options['bondBase'], front_supports)
        baseline_score = sum(row['total'] for row in before_rows)
        for slot, eid in grand_bond_assignments:
            inventory = self.owned_equips[eid]
            mlb = inventory.get('limit_break_known') is True and inventory.get('limit_break') is True
            member = roster[slot]
            member['equip2'] = {**(member.get('equip2') or {}), 'id':eid}
            if inventory.get('limit_break_known') is True:
                member['equip2']['limitBreak'] = mlb
            existing = self._equip(eid, slot, mlb, warnings, free=True)
            if matcher.equip_is_permanent_bond(existing):
                fixed.append(_with_bond_source(existing, slot, 'equip2', mlb))

        # Releasing an ordinary editable CE also clears legacy CE aliases. Other
        # member properties and the complete action tree remain untouched.
        equip_extras = {}
        for slot in equip_slots:
            member = roster[slot]
            stored, eid, _ = _first_equip(member, 'equip1')
            equip_extras[slot] = {key:value for key,value in stored.items()
                                  if key not in ('id','lv','limitBreak')}
            if eid:
                current_cost -= self.equips[eid]['cost']
                for key in ('equip1','ceId','ceLimitBreak','ceLv'): member.pop(key,None)
                if equip_extras[slot]: member['equip1'] = copy.deepcopy(equip_extras[slot])
        if current_cost < 0:
            raise EditorError('bond_cost_invalid', '填写的实际COST小于可释放礼装COST，请检查')
        if current_cost > options['costLimit']:
            raise EditorError('bond_cost_exceeded', f'保留编队COST为{current_cost}，已超过上限{options["costLimit"]}，无法继续补齐。请减少已选从者或礼装的COST，或提高弹窗内“队伍COST上限”后重试。')

        equip_candidates = [item for eid,item in sorted(self.equips.items())
                            if eid not in locked_equip_ids and eid not in personal_cards
                            and matcher.equip_is_permanent_bond(item) and self._templates(item,'equip')
                            and (not options['ownedEquipsOnly'] or eid in self.owned_equips)
                            and (not options['confirmedMlbOnly'] or not _requires_mlb(item)
                                 or (self.owned_equips.get(eid,{}).get('limit_break_known') is True
                                     and self.owned_equips[eid].get('limit_break') is True))]
        if not equip_candidates:
            warnings.append('当前范围没有可用的常驻羁绊礼装候选；若库存已过时，请重新构建或明确取消仅持有限制；礼装仍限工程可识别范围。')
        if any(_requires_mlb(e) for e in equip_candidates):
            warnings.append('新增羁绊礼装按满破效果规划，并写入满破要求；库存未知满破状态时需在游戏中确认。')
        fill_slots = [i for i,m in enumerate(roster) if i != reserved and (not m or not m.get('svtId'))]
        owned_ids = {identity(sid) for sid in self.owned_servants}
        excluded_ids = {identity(sid) for sid in excluded}
        candidates_by_id = {sid:s for sid,s in self.servants.items() if sid in self.public and s.get('bond')
                            and (not allowed_classes or self.public[sid].get('classKey') in allowed_classes)
                            and self._templates(s,'servant')
                            and (not options['ownedServantsOnly'] or sid in owned_ids)
                            and sid not in excluded_ids}
        if exclude_max_bond:
            max_bond_ids = self._max_bond_servants()
            removed = candidates_by_id.keys() & max_bond_ids
            if fill_slots and (filtered_count := len(removed - used_ids)):
                warnings.append(f'按本地从者库记录跳过了{filtered_count}名已达羁绊上限的补位候选。需要使用这些从者时，可取消“排除已达羁绊上限的从者”后重试。')
            capped_slots = [f'{row["slot"]+1}号位' for row in recipients if identity(int(row['id'])) in max_bond_ids]
            if capped_slots:
                warnings.append(f'{"、".join(capped_slots)}的从者已达羁绊上限，本次仍计入预估羁绊。若要保留从者但不计算其收益，请在“本次不计羁绊的号位”中勾选对应号位后重新规划。')
            for sid in removed:
                del candidates_by_id[sid]
        # A newly filled Mash uses one explicit, coherent first-part build, never
        # the recognition database's canonical three-star / latest-skill mixture.
        candidates = [{**row, 'cost':form['cost'], 'rarity':form['rarity'], '_editorForm':form}
                      if (form := self._mash_form(int(row['id']), default=True)) else row for row in candidates_by_id.values()]
        candidates.sort(key=lambda row: str(row['id']))
        chosen_by_slot = {}
        if prefer_full_equips:
            eligible = [row for row in candidates if identity(int(row['id'])) not in used_ids]
            selected, plan = matcher.optimize_formation(
                recipients, fixed, equip_candidates, len(equip_slots), options['costLimit'] - current_cost,
                options['bondBase'], options['preferredRarity'], [(slot, eligible, None) for slot in fill_slots],
                front_supports=front_supports)
            chosen_by_slot = {row['slot']: row for row in selected}
        added = 0
        for slot in fill_slots:
            budget = options['costLimit'] - current_cost
            if prefer_full_equips:
                chosen = chosen_by_slot.get(slot)
            else:
                chosen = None
                eligible = [row for row in candidates if identity(int(row['id'])) not in used_ids]
                for rarity in matcher.rarity_order(options['preferredRarity']):
                    # COST 和效果等价时只对稳定 ID 排序下的代表做礼装搜索。
                    groups = {}
                    for row in eligible:
                        if row.get('rarity') != rarity or row['cost'] > budget:
                            continue
                        key = (row['cost'], tuple(matcher._best_percent(e,row) for e in [*fixed,*equip_candidates]))
                        groups.setdefault(key,{**row,'slot':slot})
                    ranked = matcher.rank_servants(list(groups.values()), recipients, fixed, equip_candidates,
                                                   len(equip_slots)+1, budget, options['bondBase'],
                                                   front_supports=front_supports)
                    if ranked:
                        chosen = ranked[0]['servant']
                        break
            if chosen is None: continue
            sid = int(chosen['id'])
            member = copy.deepcopy(roster[slot] or {})
            member.update({'svtId':sid,'supportType':'none','appendLvs':[0,0,0,0,0]})
            # BBC 转换器会将缺失的技能等级补成全满，0 表示不要求。
            member.setdefault('skillLvs', [0, 0, 0])
            if chosen.get('_editorForm'):
                form = chosen['_editorForm']
                member.update({'limitCount':form['limitCount'], 'skillIds':list(form['skillIds']), 'tdId':form['tdId']})
            roster[slot] = member
            recipients.append(chosen)
            used_ids.add(identity(sid))
            current_cost += chosen['cost']
            equip_slots.append(slot)
            added += 1
        if not prefer_full_equips:
            plan = matcher.optimize_equips(recipients, fixed, equip_candidates, len(equip_slots),
                                           options['costLimit']-current_cost, options['bondBase'],
                                           front_supports=front_supports)
        planned_equips = list(fixed)
        for slot,row in zip(equip_slots,plan.equips):
            limit_break = _requires_mlb(row)
            roster[slot]['equip1'] = {**equip_extras.get(slot,{}),'id':int(row['id']), 'limitBreak':limit_break}
            planned_equips.append(_with_bond_source(row, slot, 'equip1', limit_break))
        current_cost += plan.cost
        coverage_delta = len(locked_coverage) + len(plan.equips) - len(baseline_coverage) if prefer_full_equips else 0
        if excluded_bond_slots and not recipients:
            # An empty scoring set gives no reason to strip editable CEs or fill Grand slots.
            if baseline_cost > options['costLimit']:
                raise EditorError('bond_cost_exceeded', f'当前编队 COST 为{baseline_cost}，已超过上限{options["costLimit"]}，且没有可计算羁绊的从者。请调整“本次不计羁绊的号位”或提高“队伍COST上限”后重试。')
            result, current_cost, after_rows = before, baseline_cost, before_rows
            warnings.append('本次没有计入羁绊的自有从者，已保留原编队和礼装。可在“本次不计羁绊的号位”中取消部分勾选后重新规划。')
        elif (plan.score, coverage_delta) < (baseline_score, 0) and baseline_cost <= options['costLimit']:
            result = before
            current_cost, added = baseline_cost, 0
            after_rows = before_rows
            if coverage_delta < 0 and plan.score == baseline_score:
                warnings.append('保留原编队，以免减少已配礼装的槽位。')
            else:
                warnings.append('未得到更高的估算收益，已保留原编队。')
        else:
            after_rows = _bond_breakdown(recipients, planned_equips, options['bondBase'], front_supports)
            for slot,member in enumerate(roster):
                if slot == reserved: continue
                original = (before['team'].get('onFieldSvts' if slot < 3 else 'backupSvts') or [])[slot%3:slot%3+1]
                original_member = original[0] if original else None
                if member != (None if is_empty_member(original_member) else original_member):
                    key = 'onFieldSvts' if slot < 3 else 'backupSvts'
                    result['team'].setdefault(key,[])
                    if result['team'][key] is None: result['team'][key] = []
                    while len(result['team'][key]) <= slot%3: result['team'][key].append(None)
                    result['team'][key][slot%3] = member
                    changes.append({'slot':slot,'servantId':member.get('svtId') if member else None,
                                    'name':self.public.get(identity(member.get('svtId')),{}).get('name') if member else None})
        final_roster = [*((result['team'].get('onFieldSvts') or [])+[None]*3)[:3],
                        *((result['team'].get('backupSvts') or [])+[None]*3)[:3]]
        remaining_slots = sum(not m or not m.get('svtId') for i,m in enumerate(final_roster) if i != reserved)
        if remaining_slots:
            if allowed_classes:
                warnings.append(f'仍有{remaining_slots}个可补槽位。可检查“允许出战的职阶”、持有范围、排除设置和“队伍COST上限”后重试。')
            else:
                warnings.append(f'仍有{remaining_slots}个可补槽位，当前COST或候选范围内未找到合适从者。')
        if not changes: warnings.append('当前条件下没有需要应用的编队变更。')
        score = sum(row['total'] for row in after_rows)
        return {'data':result,'summary':{'beforeCost':baseline_cost,'afterCost':current_cost,'costLimit':options['costLimit'],
                'beforeBond':baseline_score,'afterBond':score,'gain':score-baseline_score,'addedServants':added,
                'changedSlots':len(changes),'reservedSupportSlot':reserved,
                'candidateServants':len(candidates),'candidateEquips':len(equip_candidates),
                'method':'总羁绊优先、同分铺满与有界束搜索' if prefer_full_equips else '星级优先与有界束搜索'},
                'breakdown':{'bondBase':options['bondBase'], 'frontSupportPercent':matcher.FRONT_SUPPORT_PERCENT * front_supports,
                             **({'excludeBondSlots':sorted(excluded_bond_slots)} if excluded_bond_slots else {}),
                             'before':before_rows, 'after':after_rows},
                'changes':changes,'warnings':list(dict.fromkeys(warnings))}

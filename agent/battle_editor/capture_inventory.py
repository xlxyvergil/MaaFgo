"""Project an FGO login response onto the editor's local inventory format."""
from __future__ import annotations

import base64
from collections import defaultdict
from datetime import datetime, timezone
import gzip
from io import BytesIO
import json
from urllib.parse import unquote_to_bytes
import zlib

from .storage import EditorError

MAX_CAPTURE_BYTES = 64 * 1024 * 1024
MASH_ID = 800100
_WITHDRAWN_FROM_EVENT = 4


def _integer(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and 0 < len(value) <= 19 and value.isascii():
        if value.removeprefix('-').isdecimal():
            return int(value)
    return None


def _snapshot_table(replaced, name, key):
    rows = replaced.get(name)
    if not isinstance(rows, list):
        raise EditorError(
            'capture_inventory_incomplete',
            '抓包缺少完整的手持卡片或羁绊资料，无法更新个人库存。请重新导出登录成功后的完整 toplogin 响应正文，再导入。',
        )
    result = {}
    for row in rows:
        identity = _integer(row.get(key)) if isinstance(row, dict) else None
        if identity is None or identity <= 0 or identity in result:
            raise EditorError(
                'capture_inventory_invalid',
                '抓包中的卡片或羁绊记录不完整或重复，无法建立可靠的个人库存。请重新抓取并导入完整的 toplogin 响应正文。',
            )
        result[identity] = row
    return result


def _region(replaced):
    # Only project the region. The friend code and account metadata are not retained.
    if 'globalUser' in replaced:
        return None
    player = replaced.get('userGame')
    if not isinstance(player, list) or not player or not isinstance(player[0], dict):
        return None
    if _integer(player[0].get('rkchannel')) == 1000:
        return None
    code = player[0].get('friendCode')
    if _integer(code) is None:
        return None
    return 'CN' if len(str(code)) >= 12 else 'JP'


def _capture_time(cache):
    seconds = _integer(cache.get('serverTime'))
    if seconds is None or seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec='seconds')
    except (OSError, OverflowError, ValueError):
        return None


def _item_fields(identity, record):
    return {'id': identity, 'name': record.get('name', ''), 'collection_no': record.get('collectionNo'),
            'rarity': record.get('rarity')}


def _bond(identity, held_ids, collection):
    level = None
    # The album keys bond by servant identity, not by the instance ID of a held card.
    # Some forms share a canonical catalog entry. Prefer that entry, then held aliases.
    for source_id in (identity, *sorted(held_ids - {identity})):
        entry = collection.get(source_id, {})
        rank = _integer(entry.get('friendshipRank'))
        if rank is None or rank < 0:
            continue
        if level is None:
            level = rank
        unlocks = _integer(entry.get('friendshipExceedCount'))
        if unlocks is not None and unlocks >= 0:
            # Chaldea's UserServantCollectionEntity.maxFriendshipRank starts Mash at 5.
            limit = (5 if identity == MASH_ID else 10) + unlocks
            if rank <= limit:
                return rank, limit
    return (0 if level is None else level), None


def _load_capture_json(raw: bytes):
    # Some capture tools save the original gzip response body with a .txt suffix.
    if raw.startswith(b'\x1f\x8b'):
        try:
            with gzip.GzipFile(fileobj=BytesIO(raw), mode='rb') as stream:
                raw = stream.read(MAX_CAPTURE_BYTES + 1)
        except (gzip.BadGzipFile, EOFError, zlib.error):
            raise EditorError('capture_inventory_invalid_gzip',
                              '抓包的 Gzip 数据损坏或不完整，无法解压。请重新导出完整的登录响应正文，再点击“导入抓包文件”。') from None
        if len(raw) > MAX_CAPTURE_BYTES:
            raise EditorError('capture_inventory_too_large',
                              '抓包解压后超过 64 MiB，无法导入。请只导出单次登录的 toplogin 响应正文后重试。', 413)
    text = raw.decode('utf-8-sig')
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Some toplogin exports wrap the JSON in percent-escaped standard Base64.
        encoded = unquote_to_bytes(text.strip(' \t\r\n'))
        decoded = base64.b64decode(encoded, validate=True)
        return json.loads(decoded.decode('utf-8-sig'))


def parse_capture_inventory(raw: bytes, catalog: dict) -> dict:
    """Read full login JSON without persisting or returning account/session data."""
    if len(raw) > MAX_CAPTURE_BYTES:
        raise EditorError('capture_inventory_too_large', '抓包文件超过 64 MiB，无法导入。请只导出单次登录的 toplogin 响应正文后重试。', 413)
    try:
        document = _load_capture_json(raw)
    except (ValueError, RecursionError):
        raise EditorError('capture_inventory_not_json', '无法读取抓包 JSON。请选择登录成功后导出的 toplogin 响应正文（JSON 或 TXT），不要选择请求正文或抓包日志。') from None
    responses = document.get('response') if isinstance(document, dict) else None
    if not isinstance(responses, list) or not any(
        isinstance(row, dict) and row.get('nid') == 'login' and _integer(row.get('resCode')) == 0
        for row in responses
    ):
        raise EditorError('capture_inventory_not_login', '抓包没有成功登录的响应。请在游戏登录成功后重新导出 toplogin 响应正文，再导入。')
    cache = document.get('cache')
    replaced = cache.get('replaced') if isinstance(cache, dict) else None
    if not isinstance(replaced, dict):
        replaced = {}
    # The login response applies replacements after deletions and updates.
    # A fully replaced table is authoritative, and deltas alone cannot build a library.
    held = _snapshot_table(replaced, 'userSvt', 'id')
    collection = _snapshot_table(replaced, 'userSvtCollection', 'svtId')

    servants_by_id = {row['id']: row for row in catalog['servants']}
    aliases = {alias: row['id'] for row in catalog['servants'] for alias in row.get('aliases', [])}
    equips_by_id = {row['id']: row for row in catalog['equips']}
    servants = defaultdict(list)
    equips = defaultdict(list)
    unmatched_count = 0
    for card in held.values():
        raw_id = _integer(card.get('svtId'))
        if raw_id is None or raw_id <= 0:
            raise EditorError('capture_inventory_invalid', '抓包中有手持卡片缺少编号，无法建立可靠的个人库存。请重新抓取并导入完整的 toplogin 响应正文。')
        servant_id = aliases.get(raw_id, raw_id)
        if servant_id in servants_by_id:
            if not ((_integer(card.get('status')) or 0) & _WITHDRAWN_FROM_EVENT):
                servants[servant_id].append(raw_id)
        elif raw_id in equips_by_id:
            upgrades = _integer(card.get('limitCount'))
            equips[raw_id].append(upgrades == 4 if upgrades in range(5) else None)
        else:
            # The mixed table also includes EXP cards, Fous and other materials.
            unmatched_count += 1
    if held and unmatched_count == len(held):
        raise EditorError(
            'capture_inventory_no_matches',
            '抓包中的卡片均无法与当前图鉴匹配，未能建立个人库存。请确认文件来自当前国服或日服账号的完整登录抓包，更新 MaaFGO 后再试。',
        )

    servant_inventory = []
    for identity, cards in sorted(servants.items()):
        record = servants_by_id[identity]
        level, limit = _bond(identity, set(cards), collection)
        servant_inventory.append({**_item_fields(identity, record), 'class': record.get('classKey', ''),
                                  'bond_level': level, 'bond_limit': limit, 'copies': len(cards)})

    equip_inventory = []
    for identity, cards in sorted(equips.items()):
        mlb = True if True in cards else (None if None in cards else False)
        equip_inventory.append({**_item_fields(identity, equips_by_id[identity]),
                                 'copies': len(cards), 'limit_break': mlb, 'limit_break_known': mlb is not None})
    return {'region': _region(replaced), 'captured_at': _capture_time(cache), 'servants': servant_inventory,
            'equips': equip_inventory, 'unmatched_card_count': unmatched_count, 'catalog_complete': unmatched_count == 0}

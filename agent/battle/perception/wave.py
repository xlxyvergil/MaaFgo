"""额外回合专用的战斗轮次识别。"""

import re
import unicodedata


def read_battle_wave(context, image) -> tuple[int, int] | None:
    """从当前帧的「战斗场次 / BATTLE」读取 (当前轮次, 总轮次)。"""
    if image is None:
        return None
    result = context.run_recognition("战斗_当前轮次", image)
    if not result or not result.hit or not result.best_result:
        return None
    # 只接受完整分数。斜杠误读成 1 时，不能从 113 猜测当前轮次。
    text = unicodedata.normalize("NFKC", result.best_result.text or "").strip()
    match = re.fullmatch(r"([1-9][0-9]?)\s*/\s*([1-9][0-9]?)", text)
    if not match:
        return None
    current, total = map(int, match.groups())
    return (current, total) if current <= total else None

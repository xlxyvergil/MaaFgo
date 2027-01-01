"""PC 主包与礼装扩展共用的羁绊 10 奖励礼装分包规则。"""


def bond_reward_filename(row):
    # 羁绊获得量加成（午餐时光等）与从者羁绊奖励是不同分类。
    if row.get("filter_tag") != "羁绊礼装":
        return None
    eid = str(row["id"])
    filename = f"f_{eid}0.png"
    if not eid.isascii() or not eid.isdecimal() or eid.startswith("0") or row.get("images") != [filename]:
        raise ValueError(f"羁绊礼装 {eid} 无法按单张卡面打包，请核对礼装 ID 和图片清单。")
    return filename

"""Offline plan from explicit, aggregate quantities. No game or browser access."""
import argparse
import json
import math
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, NonNegativeInt, model_validator

RAIDS = json.loads(Path(__file__).with_name("raids.json").read_text(encoding="utf-8"))
EXAMPLES = {
    "入坑": {"禁断书页": {"now": 30}, "万死的毒针": {"now": 40}},
    "中登": {"悠久果实": {"stock": 100, "board": 80, "floor": 50}},
    "老登": {"祸骨": {"training": 600}, "振荡火药": {"training": 400}},
}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Need(Input):
    stock: NonNegativeInt = 0
    floor: NonNegativeInt = 0
    now: NonNegativeInt = 0
    board: NonNegativeInt = 0
    training: NonNegativeInt = 0
    future: NonNegativeInt = 0

    def goals(self):
        immediate = self.floor + self.now
        board = immediate + self.board
        total = board + self.training
        return immediate, board, total, max(board, total - self.future)


class Plan(Input):
    materials: dict[str, Need] = Field(min_length=1)
    runs: PositiveInt = 100
    batch: PositiveInt = 10
    # Only include available bosses. Values are remaining attempts before retirement.
    available: dict[str, PositiveInt] | None = None
    seconds: dict[str, PositiveInt] = Field(default_factory=dict)
    by_hour: bool = False
    weights: list[NonNegativeInt] = Field(
        default_factory=lambda: [50, 15, 20, 10, 5], min_length=5, max_length=5
    )

    @model_validator(mode="after")
    def check(self):
        active = RAIDS if self.available is None else self.available
        if not active or (set(active) | set(self.seconds)) - set(RAIDS):
            raise ValueError("请列出可用柱子，用狂骑术杀弓剑枪伪单字标识")
        if self.by_hour and set(active) - set(self.seconds):
            raise ValueError("比较每小时收益须提供所有可用柱子的实测秒数")
        if sum(self.weights) != 100:
            raise ValueError("五项权重之和须为 100")
        if not all(k.strip() for k in self.materials):
            raise ValueError("素材名不能为空")
        return self


def marginal(need, have, amount):
    immediate, board, total, _ = need.goals()

    def gain(goal):
        return min(amount, max(0, goal - have))

    urgent = gain(immediate)
    shortage = max(0, total - have)
    # These are overlapping preferences, never summed into inventory.
    return (
        gain(total),
        urgent,
        gain(board) - urgent,
        gain(total) * max(0, shortage - need.future) / max(1, shortage),
        gain(total) - gain(board),
    )


def analyze(plan: Plan) -> dict:
    active = plan.available or dict.fromkeys(RAIDS, plan.runs)
    targets = {i: n.goals()[3] for i, n in plan.materials.items()}
    have = {i: float(n.stock) for i, n in plan.materials.items()}
    counts = dict.fromkeys(active, 0)
    routes = {}
    for c in active:
        rates = RAIDS[c]["rates"]
        routes[c] = {i: rates[i] for i in have if i in rates}
    left = plan.runs
    first = []
    changes = []
    while left:
        choices = []
        for c, rates in routes.items():
            useful = max((max(0, targets[i] - have[i]) / v for i, v in rates.items()), default=0)
            h = min(plan.batch, left, active[c] - counts[c], math.ceil(useful))
            if not h:
                continue
            parts = [0.0] * 5
            for i, v in rates.items():
                inc = min(v*h, max(0, targets[i] - have[i]))
                for j, value in enumerate(marginal(plan.materials[i], have[i], inc)):
                    parts[j] += value
            scale = 3600 / plan.seconds[c] if plan.by_hour else 1
            score = sum(w*x for w, x in zip(plan.weights, parts)) * scale / (100*h)
            if score > 0:
                choices.append((score, c, h, parts[0] * scale / h))
        if not choices:
            break
        choices.sort(reverse=True)
        if not first:
            first = [dict(raid=c, runs=h, score=round(s, 4), useful_rate=round(v, 4))
                     for s, c, h, v in choices]
        _, c, h, _ = choices[0]
        counts[c] += h
        left -= h
        for i, v in routes[c].items():
            have[i] += h*v
        if changes and changes[-1]["raid"] == c:
            changes[-1]["runs"] += h
        else:
            changes.append(dict(raid=c, runs=h))
    report = {}
    for i, n in plan.materials.items():
        immediate, board, total, target = n.goals()
        report[i] = {
            "expected_stock": round(have[i], 2),
            "immediate_gap": round(max(0, immediate - have[i]), 2),
            "board_gap_including_floor": round(max(0, board - have[i]), 2),
            "long_gap_after_future": round(max(0, total - have[i] - n.future), 2),
            "missing_now_for_plan": round(max(0, target - have[i]), 2),
            "available_sources": [c for c, r in routes.items() if i in r],
        }
    gross = (plan.runs - left)*40
    copper = sum(RAIDS[c]["copper"]*k for c, k in counts.items())
    return dict(unit="hour" if plan.by_hour else "run", first_batch=first, sequence=changes,
                runs=counts, unallocated=left, gross_ap=gross, expected_copper=round(copper, 1),
                net_ap_if_reused=round(gross - 10*copper, 1), materials=report,
                note="日服120★★★均值估算。按实际掉落和退场情况重算，不保证达标。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--example", choices=EXAMPLES)
    source.add_argument("--input", type=Path)
    args = parser.parse_args()
    spec = (Plan(materials=EXAMPLES[args.example]) if args.example
            else Plan.model_validate_json(args.input.read_text(encoding="utf-8-sig")))
    print(json.dumps(analyze(spec), ensure_ascii=False, indent=2))

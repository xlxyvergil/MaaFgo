"""FGO single-function NP damage ranges.

Formula sources (Atlas Academy's reverse engineering and static tables):
https://apps.atlasacademy.io/fgo-docs/deeper/battle/damage.html
https://apps.atlasacademy.io/fgo-docs/#range-of-randommodifier-in-the-damage-formula
https://api.atlasacademy.io/export/JP/NiceClassRelation.json
https://api.atlasacademy.io/export/JP/NiceClassAttackRate.json
https://api.atlasacademy.io/export/JP/NiceAttributeRelation.json
https://api.atlasacademy.io/export/JP/NiceCard.json
https://api.atlasacademy.io/export/JP/NiceConstant.json

Buffs are already resolved to applicable fractional modifiers (0.30 = 30%).
Pass in the catalog's battleFormula data. Atlas rates are per mille.
The estimator does not simulate enemy HP, multiple damage functions,
buff application, or intermediate 32-bit game rounding.
"""
from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR
from typing import Iterable, TypedDict


_D = Decimal
_NP_COLORS = ("A", "B", "Q")


class BattleFormula(TypedDict):
    classRelation: dict[str, dict[str, int]]
    classAttackRate: dict[str, int]
    attributeRelation: dict[str, dict[str, int]]
    card: dict[str, dict[str, dict[str, int]]]
    constants: dict[str, int]


def _decimal(value):
    return _D(str(value))


def _permille(value: int) -> Decimal:
    return _D(value) / 1000


def _floor(value):
    return int(value.to_integral_value(rounding=ROUND_FLOOR))


@dataclass(frozen=True)
class DamageAttacker:
    attack: int
    class_name: str
    attribute: str
    class_attack_rate: float | None = None


@dataclass(frozen=True)
class DamageTarget:
    class_name: str
    attribute: str
    class_affinity: float | None = None


@dataclass(frozen=True)
class DamageBuffs:
    attack: float = 0
    defence: float = 0
    card: float = 0
    np_damage: float = 0
    power: float = 0
    special_damage: float = 0
    special_defence: float = 0
    super_effective: float = 1
    flat_damage: int = 0


def passive_class_affinities(combat):
    """Atlas class-relation replacements that apply to this attacker's own class."""
    affinity = {}
    for passive in combat["passives"]:
        for effect in passive["effects"]:
            if effect["type"] == "overwriteClassRelation":
                table = effect["relation"].get("atkSide", {}).get(combat["class"], {})
                if any(row["type"] != "overwriteForce" for row in table.values()):
                    return None
                affinity.update({key: row["damageRate"] / 1000 for key, row in table.items()})
    return affinity


def estimate_np_damage(
    attacker: DamageAttacker, target: DamageTarget, multiplier_percent: float, color: str,
    buffs: DamageBuffs = DamageBuffs(), *, formula: BattleFormula,
) -> tuple[int, int]:
    """Return the floored low/high damage for one NP function against one enemy."""
    constants = formula["constants"]
    low, high = np_damage_rolls(attacker, target, multiplier_percent, color, buffs, formula=formula,
                                rolls=(constants["ATTACK_RATE_RANDOM_MIN"], constants["ATTACK_RATE_RANDOM_MAX"] - 1))
    return low, high


def np_damage_rolls(
    attacker: DamageAttacker, target: DamageTarget, multiplier_percent: float, color: str, buffs: DamageBuffs,
    *, formula: BattleFormula, rolls: Iterable[int],
) -> tuple[int, ...]:
    """Evaluate supplied Atlas per-mille rolls, rounding each final hit total down."""
    if attacker.attack < 0 or multiplier_percent < 0 or color not in _NP_COLORS:
        raise ValueError("NP damage needs nonnegative attack and multiplier and color Q, A or B")
    attribute = formula["attributeRelation"].get(attacker.attribute, {}).get(target.attribute)
    if attribute is None:
        raise ValueError("Unknown Atlas attack or target attribute")
    if target.class_affinity is None:
        class_affinity = formula["classRelation"].get(attacker.class_name, {}).get(target.class_name)
        if class_affinity is None:
            raise ValueError("Supply class_affinity for a class outside the bundled chart")
        affinity = _permille(class_affinity)
    else:
        affinity = _decimal(target.class_affinity)
    if attacker.class_attack_rate is None:
        class_rate = formula["classAttackRate"].get(attacker.class_name)
        if class_rate is None:
            raise ValueError("Supply class_attack_rate for an attacker outside the bundled chart")
        rate = _permille(class_rate)
    else:
        rate = _decimal(attacker.class_attack_rate)

    constants = formula["constants"]
    card_rate = _permille(formula["card"][color]["1"]["adjustAtk"])
    # The damage formula floors the power and special-damage buckets at 0.001.
    minimum = _D("0.001")
    base = (
        attacker.attack * _decimal(multiplier_percent) / 100
        * card_rate * max(1 + _decimal(buffs.card), 0)
        * rate * affinity * _permille(attribute) * _permille(constants["ATTACK_RATE"])
        * max(1 + _decimal(buffs.attack) - _decimal(buffs.defence), 0)
        * max(1 - _decimal(buffs.special_defence), 0)
        * max(1 + _decimal(buffs.power) + _decimal(buffs.np_damage), minimum)
        * max(1 + _decimal(buffs.special_damage), minimum)
        * _decimal(buffs.super_effective)
    )
    return tuple(_floor(max(base * _permille(roll) + buffs.flat_damage, 0)) for roll in rolls)

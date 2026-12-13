"""Forms with distinct support-list names but one combat identity."""
from dataclasses import dataclass


@dataclass(frozen=True)
class SupportForm:
    key: str
    label: str
    name: str
    name_jp: str
    limit: int
    limits: tuple[int, ...]
    skills: tuple[int, int, int]
    portrait: int


# Chaldea constData.svtLimitHides lists the skills to EXCLUDE at each limit.
# The Earth President costume (short ID 11) shares the first two stages' name.
OLGA_ID = 4000100
OLGA_FORMS = (
    SupportForm("u-olga", "第一、二阶段", "Ｕ－奥尔加玛丽", "Ｕ－オルガマリー",
                2, (0, 1, 2, 11, 4000130), (2516650, 2517450, 2518650), 2),
    SupportForm("olga", "第三阶段", "奥尔加玛丽·阿尼姆斯菲亚", "オルガマリー・アニムスフィア",
                4, (3, 4), (2512650, 2513450, 2514650), 3),
)


def support_form_for(member: dict) -> str:
    """Old plans without a stage or explicit skill variant remain unrestricted."""
    limit = member.get("limitCount")
    skills = member.get("skillIds")
    if skills is None:
        skills = []
    stage = next((form for form in OLGA_FORMS if type(limit) is int and limit in form.limits), None)
    remedy = "请在编队编辑器中选中助战，点击“切换形态”重新选择，保存方案后重试。"
    if limit is not None and stage is None:
        raise ValueError(f"无法识别奥尔加玛丽的灵基阶段（{limit}），无法确定要借用的形态。{remedy}")
    if not isinstance(skills, list) or len(skills) > 3:
        raise ValueError(f"奥尔加玛丽的技能列表格式有误，无法确定助战形态。{remedy}")
    for index, skill in enumerate(skills):
        if skill is None or skill == 0:
            continue
        variant = next((form for form in OLGA_FORMS if form.skills[index] == skill), None)
        if variant is None:
            raise ValueError(f"无法识别奥尔加玛丽的第{index+1}个技能，无法确定助战形态。{remedy}")
        if stage and variant != stage:
            raise ValueError(f"奥尔加玛丽的第{index+1}个技能与所选形态不一致，无法确定要借用的形态。{remedy}")
        stage = variant
    return stage.key if stage else ""

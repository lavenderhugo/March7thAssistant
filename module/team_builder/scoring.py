from itertools import combinations

from .models import TeamRecommendation

WEIGHTS = {
    "MOC": (.20, .30, .20, .15, .15),
    "PF": (.15, .25, .15, .15, .30),
    "AS": (.20, .25, .25, .10, .20),
}
RULES = (
    ("BREAK_DPS", "SUPER_BREAK_ENABLER", 30, "超击破"),
    ("BREAK_DPS", "BREAK_SUPPORT", 25, "击破辅助"),
    ("FUA_DPS", "FUA_BUFFER", 28, "追击增益"),
    ("FUA_DPS", "FUA_SUB_DPS", 22, "追击副输出"),
    ("DOT_DPS", "DOT_DETONATOR", 35, "持续伤害引爆"),
    ("DEBUFF_DPS", "DEBUFFER", 25, "负面效果"),
    ("HYPERCARRY_DPS", "ACTION_ADVANCE", 20, "主输出拉条"),
    ("MEMOSPRITE_DPS", "SUMMON_BUFFER", 28, "忆灵增益"),
)


def investment(c):
    return 100 * (.35 * min(c.level, 80) / 80 + .35 * c.trace_ratio
                  + .15 * min(1, c.eidolon / 2) + .15 * c.lc_score)


def synergy(specs):
    traits = {t for s in specs for t in (*s.roles, *s.tags)}
    score = 20
    reasons = []
    for a, b in combinations(specs, 2):
        if a.id in b.synergy_partners or b.id in a.synergy_partners:
            score += 12
            reasons.append(f"{a.name_zh}与{b.name_zh}搭档 +12")
    for a, b, bonus, label in RULES:
        if a in traits and b in traits:
            score += bonus
            reasons.append(f"{label} +{bonus}")
    for role, cost, label in (("SUSTAIN", 15, "生存位重叠"), ("HYPERCARRY_DPS", 12, "主输出冲突")):
        extra = sum(role in s.roles for s in specs) - 1
        if extra > 0 and (role == "SUSTAIN" or "DUAL_DPS_SUPPORT" not in traits):
            score -= extra * cost
            reasons.append(f"{label} -{extra * cost}")
    return min(100, max(0, score)), tuple(reasons)


def sp_economy(net):
    if net < 0:
        return max(0, 100 + net * 35), "SP-Negative"
    return max(80, 100 - net * 5), "SP-Positive" if net >= .5 else "SP-Neutral"


def score_team(members, encounter):
    specs = [c.spec for c in members]
    weights = [1.4 if "HYPERCARRY_DPS" in s.roles else .8 if "SUSTAIN" in s.roles else 1 for s in specs]
    inv = sum(investment(c) * w for c, w in zip(members, weights)) / sum(weights)
    syn, reasons = synergy(specs)
    matched = sum(s.element in encounter.weaknesses for s in specs)
    hit = any(("HYPERCARRY_DPS" in s.roles or "SUB_DPS" in s.roles)
              and (s.element in encounter.weaknesses or "WEAKNESS_IMPLANT" in s.tags
                   or "COLORLESS_BREAK" in s.tags) for s in specs)
    elem = min(100, 65 + max(0, matched - 1) * 12) if hit else min(25, matched * 10)
    if not encounter.weaknesses:
        elem = 50.0
    sp, rating = sp_economy(round(sum(s.sp_delta for s in specs), 8))
    mode = sum(s.mode_scores.get(encounter.mode, 70) for s in specs) / len(specs)
    parts = dict(investment=inv, synergy=syn, weakness=elem, sp=sp, mode=mode)
    total = sum(x * w for x, w in zip(parts.values(), WEIGHTS[encounter.mode]))
    return TeamRecommendation(tuple(members), round(total, 8), parts, rating, reasons)

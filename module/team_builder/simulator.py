"""开局估算，按行动值推进。无敌方时间轴时用固定削韧单位和半能量开局。"""
from typing import NamedTuple


class Opening(NamedTuple):
    droughts: int
    damage_actions: float
    debuffs: int
    first_ult: float | None
    first_break: float | None
    burst: float
    waves: float


def simulate_opening(members, weaknesses=()):
    # 同速按角色 ID 固定顺序，不受锁定、替换位置或输入排列影响。
    team = sorted(members, key=lambda c: c.id)
    slots = range(len(team))
    period = [10000 / (c.speed or 125) for c in team]
    due = period.copy()
    turns = [0] * len(team)
    energy = [60] * len(team)
    dps = ["HYPERCARRY_DPS" in c.spec.roles or "SUB_DPS" in c.spec.roles or "DOT_DPS" in c.spec.tags
           for c in team]
    target = max(slots, key=lambda i: ("HYPERCARRY_DPS" in team[i].spec.roles, dps[i], team[i].trace_ratio))
    elation = [i for i in slots if team[i].spec.path == "Elation"]
    cap = 7 if any(c.id == "Sparkle" for c in team) else 5
    sp = 3
    toughness = 6
    droughts = debuffs = 0
    actions = burst = waves = 0.
    first_ult = first_break = None
    implant = False
    robin = next((i for i in slots if team[i].id == "Robin"), None)

    def advance(j, fraction):
        due[j] = max(now, due[j] - fraction * period[j])

    for _ in range(12):
        i = min(slots, key=due.__getitem__)
        now = due[i]
        if now > 250:
            break
        due[i] += period[i]
        c = team[i]
        key, tags = c.id, c.spec.tags
        delta = c.spec.sp_delta
        # 正收益辅助三动一战技；负收益角色优先战技。强化阶段按一魂流萤免耗点。
        skill = delta < -.5 or (delta < 1 and turns[i] % 3 < (2 if delta <= 0 else 1))
        if key in ("Sparkle", "Sunday"):
            skill = True
        cost = 2 if delta <= -2 else 1
        if (key == "Firefly" and c.eidolon and turns[i]) or (key == "Sunday" and turns[i]):
            cost = 0
        if skill and sp < cost:
            droughts += 1
            skill = False
        sp = min(cap, sp - cost if skill else sp + 1)
        turns[i] += 1
        energy[i] += 30 if skill else 20
        # 知更鸟从队友攻击回能，按每次攻击 2 点折算。
        if robin is not None and i != robin and (dps[i] or not skill):
            energy[robin] += 2
        if skill and key in ("Sparkle", "Bronya", "Sunday"):
            advance(target, .5 if key == "Sparkle" else 1.)
        if key == "Pearl" and turns[i] == 1:
            for j in elation:
                if j != i:
                    advance(j, (0, 0, .2, .4, 1.)[len(elation)])
        if "DEBUFFER" in c.spec.roles or "DOT_DPS" in tags or c.passive == "攻击减防":
            debuffs += 1
        if skill and "WEAKNESS_IMPLANT" in tags and "DEBUFFER" in c.spec.roles:
            implant = True
        ult = energy[i] >= 120
        if ult:
            energy[i] = 5
            if key == "Sparkle":
                sp = min(cap, sp + 4)
            if key == "Robin" or c.passive == "全队行动提前":
                for j in slots:
                    if key != "Robin" or j != i:
                        advance(j, 1. if key == "Robin" else .16)
            if dps[i] and first_ult is None:
                first_ult = now
        can_break = (c.spec.element in weaknesses or "COLORLESS_BREAK" in tags
                     or "WEAKNESS_IMPLANT" in tags or (implant and i == target))
        if can_break and (dps[i] or not skill):
            toughness -= (2 if skill else 1) + int(c.spec.primary_break) + int(ult)
            if toughness <= 0 and first_break is None:
                first_break = now
        if dps[i]:
            value = (1. if skill or delta >= 0 else .45) + .6 * ult
            if key == "Jiaoqiu" and c.eidolon < 2:
                value *= .4
            actions += value
            if first_break is not None and now <= first_break + 70:
                burst += value
            if c.spec.path == "Erudition":
                waves += value * (1.3 if "FUA_DPS" in tags or "FUA_SUB_DPS" in tags else 1.)
    return Opening(droughts, actions, debuffs, first_ult, first_break, burst, waves)

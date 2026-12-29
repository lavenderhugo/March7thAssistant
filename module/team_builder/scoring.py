from itertools import combinations
from math import log1p

from module.localization import tr

from .simulator import simulate_opening
from .models import Element, EncounterConfig, EnemyIntel, Path, Role, RosterEntry, Tag, TeamRecommendation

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
    ("MEMOSPRITE_DPS", "SUMMON_BUFFER", 28, "忆灵增益"),
)


def _soft(value):
    # 过百后边际收益逐步降低；保留强队之间的差别。
    return value if value <= 100 else 100 + 3 * log1p((value - 100) / 3)


def investment(c):
    # 四星按六魂补齐基础差距，五星保留前两魂的关键机制预算。
    stars = (c.eidolon - 6) * 5 / 6 if c.spec.rarity == 4 else 7.5 * min(2, c.eidolon)
    base = 35 * min(c.level, 80) / 80 + 35 * c.trace_ratio + 15 * c.lc_score
    return max(0., _soft(base + stars + (c.durability if "SUSTAIN" in c.spec.roles else 0) + c.panel))


def _advance(spec):
    if Role.HYPERCARRY_DPS not in spec.roles:
        return 0.
    if spec.primary_break:
        return .3
    if Tag.DOT_DETONATOR in spec.tags or Tag.DOT_DPS in spec.tags:
        return .5
    return .7 if Tag.FUA_DPS in spec.tags else 1.


_PARTNER_BONUS = 12
_TRAIT = {t: 1 << i for i, t in enumerate((*Role, *Tag))}
_RULE_MASKS = tuple((_TRAIT[a] | _TRAIT[b], _TRAIT[b], bonus, label) for a, b, bonus, label in RULES)


def _traits(spec):
    mask = 0
    for trait in (*spec.roles, *spec.tags):
        mask |= _TRAIT[trait]
    return mask


def _readiness(entry):
    # 只折算低练辅助提供的协同，不对星魂或缺失光锥再扣分。
    if Role.BUFFER in entry.spec.roles or Role.DEBUFFER in entry.spec.roles:
        # 等级和行迹同时不足时分别折算，任一达标后不再额外加分。
        return min(1., entry.level / 60) * min(1., entry.trace_ratio / .6)
    return 1.


# 普攻增益仅覆盖已确认以强化普攻输出的角色，不从行迹是否跳读推断。
_BASIC = {"DanHengImbibitorLunae", "Qingque", "Blade", "Saber", "Sparxie"}
_ELEMENT_BITS = {e: 1 << i for i, e in enumerate(Element)}
_BYPASS = 1 << len(Element)


def counter_traits(spec, intel):
    if not intel or not ("HYPERCARRY_DPS" in spec.roles or "SUB_DPS" in spec.roles):
        return 0
    flags = 0
    if intel.boss == "深魇蝗灾" and any(t in spec.tags for t in ("BREAK_DPS", "DOT_DPS", "DOT_DETONATOR")):
        flags |= 1
    if intel.boss == "史瓦罗" and spec.element in ("Lightning", "Wind", "Quantum"):
        flags |= 1
    if intel.basic_boost and spec.id in _BASIC:
        flags |= 2
    for effect in intel.effects:
        if ((effect == "追加攻击" and ("FUA_DPS" in spec.tags or "FUA_SUB_DPS" in spec.tags))
                or (effect == "持续伤害" and ("DOT_DPS" in spec.tags or "DOT_DETONATOR" in spec.tags))
                or (effect == "击破" and "BREAK_DPS" in spec.tags)
                or (effect == "终结技" and spec.id in ("Acheron", "Argenti", "Yunli", "Saber"))
                or (effect == "欢愉" and spec.path == Path.Elation)
                or (effect == "清召唤物" and spec.path == Path.Erudition)):
            flags |= 4
    return flags


class _EnemyFit:
    """同一请求内按输出元素组合缓存覆盖率，避免每支候选队重复遍历卡片。"""

    def __init__(self, specs, intel, encounter):
        self.effects = intel.effects
        self.mode = encounter.mode
        self.area = tuple(s.path == Path.Erudition and ("HYPERCARRY_DPS" in s.roles or "SUB_DPS" in s.roles)
                          for s in specs)
        self.breaker = tuple("HYPERCARRY_DPS" in s.roles and (s.element in encounter.weaknesses
                             or "WEAKNESS_IMPLANT" in s.tags or "COLORLESS_BREAK" in s.tags) for s in specs)
        self.cards = tuple(tuple(sum(_ELEMENT_BITS[e] for e in card) for card in wave)
                           for wave in intel.waves if wave)
        self.boss = intel.boss
        self.cache = {}
        self.attack = tuple(
            (_ELEMENT_BITS[s.element] | (_BYPASS if "WEAKNESS_IMPLANT" in s.tags or "COLORLESS_BREAK" in s.tags else 0))
            if "HYPERCARRY_DPS" in s.roles or "SUB_DPS" in s.roles else 0 for s in specs)
        self.traits = tuple(counter_traits(s, intel) for s in specs)

    def adjust(self, indices, elem, suggested, reasons, mode, implant):
        mask = _BYPASS if implant else 0
        flags = 0
        for i in indices:
            mask |= self.attack[i]
            flags |= self.traits[i]
        if self.cards:
            if mask not in self.cache:
                # 卡片不等于实际出场数量。波内均分、波间等权，植弱或无视弱点只给部分覆盖。
                miss = 65 if mask & _BYPASS else 0
                self.cache[mask] = tuple(sum(100 if mask & card else miss for card in wave) / len(wave)
                                         for wave in self.cards)
            waves = self.cache[mask]
            coverage = sum(waves) / len(waves)
            before = elem
            elem = .75 * elem + .25 * coverage if suggested else .5 * elem + .5 * coverage
            if reasons is not None:
                detail = " / ".join(f"{v:.1f}" for v in waves)
                reasons.append(f"逐波输出覆盖 {detail}，弱点分 {before:.1f}→{elem:.1f}")
        if flags & 1:
            label = "深魇蝗灾：击破或持续伤害应对暴击限制" if self.boss == "深魇蝗灾" else "史瓦罗：输出可削机械臂韧性"
            if reasons is not None:
                reasons.append(f"{label}，弱点分 +{min(5, 100-elem):.1f}")
            elem = min(100, elem + 5)
        if flags & 2:
            if reasons is not None:
                reasons.append(f"本层普攻增益适配，弱点分 +{min(3, 100-elem):.1f}")
            elem = min(100, elem + 3)
        # 每队每类只计一次，不让多标签或辅助蹭到首领机制收益。
        bonus = 0
        if self.mode == "PF" and any(map(self.area.__getitem__, indices)):
            bonus = 8
            if reasons is not None:
                reasons.append("虚构叙事：智识输出覆盖群怪")
        if self.mode == "AS" and "清召唤物" in self.effects:
            if not any(map(self.area.__getitem__, indices)):
                mode -= 8
                if reasons is not None:
                    reasons.append("缺少智识群攻，清理召唤物削韧较慢")
        if self.mode == "AS" and "破韧易伤" in self.effects and any(map(self.breaker.__getitem__, indices)):
            bonus = 10
            if reasons is not None:
                reasons.append("末日幻影：主输出可削韧，首领破韧易伤")
        if flags & 4:
            bonus += 5
            if reasons is not None:
                reasons.append("输出匹配本层增益或机制（" + "、".join(self.effects) + "）")
        if bonus:
            if reasons is not None:
                reasons.append(f"玩法分 {mode:.1f}→{min(100, mode+bonus):.1f}")
            mode += bonus
        return elem, mode


class SearchContext:
    """一次推荐共用一份索引，角色位用于搭档，互斥组位用于选人。"""

    def __init__(self, members, encounter):
        self.members = tuple(members)
        self.weights = WEIGHTS[encounter.mode]
        self.has_weakness = bool(encounter.weaknesses)
        specs = [c.spec for c in self.members]
        self.kind = encounter.mode
        self.weaknesses = encounter.weaknesses
        self.simulate = any(c.speed for c in self.members)
        self.openings = {}
        self.output = tuple("HYPERCARRY_DPS" in s.roles or "SUB_DPS" in s.roles or "DOT_DPS" in s.tags
                            for s in specs)
        self.buffs = []
        if encounter.mode in ("PF", "AS"):
            for buff in encounter.optional_buffs:
                intel = EnemyIntel(basic_boost=buff == "普攻", effects=(buff,))
                matched = sum(1 << i for i, s in enumerate(specs)
                              if counter_traits(s, intel) or (buff == "持续伤害" and "DOT_DPS" in s.tags)
                              or (buff == "破韧易伤" and s.primary_break))
                if matched:
                    self.buffs.append((buff, matched))
        intel = encounter.intel
        self.enemy = _EnemyFit(specs, intel, encounter) if intel and intel != EnemyIntel() else None
        self.elation = sum(1 << i for i, s in enumerate(specs) if s.path == Path.Elation)
        self.pearl = next((i for i, s in enumerate(specs) if s.id == "Pearl"), None)
        self.implant = sum(1 << i for i, s in enumerate(specs)
                           if "DEBUFFER" in s.roles and "WEAKNESS_IMPLANT" in s.tags)
        self.fragile = sum(1 << i for i, c in enumerate(self.members) if c.fragile)
        self.passives = sum(1 << i for i, c in enumerate(self.members) if c.passive)
        self.groups = tuple(s.exclusivity_group for s in specs)
        group_ids = dict.fromkeys(self.groups)
        bits = {g: 1 << i for i, g in enumerate(group_ids)}
        self.group_bits = tuple(bits[g] for g in self.groups)
        self.sustain = tuple("SUSTAIN" in s.roles for s in specs)
        self.carry = tuple("HYPERCARRY_DPS" in s.roles for s in specs)
        self.weight = tuple(1.4 if h else .8 if u else 1 for h, u in zip(self.carry, self.sustain))
        quality = tuple(map(investment, self.members))
        self.invested = tuple(q * w for q, w in zip(quality, self.weight))
        # 虚构小怪未达斩杀线就要多花一次行动，按每位输出独立折算。
        self.clear_cost = None
        if self.kind == "PF":
            costs = tuple((max(0., .8 - c.trace_ratio) * (45 if c.spec.path == Path.Erudition else 24)
                           + max(0., 65 - quality[i]) * .45) if self.output[i] else 0.
                          for i, c in enumerate(self.members))
            if any(costs):
                self.clear_cost = costs
        self.sp = tuple(0. if c.id == "Firefly" and c.eidolon >= 1 else c.spec.sp_delta for c in self.members)
        self.advance = tuple(map(_advance, specs))
        self.primary_break = sum(1 << i for i, s in enumerate(specs) if s.primary_break)
        self.jiaoqiu = next((i for i, s in enumerate(specs) if s.id == "Jiaoqiu"), None)
        self.as_weakness = encounter.mode == "AS" and self.has_weakness
        self.mode = tuple(s.mode_scores.get(encounter.mode, 70) for s in specs)
        self.traits = tuple(map(_traits, specs))
        self.readiness = tuple(map(_readiness, self.members))
        self.uncertain = sum(1 << i for i, entry in enumerate(self.members) if entry.cone_unconfirmed)
        self.low = sum(1 << i for i, value in enumerate(self.readiness) if value < 1)
        self.pf_hunt = sum(1 << i for i, s in enumerate(specs)
                           if encounter.mode == "PF" and s.path == Path.Hunt and Role.SUB_DPS in s.roles)
        self.fua_both = sum(1 << i for i, tags in enumerate(self.traits)
                            if tags & _TRAIT[Tag.FUA_BUFFER] and tags & _TRAIT[Tag.FUA_SUB_DPS])
        self.fua_single = sum(1 << i for i, tags in enumerate(self.traits)
                              if not self.sustain[i] and tags & (_TRAIT[Tag.FUA_BUFFER] | _TRAIT[Tag.FUA_SUB_DPS])
                              and not (self.fua_both & (1 << i)))
        self.acheron = next((i for i, s in enumerate(specs) if s.id == "Acheron"), None)
        self.herta = next((i for i, s in enumerate(specs) if s.id == "TheHerta"), None)
        # 虚构持续刷新群怪，第二位智识能更频繁地为大黑塔叠层。
        self.erudition_bonus = 35 if encounter.mode == "PF" else 30
        self.nihility = sum(1 << i for i, s in enumerate(specs) if s.path == Path.Nihility)
        self.erudition = sum(1 << i for i, s in enumerate(specs) if s.path == Path.Erudition)
        self.carry_mask = sum(1 << i for i, carry in enumerate(self.carry) if carry)
        self.match = sum(1 << i for i, s in enumerate(specs) if s.element in encounter.weaknesses)
        attackers = sum(1 << i for i, s in enumerate(specs) if self.carry[i] or "SUB_DPS" in s.roles)
        bypass = sum(1 << i for i, s in enumerate(specs)
                     if "WEAKNESS_IMPLANT" in s.tags or "COLORLESS_BREAK" in s.tags)
        self.hit = attackers & (self.match | bypass)
        self.support_match = self.match & ~attackers
        # 搭档关系任一方向声明即可，双向声明也只加一次。
        positions = {}
        for i, s in enumerate(specs):
            positions.setdefault(s.id, []).append(i)
        partners = [0] * len(specs)
        for i, s in enumerate(specs):
            for key in s.synergy_partners:
                for j in positions.get(key, ()):
                    partners[i] |= 1 << j
                    partners[j] |= 1 << i
        self.partners = tuple(partners)


def _synergy(indices, ctx, reasons, *, ranking=False):
    traits = seen = sustains = carries = 0
    score = 20
    for i in indices:
        score += _PARTNER_BONUS * (ctx.partners[i] & seen).bit_count()
        seen |= 1 << i
        traits |= ctx.traits[i]
        sustains += ctx.sustain[i]
        carries += ctx.carry[i]
    low = seen & ctx.low
    if reasons is not None or low:
        for i, j in combinations(indices, 2):
            if ctx.partners[i] & (1 << j):
                bonus = _PARTNER_BONUS * min(ctx.readiness[i], ctx.readiness[j])
                if bonus < _PARTNER_BONUS:
                    score -= _PARTNER_BONUS - bonus
                if reasons is not None:
                    a, b = ctx.members[i].spec, ctx.members[j].spec
                    note = "（练度折算）" if bonus < _PARTNER_BONUS else ""
                    reasons.append(f"{a.name_zh}与{b.name_zh}搭档{note} +{bonus:g}")
    if carries and traits & _TRAIT[Tag.ACTION_ADVANCE]:
        # 单体拉条按可选的最佳受益主输出计算，只计一份。
        ready = max(ctx.readiness[i] for i in indices if ctx.traits[i] & _TRAIT[Tag.ACTION_ADVANCE])
        bonus = 20 * max(map(ctx.advance.__getitem__, indices)) * ready
        score += bonus
        if reasons is not None:
            reasons.append(f"主输出拉条 +{bonus:g}")
    break_bonus = fua_bonus = 0
    for mask, provider, base, label in _RULE_MASKS:
        if traits & mask != mask:
            continue
        bonus = base
        # 同一机制取最强提供者，低练专辅不能挤掉已有的兼任收益。
        is_break = provider == _TRAIT[Tag.BREAK_SUPPORT]
        single_target = provider in (_TRAIT[Tag.FUA_BUFFER], _TRAIT[Tag.FUA_SUB_DPS]) and seen & ctx.pf_hunt
        if low or is_break or single_target:
            best = -1
            for i in indices:
                if ctx.traits[i] & provider:
                    secondary = is_break and ctx.sustain[i]
                    hunt = bool(single_target and ctx.pf_hunt & (1 << i))
                    factor = ctx.readiness[i] * (.5 if secondary or hunt else 1.)
                    if factor > best:
                        best, source, sustain_only, hunt_only = factor, i, secondary, hunt
            bonus *= best
            if reasons is not None:
                if hunt_only:
                    label += "（虚构巡猎副输出对群收益折半）"
                if sustain_only:
                    label += "（生存位兼任）"
                if ctx.readiness[source] < 1:
                    label += "（练度折算）"
        if (provider == _TRAIT[Tag.FUA_SUB_DPS] and (seen & ctx.fua_both).bit_count() == 1
                and not seen & ctx.fua_single):
            bonus *= .5
            label += "（缺独立追击辅助，兼任折半）"
        if provider == _TRAIT[Tag.DOT_DETONATOR]:
            # 椒丘低魂以负面效果为主，二魂强化持续伤害。独立来源取最佳，避免重复引爆。
            quality = max(ctx.readiness[i] * (.4 if i == ctx.jiaoqiu and ctx.members[i].eidolon < 2 else 1.)
                          for i in indices if ctx.traits[i] & _TRAIT[Tag.DOT_DPS])
            bonus *= quality
            if quality < 1:
                label += "（来源折算）"
        if (provider == _TRAIT[Tag.DOT_DETONATOR] and carries > 1
                and traits & _TRAIT[Tag.DEBUFF_DPS] and not traits & _TRAIT[Tag.DUAL_DPS_SUPPORT]):
            bonus *= .5
            label += "（副体系折半）"
        if is_break or provider == _TRAIT[Tag.SUPER_BREAK_ENABLER]:
            if not seen & ctx.primary_break:
                bonus *= .35
                label += "（兼任击破）"
            break_bonus += bonus
        elif provider == _TRAIT[Tag.FUA_BUFFER] or provider == _TRAIT[Tag.FUA_SUB_DPS]:
            fua_bonus += bonus
        score += bonus
        if reasons is not None:
            reasons.append(f"{label} +{bonus:g}")
    if break_bonus and fua_bonus:
        reduction = min(break_bonus, fua_bonus) * .5
        score -= reduction
        if reasons is not None:
            reasons.append(f"追击与击破并存，次体系折半 -{reduction:g}")
    if ctx.herta in indices and (seen & ctx.erudition).bit_count() >= 2:
        # 已经计过的智识搭档分不再重复给。
        partners = (ctx.partners[ctx.herta] & ctx.erudition & seen).bit_count()
        bonus = max(0, ctx.erudition_bonus - _PARTNER_BONUS * partners)
        score += bonus
        if reasons is not None:
            reasons.append(f"大黑塔双智识（扣除已有智识搭档分） +{bonus}")
    has_acheron = ctx.acheron in indices
    if has_acheron:
        eidolon = ctx.members[ctx.acheron].eidolon
        required = 1 if eidolon >= 2 else 2
        other = (seen & ctx.nihility).bit_count() - 1
        if ctx.jiaoqiu in indices:
            # 除椒丘外已满足虚无门槛时，只保留一半额外叠层收益。
            bonus = (5 if other > required else 10) * ctx.readiness[ctx.jiaoqiu]
            score += bonus
            if reasons is not None:
                reasons.append(f"敌方行动施加负面效果，黄泉叠层 +{bonus:g}")
    elation = (seen & ctx.elation).bit_count()
    if ctx.pearl in indices and elation >= 2:
        bonus = (0, 0, 5, 10, 30)[min(elation, 4)]
        score += bonus
        if reasons is not None:
            if elation == 4:
                reasons.append(tr("真珠·四欢愉额外回合 +30"))
            else:
                reasons.append(tr("真珠·{count}欢愉行动提前 +{bonus}").format(count=elation, bonus=bonus))
    if seen & ctx.passives:
        for i in indices:
            effect = ctx.members[i].passive
            if not effect:
                continue
            if effect == "受击灼烧" and has_acheron:
                # 与椒丘同一敌方行动的负面效果不重复叠层。
                bonus = 2 if ctx.jiaoqiu in indices else 7
            elif effect == "全队行动提前":
                bonus = 4
            elif effect == "高能量上限回能":
                bonus = 2 if ctx.members[i].id == "Saber" else 1
            elif effect.startswith("击破"):
                bonus = 3 if seen & ctx.primary_break else 1
            elif effect in ("命中与持续伤害", "战技效果命中"):
                bonus = 2 if "DEBUFFER" in ctx.members[i].spec.roles else 0
            elif effect == "同属性增伤":
                bonus = 2 if any(ctx.carry[j] and ctx.members[j].spec.element == ctx.members[i].spec.element
                                 for j in indices) else 0
            elif effect in ("队友回能", "回能与治疗", "攻击减防"):
                bonus = 2
            else:
                bonus = 1
            score += bonus
            if reasons is not None and bonus:
                reasons.append(tr("{name}光锥·{effect} +{bonus}").format(
                    name=ctx.members[i].spec.name_zh, effect=effect, bonus=bonus))
    if sustains > 1:
        cost = (sustains - 1) * 15
        score -= cost
        if reasons is not None:
            reasons.append(f"生存位重叠 -{cost}")
    if elation == 4 and ctx.pearl in indices and carries > 1:
        if reasons is not None:
            reasons.append(tr("四欢愉共享笑点，免主输出冲突扣分"))
    elif carries > 1 and not traits & _TRAIT["DUAL_DPS_SUPPORT"]:
        cost = (carries - 1) * (15 if len(indices) == 4 else 12)
        score -= cost
        if reasons is not None:
            reasons.append(f"主输出冲突 -{cost}")
    elif carries > 1 and reasons is not None:
        reasons.append("双核辅助在队，免主输出冲突扣分")
    # 单核队高分段压缩重复收益，给最后一位核心搭档留出区间。
    if score > 80 and carries == 1 and len(indices) == 4:
        # 基础 20 + 三对搭档 36 + 超击破 30 + 击破辅助 25 = 111，对应满分。
        reduction = (score - 80) * 11 / 31
        score -= reduction
        if reasons is not None:
            reasons.append(f"单核协同递减 -{reduction:g}")
    # 先封顶普通协同，再扣核心机制缺位，避免溢出奖励抵消缺位。
    if reasons is not None and score > 100:
        reasons.append(f"协同上限 -{score - 100:g}")
    # 缺核心、装备或生存风险仍从封顶值扣除，额外协同不能抹掉风险。
    if score > 100:
        risk = seen & (ctx.fragile | ctx.uncertain) or (has_acheron and other < required)
        score = _soft(score) if ranking and not risk else 100
    if len(indices) == 4 and has_acheron:
        cost = max(0, required - other) * 18
        score -= cost
        if reasons is not None:
            note = f" -{cost}" if cost else "（已满足）"
            reasons.append(f"黄泉{eidolon}魂·其他虚无 {other}/{required}{note}")
    if ctx.fragile & seen:
        score -= 8 * (ctx.fragile & seen).bit_count()
        if reasons is not None:
            reasons.extend(tr("{name}生命防御偏低，生存风险 -8").format(name=ctx.members[i].spec.name_zh)
                           for i in indices if ctx.members[i].fragile)
    if ctx.uncertain & seen:
        # 仅对实际查过光锥页但未确认装备的记录留出余量。资料缺字段不重复惩罚。
        for i in indices:
            if ctx.uncertain & (1 << i):
                cost = 12 if ctx.members[i].cone_empty else 6 if ctx.carry[i] or ctx.sustain[i] else 3
                score -= cost
                if reasons is not None:
                    state = "未装备光锥" if ctx.members[i].cone_empty else "光锥未确认"
                    reasons.append(f"{ctx.members[i].spec.name_zh}{state}，阵容风险 -{cost}")
    if reasons is not None and score < 0:
        reasons.append(f"协同下限 +{-score:g}")
    return max(0, score), seen


def synergy(specs):
    ctx = SearchContext((RosterEntry(s) for s in specs), EncounterConfig())
    reasons = []
    score, _ = _synergy(range(len(ctx.members)), ctx, reasons)
    return score, tuple(reasons)


def _sp_score(net):
    if net < 0:
        # 小额缺口可由初始战技点缓冲，持续每轮缺一点仍扣 35。
        return max(0, 100 + net * 35 + 5 * max(0, min(-net, 1 + net)))
    return 100


def _sp_rating(net):
    if net < 0:
        return "SP-Negative"
    return "SP-Positive" if net >= .5 else "SP-Neutral"


def sp_economy(net):
    return _sp_score(net), _sp_rating(net)


def best_buff(seen, ctx):
    """各选项独立比较，平分遵循弹窗顺序；没有适配项沿用默认选择。"""
    choice, bonus = "", 0
    for name, mask in ctx.buffs:
        matched = seen & mask
        if not matched:
            continue
        # 主输出受益 12 分，副输出 8 分；再计全队受益值的四分之一。
        carries = (matched & ctx.carry_mask).bit_count()
        value = (12 if carries else 8) + 2 * matched.bit_count() + carries
        if value > bonus:
            choice, bonus = name, value
    return choice, bonus


def _rotation(indices, ctx, sp, mode, reasons):
    opening = ctx.openings.get(indices)
    if opening is None:
        members = [ctx.members[i] for i in indices]
        if not any(c.speed for c in members):
            return sp, mode
        opening = simulate_opening(members, ctx.weaknesses)
        ctx.openings[indices] = opening
    tempo = max(0., (250 - (opening.first_ult or 250)) / 100)
    stacks = min(5, opening.debuffs) if ctx.acheron in indices else 0
    rotation = 54 + min(27, opening.damage_actions * 6) + 9 * tempo + 2 * stacks - 12 * opening.droughts
    sp = .35 * sp + .65 * max(0., min(100., rotation))
    if ctx.kind == "PF":
        mode += min(12, 2 * opening.waves)
    elif ctx.kind == "AS" and ctx.has_weakness:
        mode += (250 - (opening.first_break or 250)) / 18 + min(8, opening.burst * 3) - 6
    elif ctx.kind == "MOC":
        mode += min(6, opening.damage_actions + tempo) - 3
        mode -= sum(max(0., -ctx.members[i].durability) for i in indices if ctx.sustain[i])
    if reasons is not None:
        reasons.append(f"开局估算：战技点不足 {opening.droughts} 次，有效输出行动 {opening.damage_actions:.1f}，负面 {opening.debuffs} 次")
    return sp, mode


def _eval_score(indices, ctx, *, parts=None, reasons=None, coarse=False):
    # 保留原先 sum 的累加顺序与精度，只有最终入围者需要分项与解释。
    inv = sum(map(ctx.invested.__getitem__, indices)) / sum(map(ctx.weight.__getitem__, indices))
    syn, seen = _synergy(indices, ctx, reasons, ranking=True)
    elem = 50.0
    carries = seen & ctx.carry_mask
    implant = bool(seen & ctx.implant and carries)
    if ctx.has_weakness:
        matched = (seen & ctx.match).bit_count()
        hit = seen & ctx.hit
        elem = min(25, matched * 10)
        if implant and reasons is not None and not carries & hit:
            reasons.append(tr("辅助植弱，主输出按部分覆盖计算"))
        if hit or implant:
            elem = 65
            if matched > 1:
                if ctx.match & hit:
                    # 前两个队友仍能覆盖不同弱点，全队同色时不再叠满辅助收益。
                    elem = min(100, 65 + (matched - 1) * 12)
                    if carries and not carries & hit:
                        elem = 65
                        if reasons is not None:
                            reasons.append("仅副输出命中弱点，辅助不追加弱点分")
                    elif matched == 4 and seen & ctx.support_match:
                        elem = 89
                        if reasons is not None:
                            reasons.append("全队命中时，辅助和生存位不再叠加第四份弱点收益")
                elif reasons is not None:
                    reasons.append("仅靠植弱或无视弱点命中，弱点分为65，同属性辅助不追加分数")
        if ctx.as_weakness and carries:
            # 末日保留队伍覆盖，同时单列主输出直接命中、植弱/无视和击破专精。
            best = 0
            for i in indices:
                if ctx.carry[i] and (hit & (1 << i) or implant):
                    points = 18 if ctx.match & (1 << i) else 11
                    if ctx.primary_break & (1 << i):
                        # 区分主输出单独削韧和队友共同削韧，兼任生存位只计一半。
                        points += 4 + sum(1 if ctx.sustain[j] else 2 for j in indices
                                          if ctx.traits[j] & _TRAIT[Tag.BREAK_SUPPORT])
                    elif ctx.traits[i] & _TRAIT[Tag.BREAK_DPS]:
                        points += 3
                    best = max(best, points)
            elem = min(100., .8 * elem + best)
            if reasons is not None:
                reasons.append(f"末日队伍覆盖按八成计，主输出削韧 +{best}")
    net = round(sum(map(ctx.sp.__getitem__, indices)), 8)
    sp = _sp_score(net)
    mode = sum(map(ctx.mode.__getitem__, indices)) / len(indices)
    if ctx.enemy:
        elem, mode = ctx.enemy.adjust(indices, elem, ctx.has_weakness, reasons, mode, implant)
    if ctx.clear_cost:
        cost = sum(map(ctx.clear_cost.__getitem__, indices))
        mode -= cost
        if cost and reasons is not None:
            reasons.append(f"虚构输出练度不足，清怪效率 -{cost:.1f}")
    if ctx.simulate and not coarse and len(indices) == 4:
        sp, mode = _rotation(tuple(indices), ctx, sp, mode, reasons)
    buff = ""
    if ctx.buffs:
        buff, bonus = best_buff(seen, ctx)
        mode += bonus
        if buff and reasons is not None:
            reasons.append(f"可选增益适配：{buff}")
    if mode < 0:
        mode = 0.
    a, b, c, d, e = ctx.weights
    rank = inv * a + syn * b + elem * c + sp * d + (_soft(mode) if mode > 100 else mode) * e
    if ctx.kind == "MOC" and len(indices) == 4 and rank < 50:
        # 各节点的短板代价可相加，联合搜索仍可安全使用各节点独立上界。
        rank -= (50 - rank) ** 2 / 15
    if parts is not None:
        for i in indices:
            if ctx.members[i].panel:
                reasons.append(f"{ctx.members[i].spec.name_zh}面板练度修正 {ctx.members[i].panel:+.1f}")
            if ctx.sustain[i] and ctx.members[i].durability:
                reasons.append(f"{ctx.members[i].spec.name_zh}生命防御练度修正 {ctx.members[i].durability:+.1f}（上限100）")
        known = sum(ctx.members[i].panel_known for i in indices)
        reasons.insert(0, tr("生命与防御资料 {known}/{size}").format(known=known, size=len(indices)))
        parts.update(investment=min(100, inv), synergy=min(100, syn), weakness=elem, sp=sp,
                     mode=min(100, mode), rating=_sp_rating(net), buff=buff)
    return round(rank, 8)


def explain_team(indices, ctx):
    parts, reasons = {}, []
    rank = _eval_score(indices, ctx, parts=parts, reasons=reasons)
    members = tuple(ctx.members[i] for i in indices)
    rating = parts.pop("rating")
    buff = parts.pop("buff")
    score = round(sum(x * w for x, w in zip(parts.values(), ctx.weights)), 8)
    return TeamRecommendation(members, score, parts, rating, tuple(reasons), rank - score, buff)


def score_team(members, encounter):
    ctx = SearchContext(members, encounter)
    return explain_team(range(len(ctx.members)), ctx)

"""Static matching heuristic. Compile roster traits once per node, explain only finalists."""
from collections import defaultdict
from math import log1p
from types import MappingProxyType

from .catalog import PROFILES
from .models import Mode, Path, Reason, Role, Tag, TeamResult

# Reference value, span and maximum adjustment. Unobserved stats contribute exactly zero.
STATS = {
    "hp": (5500, 3000, 10), "atk": (2600, 1200, 6), "def": (2600, 1400, 6),
    "spd": (125, 30, 4), "crit_rate": (60, 35, 7), "crit_dmg": (120, 70, 7),
    "effect_hit_rate": (100, 80, 10), "break_effect": (150, 100, 10),
    "energy_regen": (110, 15, 4), "outgoing_healing": (20, 25, 4),
}


def soft(value):
    return value if value <= 100 else 100 + 5 * log1p((value - 100) / 5)


def panel_score(entry):
    stats = dict(entry.stats)
    profile = entry.spec.strategy.stat_profile
    total = 0.
    for key in (*PROFILES[profile], "spd"):
        if key in stats:
            center, span, weight = STATS[key]
            if key == "hp" and profile == "sustain_hp":
                center, weight = 4000, 5
            total += weight * max(-1, min(1, (stats[key] - center) / span))
    return total


def investment(entry):
    cone = entry.cone_level / 80 if entry.cone_level else .8
    return soft(30 * entry.level / 80 + 45 * entry.trace_ratio + 12 * cone
                + min(entry.eidolon, 2) * 3 + panel_score(entry))


def effective_strategy(entry):
    strategy = entry.spec.strategy
    changes = {}
    for level, patch in strategy.eidolon_overrides.items():
        if entry.eidolon >= level:
            changes.update(patch)
    return changes.get("sp_delta", strategy.sp_delta), changes.get("count")


def weakness_weight(spec):
    strategy = spec.strategy
    if Role.HYPERCARRY_DPS in strategy.roles:
        return 28
    if Role.SUB_DPS in strategy.roles:
        return 18
    if Role.SUSTAIN in strategy.roles and Tag.BREAK_SUPPORT in strategy.tags:
        return 10
    return 4


def coverage(entry, encounter):
    spec = entry.spec
    bypass = Tag.COLORLESS_BREAK in spec.strategy.tags or Tag.WEAKNESS_IMPLANT in spec.strategy.tags

    def hit(elements):
        return 1 if spec.element in elements else .65 if bypass else 0

    waves = [sum(map(hit, wave)) / len(wave) for wave in encounter.intel.waves if wave]
    direct = hit(encounter.weaknesses)
    if waves:
        average = sum(waves) / len(waves)
        return (direct + average) / 2 if encounter.weaknesses else average
    return direct if encounter.weaknesses else .5


class Scorer:
    def __init__(self, roster, encounter, catalog, prefer_ready=True):
        self.roster = roster
        self.encounter = encounter
        self.positions = {entry.id: i for i, entry in enumerate(roster)}
        masks = defaultdict(int)
        self.groups = []
        self.sp, self.rules, self.partners = [], [], []
        self.passives = defaultdict(list)
        self.base, self.priority, self.implant_gain, self.details = [], [], [], []
        for i, entry in enumerate(roster):
            spec = entry.spec
            self.groups.append(spec.form_group)
            for trait in (*spec.strategy.roles, *spec.strategy.tags, spec.path, spec.element):
                masks[trait] |= 1 << i
        self.main = masks[Role.HYPERCARRY_DPS]
        self.sub = masks[Role.SUB_DPS]
        self.sustain = masks[Role.SUSTAIN]
        self.implant = masks[Tag.WEAKNESS_IMPLANT] & masks[Role.DEBUFFER]
        self.dual = masks[Tag.DUAL_DPS_SUPPORT]
        self.synergies = [(masks[a], masks[b], v, a, b) for a, b, v in catalog.synergies if masks[a] and masks[b]]
        intel = encounter.intel
        keywords = [word for word in catalog.keywords if any(word in text for text in (intel.boss, *intel.effects))]
        for i, entry in enumerate(roster):
            strategy = entry.spec.strategy
            sp, count = effective_strategy(entry)
            self.sp.append(sp)
            bit = 1 << i
            for rule in strategy.requirements:
                target = masks[rule.target]
                if rule.kind == "other_path_count":
                    target &= ~bit
                self.rules.append((bit, target, count or rule.count, rule, entry.id))
            peers = sum(1 << self.positions[k] for k in strategy.partners if k in self.positions)
            self.partners.append(peers)
            if entry.cone and entry.cone.path == entry.spec.path and not entry.cone_empty:
                for passive in entry.cone.passives:
                    trait, bonus = catalog.passives[passive]
                    self.passives[i].append((masks[trait] if trait else bit, bonus, passive))
            matches = [word for word in keywords if any(masks[t] & bit for t in catalog.keywords[word])]
            self.prepare(entry, bit, matches, prefer_ready)

    def prepare(self, entry, bit, matches, prefer_ready):
        spec, mode = entry.spec, self.encounter.mode
        stats = dict(entry.stats)
        weight = weakness_weight(spec)
        fit = coverage(entry, self.encounter)
        attack = bool(bit & (self.main | self.sub))
        # PF prioritizes trained wave clear, AS prioritizes toughness and mechanics.
        weakness = weight * {Mode.MOC: .27, Mode.PF: .13, Mode.AS: .5}[mode]
        training = investment(entry)
        factor = (.34 if mode == Mode.PF else .24) if attack else .10
        base = spec.strategy.mode_scores[mode] * .11 + 2
        details = {"investment": (training - 80) * factor, "weakness": (fit - .5) * weakness}
        if mode == Mode.PF and attack and spec.path == Path.Erudition:
            details["wave_clear"] = 4
        if mode == Mode.MOC and (Tag.ACTION_ADVANCE in spec.strategy.tags or stats.get("spd", 0) >= 134):
            details["turns"] = 1.5
        if mode == Mode.AS and Tag.BREAK_DPS in spec.strategy.tags:
            details["toughness"] = 3
        if entry.cone_empty:
            details["empty_cone"] = -13 if prefer_ready else -7
        if stats.get("hp", 3000) < 2400 or stats.get("def", 1000) < 650:
            details["fragile"] = -8 if mode == Mode.MOC else -5
        if entry.cone and entry.cone.path != spec.path:
            details["wrong_path"] = -4
        for word in matches:
            details[("mechanic", word)] = 5 if mode == Mode.AS else 3
        self.details.append(details)
        self.base.append(base + sum(details.values()))
        known = self.encounter.weaknesses or any(self.encounter.intel.waves)
        priority = training + spec.strategy.mode_scores[mode] + (weight * fit if known else 0)
        self.priority.append(priority + 2 * sum(v for v in details.values() if v < 0))
        self.implant_gain.append(max(0, .8 - fit) * weakness if known and bit & self.main else 0)

    def rank(self, team, reasons=None):
        a, b, c, d = team
        mask = (1 << a) | (1 << b) | (1 << c) | (1 << d)
        base, sp, peers = self.base, self.sp, self.partners
        value = base[a] + base[b] + base[c] + base[d]
        supply = sp[a] + sp[b] + sp[c] + sp[d]
        rating = max(0, min(100, 90 + 35 * supply))
        links = sum((mask & peers[i]).bit_count() for i in team)
        value += (rating - 90) * .12 + links * 2
        if reasons is not None:
            reasons.append(Reason("sp", MappingProxyType(dict(delta=round(supply, 4))), rating))
            for i in team:
                for key, adjustment in self.details[i].items():
                    params = dict(character=self.roster[i].id)
                    if isinstance(key, tuple):
                        key, params["keyword"] = key
                    reasons.append(Reason(key, MappingProxyType(params), adjustment))
                if peers[i] & mask:
                    reasons.append(Reason("partners", MappingProxyType(dict(character=self.roster[i].id)),
                                          2 * (peers[i] & mask).bit_count()))
        core = False
        for owner, target, required, rule, key in self.rules:
            if owner & mask:
                actual = (target & mask).bit_count()
                bonus = rule.bonus if actual >= required else rule.penalty
                value += bonus
                core |= required == actual == 4
                if reasons is not None:
                    params = dict(character=key, target=rule.target, required=required, actual=actual)
                    reasons.append(Reason(rule.kind, MappingProxyType(params), bonus))
        for left, right, bonus, first, second in self.synergies:
            if mask & left and mask & right and (mask & (left | right)).bit_count() >= 2:
                value += bonus
                if reasons is not None:
                    reasons.append(Reason("synergy", MappingProxyType(dict(left=first, right=second)), bonus))
        for i in team:
            for target, bonus, passive in self.passives.get(i, ()):
                if target & mask:
                    value += bonus
                    if reasons is not None:
                        params = dict(character=self.roster[i].id, effect=passive)
                        reasons.append(Reason("passive", MappingProxyType(params), bonus))
        if mask & self.implant:
            gain = max(self.implant_gain[i] for i in team)
            value += gain
            if reasons is not None and gain:
                reasons.append(Reason("weakness_implant", MappingProxyType({}), gain))
        if (mask & self.main).bit_count() > 1 and not (core or mask & self.dual):
            value -= 7
            if reasons is not None:
                reasons.append(Reason("dual_dps", MappingProxyType({}), -7))
        if not mask & self.sustain:
            value -= 9
            if reasons is not None:
                reasons.append(Reason("no_sustain", MappingProxyType({}), -9))
        return soft(value)

    def result(self, team):
        reasons = []
        rank = self.rank(team, reasons)
        return TeamResult(round(max(0, min(100, rank)), 2), rank, tuple(reasons),
                          tuple(self.roster[i] for i in team))

from itertools import combinations

from .catalog import SKINS
from .scoring import investment, score_team


def sustain(c):
    return "SUSTAIN" in c.spec.roles


def shortlist(pool, encounter, locked):
    def prior(c):
        s = c.spec
        return investment(c) + s.mode_scores.get(encounter.mode, 70) + 30 * (s.element in encounter.weaknesses)

    buckets = [[], [], []]
    for c in sorted(pool, key=prior, reverse=True):
        damage = "HYPERCARRY_DPS" in c.spec.roles or "SUB_DPS" in c.spec.roles
        buckets[2 if sustain(c) else 0 if damage else 1].append(c)
    ids = {c.id for bucket, limit in zip(buckets, (10, 10, 6)) for c in bucket[:limit]} | locked
    partners = {k for c in pool if c.id in ids for k in c.spec.synergy_partners}
    return [c for c in pool if c.id in ids or c.id in partners or ids.intersection(c.spec.synergy_partners)]


def spread(items, groups):
    """先保留互不重叠的高分组合，再补回其余候选。"""
    selected, rest, seen = [], [], set()
    for item in items:
        keys = groups(item)
        if seen.isdisjoint(keys):
            selected.append(item)
            seen.update(keys)
        else:
            rest.append(item)
    return selected + rest


def beam(pool, size, encounter, width, fixed):
    # 固定索引递增，避免同一组合的不同排列挤占搜索宽度。生存位放在末尾。
    pool.sort(key=sustain)
    states = [()]
    for depth in range(1, size + 1):
        expanded = []
        for state in states:
            for i in range(state[-1] + 1 if state else 0, len(pool) - size + depth):
                indices = (*state, i)
                members = fixed + tuple(pool[j] for j in indices)
                if len({c.spec.exclusivity_group for c in members}) != depth + len(fixed) or sum(map(sustain, members)) > 2:
                    continue
                if depth == size:
                    if encounter.allow_sustainless or any(map(sustain, members)):
                        yield members[len(fixed):]
                else:
                    expanded.append((score_team(members, encounter).score, indices))
        expanded.sort(key=lambda item: -item[0])
        expanded = spread(expanded, lambda item: item[1])
        states = [indices for _, indices in expanded[:width]]


def recommend(roster, encounter, top_k=5, *, beam_width=64, diverse=False):
    locked, excluded = ({SKINS.get(k, k) for k in keys}
                        for keys in (encounter.locked_ids, encounter.excluded_ids))
    size = encounter.team_size
    by_id = {c.id: c for c in roster if c.id not in excluded}
    if type(size) is not int or not 1 <= size <= 4 or locked & excluded or len(locked) > size:
        raise ValueError("人数无效或锁定与排除冲突")
    if not locked <= by_id.keys():
        raise ValueError("卡池缺少锁定角色")
    fixed = tuple(by_id[k] for k in sorted(locked))
    groups = {c.spec.exclusivity_group for c in fixed}
    if len(groups) < len(fixed) or sum(map(sustain, fixed)) > 2:
        raise ValueError("锁定角色形态互斥或生存位过多")
    pool = [by_id[k] for k in sorted(by_id)]
    if len(pool) < size or (not encounter.allow_sustainless and not any(map(sustain, pool))):
        return []
    large = len(pool) > 18
    if large:
        pool = shortlist(pool, encounter, locked)
    free = [c for c in pool if c.spec.exclusivity_group not in groups]
    slots = size - len(fixed)
    candidates = combinations(free, slots)
    if large and slots:
        candidates = beam(free, slots, encounter, beam_width, fixed)
    ranked = []
    for subset in candidates:
        team = fixed + subset
        if (len({c.spec.exclusivity_group for c in team}) == size
                and (0 if encounter.allow_sustainless else 1) <= sum(map(sustain, team)) <= 2):
            ranked.append(score_team(team, encounter))
    ranked.sort(key=lambda t: -t.score)
    if not diverse:
        return ranked[:top_k]
    # 初轮保留真实前 20 名，扩容时优先补入不争抢同一批角色的组合。
    chosen = ranked[:20]
    rest, seen = [], set()
    for team in spread(ranked[20:], lambda t: t.groups):
        cores = set(combinations(sorted(team.groups), max(1, size - 1)))
        if seen.isdisjoint(cores):
            chosen.append(team)
            seen.update(cores)
        else:
            rest.append(team)
    return sorted((chosen + rest)[:top_k], key=lambda t: -t.score)

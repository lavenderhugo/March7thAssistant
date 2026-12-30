from itertools import combinations

from .catalog import SKINS
from .scoring import SearchContext, _eval_score, counter_traits, explain_team, investment


def sustain(c):
    return "SUSTAIN" in c.spec.roles


def elation_group(pool):
    """保留真珠四欢愉的完整候选，不把开拓者的不同头像算作两人。"""
    members = [c for c in pool if c.spec.path == "Elation"]
    if any(c.id == "Pearl" for c in members) and len({c.spec.exclusivity_group for c in members}) >= 4:
        return {c.id for c in members}
    return set()


def shortlist(pool, encounter, locked):
    def prior(c):
        s = c.spec
        match = float(s.element in encounter.weaknesses)
        if encounter.intel and encounter.intel.waves:
            waves = encounter.intel.waves
            coverage = sum(sum(s.element in card for card in w) / len(w) for w in waves) / len(waves)
            match = .75 * match + .25 * coverage if encounter.weaknesses else coverage
        if "HYPERCARRY_DPS" in s.roles:
            bonus = 28
        elif "SUB_DPS" in s.roles:
            bonus = 18
        elif sustain(c) and "BREAK_SUPPORT" in s.tags:
            bonus = 10
        else:
            bonus = 4
        return investment(c) + s.mode_scores.get(encounter.mode, 70) + bonus * match - (20 if c.cone_empty else 0)

    buckets = [[], [], []]
    for c in sorted(pool, key=prior, reverse=True):
        damage = "HYPERCARRY_DPS" in c.spec.roles or "SUB_DPS" in c.spec.roles
        buckets[2 if sustain(c) else 0 if damage else 1].append(c)
    ids = {c.id for bucket, limit in zip(buckets, (10, 10, 6)) for c in bucket[:limit]} | locked
    ids.update(elation_group(pool))
    if encounter.intel:
        # 最多为三种机制各补一个人。其余角色保留原有名额。
        for flag in (1, 2, 4):
            match = max((c for c in pool if counter_traits(c.spec, encounter.intel) & flag),
                        key=prior, default=None)
            if match:
                ids.add(match.id)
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


def representatives(teams, limit=8):
    """优先尝试能覆盖更多不同互斥组的首队，同分保持原排名。"""
    remaining = list(teams)
    seen = set()
    for _ in range(min(limit, len(remaining))):
        team = max(remaining, key=lambda t: len(t.groups - seen))
        remaining.remove(team)
        seen.update(team.groups)
        yield team


def beam(ctx, size, width, fixed, min_sustain):
    # 锁定者排在索引前缀，spread 只比较自由位置，避免所有组合因锁定角色重叠。
    states = [()]
    for depth in range(1, size + 1):
        expanded = []
        for state in states:
            prefix = fixed + state
            used = sum(ctx.group_bits[j] for j in prefix)
            sustains = sum(ctx.sustain[j] for j in prefix)
            start = state[-1] + 1 if state else len(fixed)
            for i in range(start, len(ctx.members) - size + depth):
                count = sustains + ctx.sustain[i]
                if used & ctx.group_bits[i] or count > 2:
                    continue
                if depth == size:
                    if count >= min_sustain:
                        yield (*prefix, i)
                else:
                    expanded.append((_eval_score((*prefix, i), ctx, coarse=True), (*state, i)))
        expanded.sort(key=lambda item: -item[0])
        expanded = spread(expanded, lambda item: item[1])
        states = [indices for _, indices in expanded[:width]]


def _diverse(ranked, ctx, size, top_k):
    if top_k <= 20 or len(ranked) <= top_k:
        return ranked[:top_k]

    # 保留预搜前 20 名，用原排名标识候选，确保同分时优先选排名靠前者。
    head = 20
    chosen = list(range(head))
    picked = set(chosen)

    # 不截断尾部。首遍避开榜首，随后每遍重新寻找一批彼此互斥的队伍。
    disjoint_end = head + min(top_k // 4, top_k - head)
    bits = ctx.group_bits
    masks = [sum(map(bits.__getitem__, ids)) for _, ids in ranked]
    for sweep in range(4):
        used = masks[0] if sweep == 0 else 0
        for rank in range(head, len(ranked)):
            if rank in picked or used & masks[rank]:
                continue
            chosen.append(rank)
            picked.add(rank)
            used |= masks[rank]
            if len(chosen) == disjoint_end:
                break
        if len(chosen) == disjoint_end:
            break

    # 频次按互斥组合并，含生存位的组每次入选计两次。惩罚只用于选队。
    mmr_cap = min(top_k // 4, top_k - len(chosen))
    if mmr_cap:
        sustain = {g for g, flag in zip(ctx.groups, ctx.sustain) if flag}
        frequency = dict.fromkeys(ctx.groups, 0)

        def record(rank):
            for i in ranked[rank][1]:
                group = ctx.groups[i]
                frequency[group] += 2 if group in sustain else 1

        def priority(rank):
            score, ids = ranked[rank]
            if len(ids) == 4:
                a, b, c, d = ids
                groups = ctx.groups
                return score - .6 * (frequency[groups[a]] + frequency[groups[b]]
                                     + frequency[groups[c]] + frequency[groups[d]])
            return score - .6 * sum(frequency[ctx.groups[i]] for i in ids)

        for rank in chosen:
            record(rank)
        end = min(len(ranked), max(250, top_k * 5))
        window = [rank for rank in range(head, end) if rank not in picked]
        for _ in range(mmr_cap):
            best = max(window, key=priority)
            window.remove(best)
            chosen.append(best)
            picked.add(best)
            record(best)

    # 剩余名额按原分补齐，最终仍按原分排序供分支定界使用。
    for rank in range(head, len(ranked)):
        if len(chosen) == top_k:
            break
        if rank not in picked:
            chosen.append(rank)
    return [ranked[i] for i in sorted(chosen)]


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
    if large and slots:
        free.sort(key=sustain)
    ctx = SearchContext((*fixed, *free), encounter)
    prefix = tuple(range(len(fixed)))
    minimum = 0 if encounter.allow_sustainless else 1
    if large and slots:
        candidates = beam(ctx, slots, beam_width, prefix, minimum)
    else:
        candidates = (
            prefix + subset for subset in combinations(range(len(fixed), len(ctx.members)), slots)
            if len({ctx.groups[i] for i in subset}) == slots
            and minimum <= sum(map(ctx.sustain.__getitem__, prefix + subset)) <= 2
        )
    ranked = [(_eval_score(indices, ctx, coarse=True), indices) for indices in candidates
              if size < 4 or any(map(ctx.output.__getitem__, indices))]
    ranked.sort(key=lambda item: -item[0])
    if ctx.simulate and size == 4:
        finalists = _diverse(ranked, ctx, size, max(24, top_k + 12))
        ranked = sorted(((_eval_score(ids, ctx), ids) for _, ids in finalists), key=lambda item: -item[0])
    selected = _diverse(ranked, ctx, size, top_k) if diverse and top_k > 20 else ranked[:top_k]
    return [explain_team(indices, ctx) for _, indices in selected]

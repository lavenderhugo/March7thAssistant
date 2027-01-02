from .catalog import SKINS, group
from .engine import recommend, representatives
from .models import MultiNodeRecommendation
from .scoring import SearchContext, _eval_score, explain_team


def prefer_ready(entries, encounters, search, *, keep=(), priority=None):
    """预览、命令行与实战共用装备偏好。锁定优先，卡池不够时允许带风险出场。"""
    fixed = set(keep)
    for encounter in encounters:
        fixed.update(SKINS.get(k, k) for k in encounter.locked_ids)
    risky = {x.id for x in entries if x.cone_unconfirmed or x.fragile} - fixed
    empty = {x.id for x in entries if x.cone_empty} - fixed
    options = search([x for x in entries if x.id not in empty]) if empty else []
    if not options:
        options = search(entries)
    if options and risky - empty and any(x.id in risky for t in options[0].teams for x in t.members):
        alt = search([x for x in entries if x.id not in risky])
        if (alt and alt[0].rank_score >= options[0].rank_score - 2
                and (not priority or priority(alt[0]) >= priority(options[0]))):
            return alt
    return options


def _improve(result, roster, encounters):
    """只精修联合首选。每轮全局取一次严格增分的替换，第二轮可复用刚释放的角色。"""
    teams = list(result.teams)
    unique = {c.id: c for c in roster}
    pool = tuple(unique[k] for k in sorted(unique))
    positions = {c.id: i for i, c in enumerate(pool)}
    contexts = [SearchContext(pool, e) for e in encounters]
    for _ in range(2):
        used = set().union(*(team.groups for team in teams))
        best, gain = None, 0
        for n, (team, ctx, e) in enumerate(zip(teams, contexts, encounters)):
            locked = {SKINS.get(k, k) for k in e.locked_ids}
            excluded = {SKINS.get(k, k) for k in e.excluded_ids}
            ids = tuple(positions[x.id] for x in team.members)
            count = sum(map(ctx.sustain.__getitem__, ids))
            bench = [i for i, c in enumerate(pool) if ctx.groups[i] not in used and c.id not in excluded
                     and not c.cone_empty and not c.fragile and not c.cone_unconfirmed]
            minimum = 0 if e.allow_sustainless else 1
            trials = []
            for slot, old in enumerate(ids):
                if pool[old].id in locked:
                    continue
                for i in bench:
                    if not minimum <= count - ctx.sustain[old] + ctx.sustain[i] <= 2:
                        continue
                    trial = ids[:slot] + (i,) + ids[slot+1:]
                    if len(trial) == 4 and not any(map(ctx.output.__getitem__, trial)):
                        continue
                    trials.append((_eval_score(trial, ctx, coarse=True), trial))
            if ctx.simulate:
                trials.sort(key=lambda item: -item[0])
                trials = [(_eval_score(ids, ctx), ids) for _, ids in trials[:12]]
            for score, trial in trials:
                delta = score - team.rank_score
                if delta > gain:
                    best, gain = (n, trial), delta
        if best is None:
            break
        n, trial = best
        ctx = contexts[n]
        teams[n] = explain_team(tuple(sorted(trial, key=lambda i: (ctx.sustain[i], i))), ctx)
    return MultiNodeRecommendation(tuple(teams), round(sum(t.score for t in teams), 8), min(t.score for t in teams))


def recall_lineup(roster, encounters, lineup):
    """用当前节点规则重新校验并评分，历史组合不占用常规搜索名额。"""
    if len(lineup) != len(encounters):
        return None
    by_id = {c.id: c for c in roster}
    teams = []
    used = set()
    for node, ids in zip(encounters, lineup):
        if len(ids) != node.team_size or not ids <= by_id.keys():
            return None
        members = [by_id[k] for k in sorted(ids)]
        if not {SKINS.get(k, k) for k in node.locked_ids} <= ids:
            return None
        choices = recommend(members, node, 1)
        if not choices or used.intersection(choices[0].groups):
            return None
        teams.append(choices[0])
        used.update(choices[0].groups)
    return MultiNodeRecommendation(tuple(teams), round(sum(t.score for t in teams), 8), min(t.score for t in teams))


class DisjointTeamSolver:
    diagnostic = ""

    def solve_nodes(self, roster, encounters, top_k=1):
        self.diagnostic = ""
        if len(encounters) not in (2, 3) or any(e.team_size != 4 for e in encounters[:2]) or top_k < 1:
            raise ValueError("需要两个四人节点，可另加一个星启节点，推荐数必须为正")
        # 别队已锁定的角色及其他形态不能占用本节点的候选名额。
        reserved = set()
        for e in encounters:
            groups = {group(SKINS.get(k, k)) for k in e.locked_ids}
            if reserved.intersection(groups):
                self.diagnostic = "不同节点锁定了同一角色或互斥形态，请调整锁定条件。"
                return []
            reserved.update(groups)
        roster = tuple(roster)
        # 只有各节点都有候选、但完整搜索无法拼出互斥组合时，才扩容一次。
        for limit, width in ((60, 64), (120, 192)):
            cache = {}
            candidates = []
            for e in encounters:
                key = (e.mode, frozenset(e.weaknesses), e.allow_sustainless, e.team_size,
                       frozenset(e.locked_ids), frozenset(e.excluded_ids), e.intel, e.optional_buffs)
                if key not in cache:
                    locked = {SKINS.get(k, k) for k in e.locked_ids}
                    pool = [c for c in roster if c.spec.exclusivity_group not in reserved or c.id in locked]
                    cache[key] = recommend(pool, e, limit, diverse=True, beam_width=width)
                candidates.append(cache[key])
            if not all(candidates):
                break
            # 只继承第 k 名的总分下界。完整遍历负责同分顺序，避免重复计入预搜结果。
            lower_bound = None
            if limit == 60 and any(len(teams) > 20 for teams in candidates):
                initial = self._search([teams[:20] for teams in candidates], top_k)
                if len(initial) == top_k:
                    lower_bound = initial[-1].rank_score
            results = self._search(candidates, top_k, lower_bound)
            if not results and limit == 120 and len(encounters) == 2:
                # 两侧候选可能都依赖同一核心。首队已排除对方锁定的互斥组。
                for first in representatives(candidates[0]):
                    remaining = [c for c in roster if c.spec.exclusivity_group not in first.groups]
                    second = recommend(remaining, encounters[1], min(top_k, limit), beam_width=width)
                    if second:
                        results = self._search([[first], second], top_k)
                        if results:
                            break
            if results:
                if len(roster) > 18:
                    results[0] = _improve(results[0], roster, encounters)
                return results
        self.diagnostic = f"未找到互不重复的队伍，请检查可用角色、互斥形态、生存位和锁定条件（每节点最多搜索{limit}队）。"
        return []

    @staticmethod
    def _search(options, top_k, lower_bound=None):
        best = []
        options = [sorted(teams, key=lambda t: -t.rank_score) for teams in options]
        bounds = [sum(t[0].rank_score for t in options[i+1:]) for i in range(len(options))]
        # 所有节点共用同一组位编号，角色不同形态也占用同一位。
        bits = {}

        def mask_for(team):
            mask = 0
            for group_id in team.groups:
                mask |= bits.setdefault(group_id, 1 << len(bits))
            return mask

        choices = [[(t, mask_for(t)) for t in teams] for teams in options]

        def visit(teams, used, score):
            i = len(teams)
            if i == len(choices):
                display = round(sum(t.score for t in teams), 8)
                best.append(MultiNodeRecommendation(teams, display, min(t.score for t in teams)))
                best.sort(key=lambda x: (-x.rank_score, -x.min_node_score))
                del best[top_k:]
                return
            for team, mask in choices[i]:
                total = score + team.rank_score
                cutoff = best[-1].rank_score if len(best) == top_k else lower_bound
                if cutoff is not None and round(total + bounds[i], 8) < cutoff:
                    break
                if not (used & mask):
                    visit((*teams, team), used | mask, total)

        visit((), 0, 0)
        return best

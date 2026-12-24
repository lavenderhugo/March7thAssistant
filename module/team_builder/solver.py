from .catalog import SKINS, group
from .engine import recommend
from .models import MultiNodeRecommendation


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
        for limit in (60, 120):
            cache = {}
            candidates = []
            for e in encounters:
                key = (e.mode, frozenset(e.weaknesses), e.allow_sustainless, e.team_size,
                       frozenset(e.locked_ids), frozenset(e.excluded_ids), e.intel)
                if key not in cache:
                    locked = {SKINS.get(k, k) for k in e.locked_ids}
                    pool = [c for c in roster if c.spec.exclusivity_group not in reserved or c.id in locked]
                    cache[key] = recommend(pool, e, limit, diverse=True)
                candidates.append(cache[key])
            if not all(candidates):
                break
            # 只继承第 k 名的总分下界。完整遍历负责同分顺序，避免重复计入预搜结果。
            lower_bound = None
            if limit == 60 and any(len(teams) > 20 for teams in candidates):
                initial = self._search([teams[:20] for teams in candidates], top_k)
                if len(initial) == top_k:
                    lower_bound = initial[-1].total_score
            results = self._search(candidates, top_k, lower_bound)
            if results:
                return results
        self.diagnostic = f"未找到互不重复的队伍，请检查可用角色、互斥形态、生存位和锁定条件（每节点最多搜索{limit}队）。"
        return []

    @staticmethod
    def _search(options, top_k, lower_bound=None):
        best = []
        bounds = [sum(t[0].score for t in options[i+1:]) for i in range(len(options))]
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
                best.append(MultiNodeRecommendation(teams, round(score, 8), min(t.score for t in teams)))
                best.sort(key=lambda x: (-x.total_score, -x.min_node_score))
                del best[top_k:]
                return
            for team, mask in choices[i]:
                total = score + team.score
                cutoff = best[-1].total_score if len(best) == top_k else lower_bound
                if cutoff is not None and round(total + bounds[i], 8) < cutoff:
                    break
                if not (used & mask):
                    visit((*teams, team), used | mask, total)

        visit((), 0, 0)
        return best

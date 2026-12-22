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
        cache = {}
        candidates = []
        for e in encounters:
            key = (e.mode, frozenset(e.weaknesses), e.allow_sustainless, e.team_size,
                   frozenset(e.locked_ids), frozenset(e.excluded_ids))
            if key not in cache:
                locked = {SKINS.get(k, k) for k in e.locked_ids}
                pool = [c for c in roster if c.spec.exclusivity_group not in reserved or c.id in locked]
                cache[key] = recommend(pool, e, 60, diverse=True)
            candidates.append(cache[key])
        for limit in (20, 60):
            if all(candidates):
                results = self._search([teams[:limit] for teams in candidates], top_k)
                if results:
                    return results
        self.diagnostic = "未找到互不重复的队伍，请检查可用角色、互斥形态、生存位和锁定条件（每节点最多搜索60队）。"
        return []

    @staticmethod
    def _search(options, top_k):
        best = []
        bounds = [sum(t[0].score for t in options[i+1:]) for i in range(len(options))]
        choices = [[(t, t.groups) for t in teams] for teams in options]

        def visit(teams, used, score):
            i = len(teams)
            if i == len(choices):
                best.append(MultiNodeRecommendation(teams, round(score, 8), min(t.score for t in teams)))
                best.sort(key=lambda x: (-x.total_score, -x.min_node_score))
                del best[top_k:]
                return
            for team, groups in choices[i]:
                total = score + team.score
                if len(best) == top_k and round(total + bounds[i], 8) < best[-1].total_score:
                    break
                if used.isdisjoint(groups):
                    visit((*teams, team), used | groups, total)

        visit((), set(), 0)
        return best

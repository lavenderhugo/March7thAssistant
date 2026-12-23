"""进关前仅有角色摘要，按多种弱点预留候选，进关后再按实际弱点求解。"""
from collections import Counter

from .models import Element, EncounterConfig, Mode, Role
from .solver import DisjointTeamSolver


def detail_limit(nodes):
    return 8 * (nodes + 1)


def shortlist(entries, mode, nodes):
    limit = detail_limit(nodes)
    if len(entries) <= limit:
        return {entry.id for entry in entries}
    solver = DisjointTeamSolver()
    votes = Counter()
    elements = list(Element)
    # 不假定首间弱点。轮换覆盖七属性，并保留无弱点时的完整可行解。
    neutral = [EncounterConfig(mode) for _ in range(nodes)]
    initial = solver.solve_nodes(entries, neutral)
    if not initial:
        return {entry.id for entry in entries}
    chosen = {x.id for team in initial[0].teams for x in team.members}
    for start in range(len(elements)):
        encounters = [EncounterConfig(mode, frozenset((elements[(start + 2 * i) % len(elements)],)))
                      for i in range(nodes)]
        for result in solver.solve_nodes(entries, encounters, top_k=3):
            votes.update(x.id for team in result.teams for x in team.members)
    ordered = sorted(entries, key=lambda x: (-min(70, x.level), -votes[x.id], -x.level,
                                             -x.spec.mode_scores.get(mode, 70), -x.spec.rarity, x.id))
    for element in elements:
        # 每个属性至少保留一个可用主输出。避免某一热门组合吃掉全部名额。
        carries = [x for x in ordered if x.spec.element == element and Role.HYPERCARRY_DPS in x.spec.roles
                   and x.level >= 70]
        if carries and not any(x.id in chosen for x in carries):
            chosen.add(carries[0].id)
    # 给生存位留替换空间，不能因低星排掉唯一可用治疗。
    chosen.update([x.id for x in ordered if Role.SUSTAIN in x.spec.roles][:nodes + 2])
    for entry in ordered:
        if len(chosen) >= limit:
            break
        chosen.add(entry.id)
    # 完整运行还会连续挑战其它模式，预留各自的无弱点阵容。
    for other in Mode:
        if other != mode:
            for result in solver.solve_nodes(entries, [EncounterConfig(other) for _ in range(nodes)]):
                chosen.update(x.id for team in result.teams for x in team.members)
    return chosen

"""Disjoint node optimization with a matching fallback for tightly constrained pools."""
from itertools import product

from .engine import Node


class HistoryNode(Node):
    """Keep recalled and improved teams eligible even beyond the top-40 cut."""

    def __init__(self, *args, history, index):
        super().__init__(*args)
        self.adjustments = {}
        self.pinned = set()
        available = set(self.available)
        winners = {win[index] for win in history.wins}
        for (room, members), delta in history.adjustments.items():
            if room != index or not self.positions.keys() >= set(members):
                continue
            team = tuple(sorted(self.positions[k] for k in members))
            if not set(self.locked) <= set(team) <= available or not self.valid(team):
                continue
            self.adjustments[team] = delta
            if members == history.best.get(index) or members in winners:
                self.insert(team)
                self.pinned.add(team)

    def rank(self, team, reasons=None):
        return super().rank(team, reasons) + self.adjustments.get(team, 0.)

    def options(self):
        rows = super().options()
        for team in sorted(self.pinned.difference(t for _, t, _ in rows)):
            rows.append((self.candidates[team], team, frozenset(self.groups[i] for i in team)))
        return rows


def joint(nodes):
    options = [sorted(node.options(), reverse=True) for node in nodes]
    if not all(options):
        return None
    best, score = None, float("-inf")
    upper = [sum(rows[0][0] for rows in options[i+1:]) for i in range(len(nodes))]

    def visit(index, used, total, teams):
        nonlocal best, score
        for rank, team, groups in options[index]:
            if total + rank + upper[index] <= score:
                break
            if used.isdisjoint(groups):
                if index + 1 == len(nodes):
                    best, score = teams + [team], total + rank
                    break
                visit(index + 1, used | groups, total + rank, teams + [team])

    visit(0, frozenset(), 0, [])
    return best


def fallback(nodes):
    # Match each slot to a unique form group. Try one carry or two sub-DPS per node.
    for variants in product((False, True), repeat=len(nodes)):
        slots = []
        for node, sub in zip(nodes, variants):
            roles = [node.sub, node.sub] if sub else [node.main]
            if not node.encounter.allow_sustainless:
                roles.append(node.sustain)
            roles.extend([node.allowed] * (4 - len(roles)))
            for i in node.locked:
                for j, role in enumerate(roles):
                    if role & (1 << i):
                        roles.pop(j)
                        break
                else:
                    break
            if len(roles) + len(node.locked) != 4:
                break
            for role in roles:
                slots.append([(node.groups[i], i, node) for i in node.available
                              if role & (1 << i) and i not in node.locked])
        else:
            assigned = {}

            def match(slot, visited):
                for group, i, node in slot:
                    if group in visited:
                        continue
                    visited.add(group)
                    if group not in assigned or match(assigned[group][0], visited):
                        assigned[group] = slot, i, node
                        return True
                return False

            if all(match(slot, set()) for slot in slots):
                teams = []
                for node in nodes:
                    extra = [i for _, i, owner in assigned.values() if owner is node]
                    team = tuple(sorted((*node.locked, *extra)))
                    node.insert(team)
                    teams.append(team)
                return teams
    return None


def improve(nodes, teams):
    """One best replacement per round. A released group is available in the next round."""
    for _ in range(2):
        used = {node.groups[i] for node, team in zip(nodes, teams) for i in team}
        gain, move = 0, None
        for n, (node, team) in enumerate(zip(nodes, teams)):
            local_gain, local_team = 0, None
            for old in team:
                if old in node.locked:
                    continue
                others = tuple(i for i in team if i != old)
                for i in node.available:
                    if node.groups[i] in used and node.groups[i] != node.groups[old]:
                        continue
                    trial = tuple(sorted((*others, i)))
                    if not node.valid(trial):
                        continue
                    delta = node.rank(trial) - node.candidates[team]
                    if delta > local_gain:
                        local_gain, local_team = delta, trial
            if local_gain > gain:
                gain, move = local_gain, (n, local_team)
            if local_team and isinstance(node, HistoryNode):
                node.insert(local_team)
                node.pinned.add(local_team)
        if not move:
            break
        n, trial = move
        nodes[n].insert(trial)
        teams[n] = trial
        alternative = joint(nodes)
        if alternative and sum(node.candidates[t] for node, t in zip(nodes, alternative)) > sum(
                node.candidates[t] for node, t in zip(nodes, teams)):
            teams = alternative
    return teams


def solve(request, catalog):
    roster = tuple(sorted(request.roster, key=lambda entry: entry.id))
    groups = {entry.id: entry.spec.form_group for entry in roster}
    if len(groups) != len(roster) or not 1 <= len(request.encounters) <= 3:
        return ()
    reserved = set()
    for config in request.encounters:
        if not config.locked_ids <= groups.keys() or config.locked_ids & config.excluded_ids:
            return ()
        for key in config.locked_ids:
            if groups[key] in reserved:
                return ()
            reserved.add(groups[key])
        if len(config.locked_ids) > 4:
            return ()
    store = request.experience_store
    history = store.recall(request, catalog.version) if store and store.enabled else None
    # Explicit locks take priority. Retry with confirmed empty cones only when
    # a complete disjoint assignment cannot otherwise be made.
    if request.prefer_ready:
        ready = tuple(e for e in roster if not e.cone_empty or groups[e.id] in reserved)
        if len(ready) != len(roster):
            teams = search(ready, request, catalog, reserved, history)
            if teams:
                return teams
    return search(roster, request, catalog, reserved, history)


def search(roster, request, catalog, reserved, history=None):
    if len({e.spec.form_group for e in roster}) < 4 * len(request.encounters):
        return ()
    nodes = []
    for index, config in enumerate(request.encounters):
        args = roster, config, catalog, request.prefer_ready, reserved
        if history and history.adjustments:
            node = HistoryNode(*args, history=history, index=index)
        else:
            node = Node(*args)
        node.search()
        nodes.append(node)
    teams = joint(nodes) or fallback(nodes)
    if not teams:
        return ()
    return tuple(node.result(team) for node, team in zip(nodes, improve(nodes, teams)))

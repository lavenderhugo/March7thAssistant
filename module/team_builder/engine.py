"""Bounded role-aware search. Team tuples index the shared request roster."""
from heapq import nlargest
from itertools import combinations

from .scoring import Scorer


def bits(indices):
    return sum(1 << i for i in indices)


class Node(Scorer):
    def __init__(self, roster, encounter, catalog, prefer_ready, reserved):
        super().__init__(roster, encounter, catalog, prefer_ready)
        self.locked = tuple(sorted(self.positions[key] for key in encounter.locked_ids))
        self.available = tuple(sorted(
            (i for i, entry in enumerate(roster) if entry.id not in encounter.excluded_ids
             and (i in self.locked or self.groups[i] not in reserved)), key=self.priority.__getitem__, reverse=True))
        self.allowed = bits(self.available)
        self.candidates = {}

    def viable(self, mask):
        return ((self.encounter.allow_sustainless or mask & self.sustain)
                and (mask & self.main or (mask & self.sub).bit_count() >= 2))

    def valid(self, team):
        return len({self.groups[i] for i in team}) == 4 and self.viable(bits(team))

    def insert(self, team):
        team = tuple(sorted(team))
        if team not in self.candidates and self.valid(team):
            self.candidates[team] = self.rank(team)

    def shortlist(self):
        # Keep representatives from each role even with heavily one-sided weaknesses.
        available = self.available
        pool = dict.fromkeys(self.locked)
        for mask, count in ((self.main, 5), (self.sub, 3), (self.sustain, 3),
                            (~(self.main | self.sub | self.sustain), 6)):
            pool.update(dict.fromkeys([i for i in available if mask & (1 << i)][:count]))
        # Preserve direct partners even when an off-element enabler ranks poorly.
        partners = 0
        for i in pool:
            partners |= self.partners[i]
        pool.update(dict.fromkeys([i for i in available if (1 << i) & partners][:8]))
        for owner, target, required, _, _ in self.rules:
            if owner & self.allowed:
                pool[owner.bit_length() - 1] = None
                pool.update(dict.fromkeys([i for i in available if (1 << i) & target][:8]))
        return tuple(pool)

    def search(self):
        pool = self.shortlist()
        beam = [self.locked]
        while beam and len(beam[0]) < 4:
            expanded = {}
            for partial in beam:
                used = {self.groups[i] for i in partial}
                mask = bits(partial)
                for i in pool:
                    if self.groups[i] in used:
                        continue
                    team = tuple(sorted((*partial, i)))
                    if len(team) == 4:
                        self.insert(team)
                    elif team not in expanded:
                        score = sum(self.priority[j] + 8 * (self.partners[j] & (mask | 1 << i)).bit_count()
                                    for j in team)
                        expanded[team] = score
            # Retain a branch per leading character alongside the highest scoring prefixes.
            beam = nlargest(36, expanded, key=expanded.get)
            for i in pool:
                if not any(i in team for team in beam):
                    best = max((team for team in expanded if i in team), key=expanded.get, default=None)
                    if best:
                        beam.append(best)
        if len(self.locked) == 4:
            self.insert(self.locked)
        self.seed_cores(pool)

    def seed_cores(self, pool):
        # Count-based synergies may have little value before all partners are present.
        # Seed their smallest complete core and fill remaining slots from the shortlist.
        for owner, target, required, _, _ in self.rules:
            if not owner & self.allowed:
                continue
            anchor = owner.bit_length() - 1
            peers = [i for i in pool if (1 << i) & target and i != anchor]
            peers.sort(key=lambda i: not self.partners[anchor] & (1 << i))
            for allies in combinations(peers[:7], required - int(bool(owner & target))):
                core = set(self.locked) | {anchor, *allies}
                if len(core) > 4:
                    continue
                rest = [i for i in pool if i not in core]
                slots = 4 - len(core)
                if self.encounter.allow_sustainless or bits(core) & self.sustain:
                    for extra in combinations(rest, slots):
                        self.insert((*core, *extra))
                elif slots:
                    for i in rest:
                        if self.sustain & (1 << i):
                            for extra in combinations((j for j in rest if j != i), slots - 1):
                                self.insert((*core, i, *extra))

    def options(self):
        ordered = sorted(self.candidates, key=self.candidates.get, reverse=True)
        chosen = ordered[:40]
        seen = set()
        for team in ordered:
            if seen.isdisjoint(team):
                seen.update(team)
                if team not in chosen:
                    chosen.append(team)
        for team in ordered:
            if not seen.issuperset(team):
                seen.update(team)
                if team not in chosen:
                    chosen.append(team)
        return [(self.candidates[t], t, frozenset(self.groups[i] for i in t)) for t in chosen]

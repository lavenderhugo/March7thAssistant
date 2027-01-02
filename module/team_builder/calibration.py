"""使用同账号、同版本、同练度且敌情一致的可归因结算。"""
from collections import defaultdict
from dataclasses import dataclass, replace
from hashlib import sha256
import json

from .catalog import group
from .feedback import recent_records
from .models import Element, EnemyIntel, Mode

_ELEMENTS = frozenset(Element)


def encounter_key(encounters):
    key = ["waves-v1"]
    for node in encounters:
        details = [sorted(node.weaknesses)]
        if node.intel and node.intel != EnemyIntel():
            waves = [[sorted(card) for card in wave] for wave in node.intel.waves]
            details.extend((node.intel.boss, node.intel.basic_boost, waves, list(node.intel.effects)))
        if node.optional_buffs:
            details.append(list(node.optional_buffs))
        key.append(details)
    return key


def intel_fingerprint(encounters):
    payload = json.dumps(encounter_key(encounters), separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


@dataclass(frozen=True)
class Win:
    duration_s: float | None
    bonus_per_node: float = 2.


def lineup(result):
    return tuple(frozenset(x.id for x in team.members) for team in result.teams)


def ranking(result, deltas):
    win = deltas.get(lineup(result))
    seconds = win.duration_s if win else None
    return -result.rank_score, not win, seconds if seconds is not None else float("inf")


def adjustments(records, context, encounters):
    if not encounters or any(not node.weaknesses or not _ELEMENTS.issuperset(node.weaknesses)
                             for node in encounters):
        return {}
    fingerprint = intel_fingerprint(encounters)
    totals = defaultdict(float)
    wins = {}
    for row in recent_records(records, context.get("account_fingerprint")):
        if row.get("intel_fingerprint") != fingerprint or any(row.get(k) != v for k, v in context.items()):
            continue
        status = row.get("outcome_status")
        if status not in ("confirmed_win", "confirmed_loss"):
            continue
        teams, intel = row.get("chosen_teams"), row.get("intel")
        if not isinstance(teams, list) or len(teams) != len(encounters) or not isinstance(intel, dict):
            continue
        if intel.get("weaknesses") != [sorted(e.weaknesses) for e in encounters]:
            continue
        scores = row.get("node_scores")
        mode = encounters[0].mode
        limit = 4000 if mode == Mode.AS else 40000
        if scores is not None and (not isinstance(scores, list) or len(scores) != len(teams)
                                   or any(type(s) is not int or not 0 <= s <= limit for s in scores)):
            continue
        joint = mode in (Mode.PF, Mode.AS)
        if status == "confirmed_win":
            # 胜利属于按间排列的完整组合，不能把两场胜利拆开重组。
            if (row.get("room") != len(teams) or row.get("failure_reason") is not None
                    or (mode == Mode.AS and scores and min(scores) < 2000)
                    or context.get("floor") != row["floor"] or context.get("mode") != mode.value
                    or not all(context.get(k) for k in ("account_fingerprint", "roster_fingerprint", "catalog_version"))):
                continue
            key = tuple(frozenset(team["members"]) for team in teams)
            if (any(len(ids) != node.team_size or "" in ids for ids, node in zip(key, encounters))
                    or len({group(k) for ids in key for k in ids}) != sum(map(len, key))):
                continue
            duration = row["duration_s"]
            previous = wins.get(key)
            if not previous or previous.duration_s is None or (duration is not None and duration < previous.duration_s):
                wins[key] = Win(duration)
            continue
        if joint and scores is None and row.get("failure_reason") != "character_death":
            continue
        for i, team in enumerate(teams):
            ids = team.get("members") if isinstance(team, dict) else None
            if not isinstance(ids, list) or len(ids) != 4 or not all(isinstance(k, str) for k in ids):
                continue
            if row.get("room") == 1:
                if i != 0:
                    continue
                delta = -2
            elif scores and joint:
                # 不把总分失败归给高分队。末日击败首领的节点也不扣分。
                if scores[i] > min(scores) or (mode == Mode.AS and scores[i] >= 2000):
                    continue
                delta = -2
            elif row.get("room") == i + 1:
                delta = -2
            else:
                continue
            totals[i, frozenset(ids)] += delta
    # 两套以上可比较的通关记录中，最快组合再加 2 分，整层最多 +6。
    times = {win.duration_s for win in wins.values() if win.duration_s is not None}
    if len(encounters) == 2 and len(times) > 1:
        fastest = min(times)
        for key, win in wins.items():
            if win.duration_s == fastest:
                wins[key] = replace(win, bonus_per_node=3.)
    return {key: max(-6., value) for key, value in totals.items() if value} | wins


def calibrate(result, deltas):
    key = lineup(result)
    # 只有整套命中才能分配加分，重复通关不叠加。
    win = deltas.get(key)
    bonus = win.bonus_per_node if win else 0.
    teams = []
    for i, team in enumerate(result.teams):
        delta = bonus + deltas.get((i, key[i]), 0.)
        if delta:
            team = replace(team, rank_adjustment=team.rank_adjustment + delta,
                           reasons=(*team.reasons, f"本地实战校准 {delta:+.1f}"))
        teams.append(team)
    return replace(result, teams=tuple(teams))

"""使用同账号、同版本、同练度且敌情一致的可归因结算。"""
from collections import defaultdict
from dataclasses import replace
from hashlib import sha256
import json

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


def adjustments(records, context, encounters):
    if not encounters or any(not node.weaknesses or not _ELEMENTS.issuperset(node.weaknesses)
                             for node in encounters):
        return {}
    fingerprint = intel_fingerprint(encounters)
    totals = defaultdict(float)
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
        if (status == "confirmed_loss" and joint and scores is None
                and row.get("failure_reason") != "character_death"):
            continue
        for i, team in enumerate(teams):
            ids = team.get("members") if isinstance(team, dict) else None
            if not isinstance(ids, list) or len(ids) != 4 or not all(isinstance(k, str) for k in ids):
                continue
            if status == "confirmed_loss" and row.get("room") == 1:
                if i != 0:
                    continue
                delta = -2
            elif status == "confirmed_win":
                strong = scores and scores[i] >= (3300 if mode == Mode.AS else 30000)
                delta = 2 if strong or row.get("stars") == 3 else 1
                if scores and scores[i] < (2000 if mode == Mode.AS else 10000):
                    continue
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
    return {key: max(-6., min(6., value)) for key, value in totals.items() if value}


def calibrate(result, deltas):
    teams = []
    for i, team in enumerate(result.teams):
        delta = deltas.get((i, frozenset(x.id for x in team.members)), 0.)
        if delta:
            team = replace(team, rank_adjustment=team.rank_adjustment + delta,
                           reasons=(*team.reasons, f"本地实战校准 {delta:+.1f}"))
        teams.append(team)
    return replace(result, teams=tuple(teams))

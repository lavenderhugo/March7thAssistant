from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from module.team_builder import DisjointTeamSolver, EncounterConfig, Mode, load_catalog, recommend, score_team
from module.team_builder.adapter import parse_roster
from module.team_builder.models import EnemyIntel
from module.team_builder.rosters import _scan_details, secondary_refresh_candidates
from module.team_builder.scoring import investment
from module.team_builder.simulator import simulate_opening


@pytest.fixture(scope="module")
def catalog():
    return load_catalog()


def entry(catalog, name, **totals):
    row = dict(name=name, level=80, totals=totals)
    return parse_roster(dict(schema_version=1, characters=[row]), catalog).entries[0]


def party(catalog, names):
    return [entry(catalog, name, 速度=120 + i * 8) for i, name in enumerate(names.split())]


@pytest.mark.parametrize("name,label,low,high", [
    ("Blade", "生命值", 1900, 8200), ("Mydei", "生命值", 1900, 8200),
    ("Castorice", "生命值", 1900, 8200), ("Jiaoqiu", "效果命中", 1, 180),
    ("Pela", "效果命中", 1, 90), ("BlackSwan", "效果命中", 1, 130),
    ("SilverWolf", "效果命中", 1, 110), ("Fugue", "击破特攻", 50, 220),
    ("Firefly", "击破特攻", 120, 250), ("RuanMei", "能量恢复效率", 100, 125),
    ("Gallagher", "治疗量加成", 0, 40), ("Himeko", "火属性伤害提高", 0, 38),
])
def test_key_stats_and_replay(catalog, name, label, low, high):
    unknown = entry(catalog, name)
    assert unknown.panel == 0
    assert entry(catalog, name, **{label: "OCR"}).panel == 0
    strong = entry(catalog, name, **{label: high})
    assert investment(strong) > investment(entry(catalog, name, **{label: low}))
    sanitized = _scan_details(dict(totals={label: high, "unknown": 2}), ())
    assert sanitized["totals"] == {label: high}
    assert entry(catalog, name, **sanitized["totals"]) == strong


def test_refresh_only_missing_shortlist(catalog):
    pool = party(catalog, "Firefly Fugue RuanMei Gallagher Lingsha Himeko")
    teams = recommend(pool, EncounterConfig())
    missing = secondary_refresh_candidates(teams, limit=47)
    assert 0 < len(missing) <= 4
    assert all("break_effect" in keys for name, keys in missing.items() if name != "Himeko")
    assert not secondary_refresh_candidates(teams, limit=0)
    assert not secondary_refresh_candidates([])


def test_opening_and_mode_sensitivity(catalog):
    team = party(catalog, "Firefly Fugue RuanMei Lingsha")
    team[0] = replace(team[0], eidolon=3, trace_ratio=1, lc_score=1)
    node = EncounterConfig(Mode.AS, {"Fire"})
    base = score_team(team, node)
    boosted = score_team(team, replace(node, intel=EnemyIntel(effects=("击破", "破韧易伤"))))
    assert boosted.rank_score > base.rank_score
    assert all(0 <= v <= 100 for v in boosted.components.values())
    opening = simulate_opening(team, node.weaknesses)
    assert opening == simulate_opening(team[::-1], node.weaknesses)
    assert opening.first_break and opening.first_ult and opening.burst and opening.debuffs
    hungry = party(catalog, "Archer Sparkle Bronya Huohuo")
    assert simulate_opening(hungry).droughts > opening.droughts
    assert score_team(hungry, node).components["sp"] < base.components["sp"]
    pf = EncounterConfig(Mode.PF, {"Fire"})
    team[2] = entry(catalog, "Himeko")
    healthy = score_team(team, pf)
    team[2] = replace(team[2], trace_ratio=.1)
    assert healthy.score - score_team(team, pf).score > 6


def test_minimum_output_and_weak_side(catalog):
    node = EncounterConfig(Mode.MOC)
    supports = party(catalog, "Aventurine Bronya RuanMei Sparkle")
    assert not recommend(supports, node)
    assert recommend(party(catalog, "Herta Jade RuanMei Gallagher"), node)
    pool = supports + party(catalog, "Acheron Jiaoqiu SilverWolf Huohuo")
    best = DisjointTeamSolver().solve_nodes(pool, [node, node])[0]
    assert all(t.groups & {"Acheron", "Jiaoqiu"} for t in best.teams)
    poor = [replace(c, level=10, trace_ratio=.1, lc_score=.1)
            for c in party(catalog, "Arlan Asta Hanya Bailu")]
    weak = score_team(poor, EncounterConfig(Mode.MOC, {"Ice"}))
    assert weak.rank_score < weak.score < 50


@pytest.mark.parametrize("kind", [Mode.AS, Mode.PF])
def test_per_node_buff_selection_and_assignment(catalog, kind):
    from tasks.challenge.auto_team import _assign
    from tasks.challenge.basechallenge import BaseChallenge

    a = party(catalog, "Firefly RuanMei Fugue Lingsha")
    b = party(catalog, "Kafka BlackSwan Sparkle Huohuo")
    nodes = tuple(EncounterConfig(kind, {"Fire"}, locked_ids=frozenset(c.id for c in team))
                  for team in (a, b))
    menu = {"灼热": "持续伤害", "裂隙": "击破"}
    game = SimpleNamespace(name=kind.value, floor=2, floor_encounters=nodes, history_target=None, check_team_owner=Mock(),
                           optional_buffs={(2, 1): menu, (2, 2): menu}, character_list=SimpleNamespace())
    report = SimpleNamespace(entries=a + b)
    _assign(catalog, report, kind, game, Mock(), 2)
    assert game.selected_buffs == ("裂隙", "灼热")
    camera = Mock()
    assert BaseChallenge.choose_buff(game, camera, 1)
    assert camera.click_element.call_args.args == ("灼热", "text")
    game.floor = 3
    _assign(catalog, report, kind, game, Mock(), 2)
    assert game.selected_buffs == ("", "")
    assert BaseChallenge.choose_buff(game, camera, 0)
    assert camera.click_element.call_args.args[0].endswith("choose.png")


def test_buffs_change_team_before_selection(catalog):
    core = party(catalog, "Pela Sparkle Gallagher")
    pool = core + [entry(catalog, name, 速度=140) for name in ("Himeko", "Argenti")]
    node = EncounterConfig(Mode.PF, locked_ids=frozenset(c.id for c in core))
    assert "Himeko" in recommend(pool, node, 1)[0].groups
    chosen = recommend(pool, replace(node, optional_buffs=("持续伤害", "终结技")), 1)[0]
    assert "Argenti" in chosen.groups and chosen.buff == "终结技"
    assert chosen == score_team(chosen.members, replace(node, optional_buffs=("持续伤害", "终结技")))


def test_action_advance_changes_timing(catalog):
    team = party(catalog, "Blade Tingyun Pela Gallagher")
    team[0] = replace(team[0], speed=90)
    team[1] = replace(team[1], speed=175)
    normal = simulate_opening(team)
    team[1] = replace(team[1], passive="全队行动提前")
    assert simulate_opening(team).first_ult < normal.first_ult
    for name in ("Robin", "Sparkle", "Bronya", "Sunday"):
        team[1] = entry(catalog, name, 速度=175)
        assert simulate_opening(team).first_ult < normal.first_ult
    elation = party(catalog, "SilverWolfLV999 Sparxie StelleElation Pearl")
    other = [*elation[:3], entry(catalog, "Bailu", 速度=144)]
    assert simulate_opening(elation).first_ult < simulate_opening(other).first_ult

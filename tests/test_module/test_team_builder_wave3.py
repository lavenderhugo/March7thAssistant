from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from module.team_builder import DisjointTeamSolver, EncounterConfig, Mode, RosterEntry, load_catalog
from module.team_builder import calibration, feedback
from module.team_builder.models import EnemyIntel
from tasks.challenge import auto_team
from tasks.challenge.auto_team import _choose


@pytest.fixture
def pool():
    catalog = load_catalog()
    first = "JingYuan Tingyun Robin Bailu".split()
    second = "Firefly RuanMei Fugue Lingsha".split()
    entries = [RosterEntry(catalog.resolve(k)) for k in first + second + ["Himeko", "Aventurine"]]
    nodes = [EncounterConfig(Mode.AS, frozenset([e])) for e in ("Lightning", "Fire")]
    return entries, nodes, [frozenset(first), frozenset(second)]


@pytest.mark.parametrize("reason", ["cycle_timeout", "pf_wave1_stall", "as_boss_unbroken"])
def test_true_core_swap(pool, reason):
    entries, nodes, previous = pool
    result = _choose(entries, nodes, DisjointTeamSolver(), (3525, 505), previous, {}, cause=reason)
    assert result.teams[0].groups == previous[0]
    assert "Firefly" not in result.teams[1].groups and "Himeko" in result.teams[1].groups


def test_survival(pool):
    entries, nodes, previous = pool
    entries[7] = replace(entries[7], durability=-6)
    result = _choose(entries, nodes, DisjointTeamSolver(), 2, previous, {}, cause="character_death")
    assert result.teams[0].groups == previous[0]
    assert "Aventurine" in result.teams[1].groups and "Lingsha" not in result.teams[1].groups


def test_local_history_and_rank(pool, tmp_path, monkeypatch):
    entries, nodes, previous = pool
    context = feedback.context("a", entries, nodes)
    assert context == feedback.context("a", entries[::-1], nodes)
    changed = feedback.context("a", [replace(entries[0], lc_score=.1), *entries[1:]], nodes)
    assert context != changed
    solver = DisjointTeamSolver()
    best = _choose(entries, nodes, solver, None, (), {})
    game = SimpleNamespace(floor=3, attempt=2, room=2, outcome="confirmed_loss", failure_reason="as_boss_unbroken",
                           check_team_owner=lambda: None, node_scores=(3525, 505), cycles=None, stars=None)
    nodes[0] = replace(nodes[0], optional_buffs=("UID123456789", "击破"))
    record = feedback.decision(context, game, nodes, best, [1, 1])
    record["intel_fingerprint"] = calibration.intel_fingerprint(nodes)
    path = tmp_path / "local.json"
    path.write_text('{"failed": {}}', encoding="utf-8")
    assert not feedback.history(path, "a")
    monkeypatch.setattr(feedback, "HISTORY_LIMIT", 4)
    for i in range(5):
        feedback.save(path, dict(record, attempt=i), game)
    assert "123456789" not in path.read_text(encoding="utf-8")
    assert not feedback.history(path, "b")
    rows = feedback.history(path, "a")
    assert [r["attempt"] for r in rows] == [1, 2, 3, 4]
    assert json.loads(path.read_text(encoding="utf-8"))["records"] == rows
    adjust = calibration.adjustments
    assert not adjust([], context, nodes)
    for other in (changed, dict(context, mode="PF"), dict(context, account_fingerprint="b"),
                  dict(context, algo_version="old"), dict(context, catalog_version="old")):
        assert not adjust(rows, other, nodes)
    assert not adjust(rows, context, nodes[::-1])
    for status in ("execution_error", "settlement_unconfirmed"):
        assert not adjust([dict(rows[0], outcome_status=status)], context, nodes)
    key = (1, frozenset(x.id for x in best.teams[1].members))
    assert adjust(rows, context, nodes) == {key: -6}
    early = dict(rows[0], room=1, node_scores=[505, 0])
    assert key not in adjust([early], context, nodes)
    wins = [dict(rows[0], outcome_status="confirmed_win", failure_reason=None, node_scores=[3525, 3500])] * 6
    deltas = adjust(wins, context, nodes)
    assert deltas[key] == 6
    calibrated = _choose(entries, nodes, solver, None, (), {}, deltas=deltas)
    assert calibrated.teams[1].score == best.teams[1].score
    assert calibrated.teams[1].rank_score == pytest.approx(best.teams[1].rank_score + 6)
    assert "本地实战校准 +6.0" in calibrated.teams[1].reasons


def test_auto_team_calibrates_only_within_the_same_floor(pool, tmp_path, monkeypatch):
    entries, nodes, _ = pool
    game = SimpleNamespace(
        name="末日幻影", floor=3, attempt=1, room=2, outcome="confirmed_win", failure_reason=None,
        check_team_owner=lambda: None, node_scores=(3525, 3500), cycles=None, stars=3,
        history_target=tmp_path / "history.json", account_fingerprint="a", character_list=SimpleNamespace(),
    )
    monkeypatch.setattr(auto_team.weakness, "read", lambda *_: tuple(node.weaknesses for node in nodes))
    monkeypatch.setattr(auto_team.weakness, "inspect_nodes", lambda _, encounters, hints: encounters)
    deltas = []

    def choose(*args, **kwargs):
        deltas.append(kwargs["deltas"])
        return _choose(*args, **kwargs)

    monkeypatch.setattr(auto_team, "_choose", choose)
    catalog = load_catalog()
    report = SimpleNamespace(entries=entries)
    auto_team._assign(catalog, report, Mode.AS, game, object(), 2)
    game.save_battle()
    assert not deltas[-1]

    auto_team._assign(catalog, report, Mode.AS, game, object(), 2)
    assert len(deltas[-1]) == 2
    assert set(deltas[-1].values()) == {2}

    game.floor, game.floor_encounters = 4, None
    auto_team._assign(catalog, report, Mode.AS, game, object(), 2)
    assert not deltas[-1]


@pytest.mark.parametrize("difference", [
    "floor", "boss", "waves", "effects", "optional_buffs", "weaknesses",
    "empty_weaknesses", "unrecognized_weaknesses", "missing_key", None,
])
def test_calibration_requires_matching_floor_and_verified_intel(pool, difference):
    entries, nodes, teams = pool
    intel = EnemyIntel(boss="史瓦罗", waves=((frozenset({"Fire", "Lightning"}),),), effects=("击破",))
    nodes[0] = replace(nodes[0], intel=intel, optional_buffs=("击破",))
    if difference in ("empty_weaknesses", "unrecognized_weaknesses"):
        weaknesses = frozenset() if difference == "empty_weaknesses" else frozenset({"Unknown"})
        nodes[0] = replace(nodes[0], weaknesses=weaknesses)
    context = dict(feedback.context("a", entries, nodes), floor=3)
    row = dict(context, intel_fingerprint=calibration.intel_fingerprint(nodes), outcome_status="confirmed_win", stars=3,
               intel={"weaknesses": [sorted(node.weaknesses) for node in nodes]},
               chosen_teams=[{"members": sorted(team)} for team in teams])
    if difference == "floor":
        context["floor"] = 4
    elif difference == "missing_key":
        del row["intel_fingerprint"]
    elif difference == "boss":
        nodes[0] = replace(nodes[0], intel=replace(intel, boss="深魇蝗灾"))
    elif difference == "waves":
        nodes[0] = replace(nodes[0], intel=replace(intel, waves=((frozenset({"Lightning"}),),)))
    elif difference == "effects":
        nodes[0] = replace(nodes[0], intel=replace(intel, effects=("追加攻击",)))
    elif difference == "optional_buffs":
        nodes[0] = replace(nodes[0], optional_buffs=("欢愉",))
    elif difference == "weaknesses":
        nodes[0] = replace(nodes[0], weaknesses=frozenset({"Ice"}))
    expected = {} if difference else {(i, team): 2 for i, team in enumerate(teams)}
    assert calibration.adjustments([row], context, nodes) == expected

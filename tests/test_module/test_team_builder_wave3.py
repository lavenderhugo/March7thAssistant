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
    wins = [dict(rows[0], outcome_status="confirmed_win", failure_reason=None, node_scores=[3525, 3500],
                 attempt=i) for i in range(6)]
    assert not adjust(wins, context, nodes)  # 未提供当前楼层
    deltas = adjust(wins, dict(context, floor=3), nodes)
    assert deltas == {calibration.lineup(best): calibration.Win(None)}
    calibrated = _choose(entries, nodes, solver, None, (), {}, deltas=deltas)
    assert calibrated.teams[1].score == best.teams[1].score
    assert calibrated.teams[1].rank_score == pytest.approx(best.teams[1].rank_score + 2)
    assert "本地实战校准 +2.0" in calibrated.teams[1].reasons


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
    assert len(deltas[-1]) == 1
    assert set(deltas[-1].values()) == {calibration.Win(None)}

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
    row = dict(context, intel_fingerprint=calibration.intel_fingerprint(nodes), outcome_status="confirmed_win", room=2, stars=3,
               run_id=feedback.runs.new_run_id(), attempt=1, timestamp=feedback.time(),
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
    expected = {} if difference else {tuple(teams): calibration.Win(None)}
    assert calibration.adjustments([row], context, nodes) == expected


@pytest.mark.parametrize("mode", [Mode.PF, Mode.AS])
@pytest.mark.parametrize("room", [1, 2])
def test_audit_joint_loss(pool, mode, room):
    entries, nodes, teams = pool
    nodes = [replace(n, mode=mode) for n in nodes]
    context = dict(feedback.context("a", entries, nodes), floor=3)
    row = dict(context, intel_fingerprint=calibration.intel_fingerprint(nodes), outcome_status="confirmed_loss",
               failure_reason="unknown", room=room, node_scores=None, timestamp=feedback.time(),
               run_id=feedback.runs.new_run_id(), attempt=1,
               intel={"weaknesses": [sorted(node.weaknesses) for node in nodes]},
               chosen_teams=[{"members": sorted(team)} for team in teams])
    assert not calibration.adjustments([row], context, nodes)
    row["failure_reason"] = "character_death"
    key = room - 1, teams[room - 1]
    assert calibration.adjustments([row, row], context, nodes) == {key: -2}
    assert not calibration.adjustments([dict(row, timestamp=0)], context, nodes)


def test_audit_history(pool, tmp_path, monkeypatch):
    entries, nodes, _ = pool
    path = tmp_path / "history.json"
    game = SimpleNamespace(floor=3, attempt=1, room=2, outcome="confirmed_loss", failure_reason="unknown",
                           check_team_owner=lambda: None, node_scores=(1500, 2400), cycles=None, stars=None)
    context = feedback.context("a", entries, nodes)
    result = DisjointTeamSolver().solve_nodes(entries, nodes)[0]
    record = feedback.decision(context, game, nodes, result, [1, 1])
    record["intel_fingerprint"] = calibration.intel_fingerprint(nodes)
    feedback.save(path, record, game)
    game.stars = 1
    feedback.save(path, record, game)
    data = json.loads(path.read_text(encoding="utf-8"))
    row, = data["records"]
    assert row["stars"] == 1
    for version in (None, True, 0, 2):
        path.write_text(json.dumps(dict(data, schema_version=version)), encoding="utf-8")
        assert not feedback.history(path, "a")
    data["records"] = [row, dict(row, extra="ignored"), dict(row, attempt=2, extra="\ud800"),
                       dict(row, attempt=3, timestamp=feedback.time()-86400),
                       dict(row, attempt=4, timestamp=feedback.time()+3600)]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert feedback.history(path, "a") == [row]
    assert calibration.adjustments([row], context, nodes) == {
        (0, frozenset(row["chosen_teams"][0]["members"])): -2}
    feedback.save(path, dict(record, attempt=2), game)
    assert len(feedback.history(path, "a")) == 2
    from unittest.mock import Mock
    warning = Mock()
    monkeypatch.setattr(feedback.log, "warning", warning)
    monkeypatch.setattr(feedback, "atomic_json", Mock(side_effect=ValueError("bad JSON")))
    feedback.save(path, record, game)
    warning.assert_called_once()
    feedback.save(path, dict(record, build_sha="\ud800"), game)
    assert warning.call_count == 2
    from utils.pause import RunStopRequested
    game.check_team_owner = Mock(side_effect=RunStopRequested())
    with pytest.raises(RunStopRequested):
        feedback.save(path, record, game)
    game.check_team_owner = Mock(side_effect=ValueError("conflict"))
    with pytest.raises(ValueError, match="conflict"):
        feedback.save(path, record, game)


@pytest.mark.parametrize("cause", [None, "cycle_timeout"])
def test_p3_retry_keeps_competitive_core(pool, cause):
    entries, nodes, previous = pool
    entries[8] = RosterEntry(load_catalog().resolve("Arlan"), level=40)
    nodes = [replace(node, mode=Mode.MOC) for node in nodes]
    solver = DisjointTeamSolver()
    result = _choose(entries, nodes, solver, 2, previous, {2: previous[1]}, cause=cause)
    cold = solver.solve_nodes(entries, [replace(nodes[0], locked_ids=previous[0]),
                                        replace(nodes[1], locked_ids={"Arlan"})])[0]
    assert result.rank_score > cold.rank_score + 6
    assert result.teams[0].groups == previous[0]
    assert result.teams[1].groups == previous[1] - {"Lingsha"} | {"Aventurine"}
    assert not result.teams[0].groups & result.teams[1].groups


@pytest.mark.parametrize("mode", [Mode.MOC, Mode.PF, Mode.AS])
def test_p3_recall(pool, tmp_path, monkeypatch, mode):
    entries, nodes, _ = pool
    nodes = [replace(n, mode=mode) for n in nodes]
    now = 1900000000
    monkeypatch.setattr(feedback, "time", lambda: now)
    context = dict(feedback.context("a", entries, nodes), floor=3)
    game = SimpleNamespace(floor=3, attempt=1, room=2, outcome="confirmed_win", duration_s=55.25,
                           failure_reason=None, check_team_owner=lambda: None, node_scores=(3500, 3500),
                           cycles=None, stars=3)
    path = tmp_path / "test.battles.json"
    solver = DisjointTeamSolver()
    best, other = solver.solve_nodes(entries, nodes, top_k=2)
    record = feedback.decision(context, game, nodes, best, [1, 1])
    record["intel_fingerprint"] = calibration.intel_fingerprint(nodes)
    feedback.save(path, record, game)
    row, = feedback.history(path, "a")
    assert row["duration_s"] == 55.25
    legacy = row.copy()
    del legacy["duration_s"]
    assert feedback.recent_records([legacy], "a")[0]["duration_s"] is None
    for bad in (-1, True, "5", float("inf"), float("nan")):
        assert not feedback.recent_records([dict(row, duration_s=bad)], "a")

    def adjust(**changes):
        return calibration.adjustments([dict(row, **changes)], context, nodes)

    loss = dict(outcome_status="confirmed_loss", room=1, failure_reason="character_death")
    assert adjust(**loss, timestamp=now-86399)
    assert not adjust(**loss, timestamp=now-86400)
    for changes in (dict(room=1), dict(failure_reason="execution_error"), dict(outcome_status="settlement_unconfirmed"),
                    dict(timestamp=now-604800), dict(floor=4), dict(intel_fingerprint="other"),
                    dict(roster_fingerprint="other"), dict(catalog_version="other"), dict(account_fingerprint="b")):
        assert not adjust(**changes)
    if mode == Mode.AS:
        assert not adjust(node_scores=[3500, 1999])
    assert not adjust(chosen_teams=[row["chosen_teams"][0]] * 2)
    deltas = adjust(timestamp=now-604799)
    assert 4 <= calibration.calibrate(best, deltas).rank_score - best.rank_score <= 6.000001
    assert calibration.calibrate(other, deltas) == other
    fast = dict(row, attempt=2, duration_s=25, chosen_teams=[
        dict(members=[x.id for x in t.members]) for t in other.teams])
    deltas = calibration.adjustments([row, fast], context, nodes)
    tied = replace(other, teams=(replace(other.teams[0], rank_adjustment=other.teams[0].rank_adjustment
                                         + best.rank_score - other.rank_score), other.teams[1]))
    for gap in (0, 1):
        first = replace(tied.teams[0], rank_adjustment=tied.teams[0].rank_adjustment - gap)
        faster = replace(tied, teams=(first, tied.teams[1]))
        monkeypatch.setattr(solver, "solve_nodes", lambda *a, **kw: [best, faster])
        chosen = _choose(entries, nodes, solver, None, (), {}, deltas=deltas)
        assert calibration.lineup(chosen) == calibration.lineup(other)
        assert chosen.rank_score - faster.rank_score == pytest.approx(6)


def test_p3_recall_outside_shortlist_respects_constraints(pool, monkeypatch):
    entries, nodes, _ = pool
    solver = DisjointTeamSolver()
    best, other = solver.solve_nodes(entries, nodes, top_k=2)
    key = calibration.lineup(best)
    monkeypatch.setattr(solver, "solve_nodes", lambda *a, **kw: [other])
    result = _choose(entries, nodes, solver, None, (), {}, deltas={key: calibration.Win(None)})
    assert calibration.lineup(result) == key
    from module.team_builder.solver import recall_lineup
    assert not recall_lineup(entries, nodes, (key[0], key[0]))
    assert not recall_lineup(entries, [replace(nodes[0], excluded_ids=key[0]), nodes[1]], key)
    assert not recall_lineup(entries, [replace(nodes[0], locked_ids=key[1]), nodes[1]], key)

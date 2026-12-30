"""Public catalog + synthetic settlement replays. No user exports or game client."""
from dataclasses import asdict, replace
from unittest.mock import Mock

import pytest

from module.team_builder import (
    Element, EncounterConfig, Mode, RosterEntry, TeamBuilderService, TeamRequest, load_catalog,
)
from module.team_builder.catalog import CONFIG, DIRECTORY
from module.team_builder.experience import BattleRecord, ExperienceStore
from module.team_builder import experience, solver
from tasks.challenge import settlement
from utils import paths
from utils.data_files import atomic_json


def ids(names):
    return tuple(sorted(names.split()))


LOSS = ids("Acheron Jiaoqiu Kafka Gallagher"), ids("Firefly Fugue Himeko Lingsha")
WIN = ids("Acheron Jiaoqiu SilverWolf Gallagher"), ids("Firefly Fugue RuanMei Lingsha")
OWNER = ("123", "cn")


@pytest.fixture(scope="module")
def catalog():
    return load_catalog()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "_layout", paths.select(tmp_path))
    return ExperienceStore(OWNER)


def replay(catalog, store, mode=Mode.PF):
    keys = sorted(set(sum(LOSS + WIN, ())) | {"Pela"})
    roster = tuple(RosterEntry(catalog.characters[k]) for k in keys)
    return TeamRequest(roster, (EncounterConfig(mode=mode, level=4),) * 2, experience_store=store)


def battle(catalog, request, combo, lines, attempt=1, node=2):
    mode = request.encounters[0].mode
    outcome = settlement.parse(lines, mode=mode, node=node)
    teams = tuple(Mock(members=[m for m in request.roster if m.id in members]) for members in combo)
    return BattleRecord.from_result("run", attempt, catalog.version, request, teams, outcome, node)


def pf(catalog, request, win):
    lines = (["挑战成功", "积分34080", "节点一11200", "节点二22880"] if win else
             ["挑战失败", "积分26360", "节点一14240", "节点二12120"])
    return battle(catalog, request, WIN if win else LOSS, lines + ["获得30000分"], 2 if win else 1)


def constrained_pf(catalog, store, weaknesses):
    req = replay(catalog, store)
    # Preserve the two real substitution choices and remove unrelated alternatives.
    configs = tuple(replace(c, locked_ids=frozenset(LOSS[i]) & frozenset(WIN[i]),
                            excluded_ids=frozenset(m.id for m in req.roster) - set(LOSS[i] + WIN[i]),
                            weaknesses=weaknesses if not i else frozenset())
                    for i, c in enumerate(req.encounters))
    return replace(req, encounters=configs)


def lineup(plan):
    return tuple(tuple(m.id for m in t.members) for t in plan.teams)


def test_pf_replay_before_pruning(catalog, store, monkeypatch):
    request = constrained_pf(catalog, store, frozenset())
    assert store.save(pf(catalog, request, False))
    assert store.save(pf(catalog, request, True))
    history = store.recall(request, catalog.version)
    assert history.wins == [WIN]
    assert history.delta(0, LOSS[0]) > history.delta(0, WIN[0])
    assert sum(history.delta(i, t) for i, t in enumerate(WIN)) > sum(
        history.delta(i, t) for i, t in enumerate(LOSS))
    assert history.best == {0: LOSS[0], 1: WIN[1]}
    # Drop every normal beam candidate and top-40 option. Only retained history can enter joint().
    monkeypatch.setattr(solver.Node, "search", lambda self: None)
    monkeypatch.setattr(solver.Node, "options", lambda self: [])
    assert lineup(TeamBuilderService(catalog).plan(request)) == WIN


def test_pf_recombination(catalog, store):
    req = constrained_pf(catalog, store, frozenset({Element.Lightning, Element.Quantum}))
    service = TeamBuilderService(catalog)
    assert lineup(service.plan(req)) == WIN
    assert store.save(pf(catalog, req, False))
    assert store.save(pf(catalog, req, True))
    assert lineup(service.plan(req)) == (LOSS[0], WIN[1])
    assert store.records()[0].rooms[0].score + store.records()[1].rooms[1].score == 37120
    assert store.clear()
    assert lineup(service.plan(req)) == WIN


def test_improved_rooms_return_to_joint_pool(catalog, store, monkeypatch):
    request = replay(catalog, store)
    store.save(pf(catalog, request, False))
    store.save(pf(catalog, request, True))
    history = store.recall(request, catalog.version)
    nodes = [solver.HistoryNode(request.roster, config, catalog, True, set(), history=history, index=i)
             for i, config in enumerate(request.encounters)]
    start, target = [], []
    for i, node in enumerate(nodes):
        node.pinned.clear()
        initial = tuple(node.positions[k] for k in (WIN[0], LOSS[1])[i])
        improved = tuple(node.positions[k] for k in (LOSS[0], WIN[1])[i])
        node.candidates.clear()
        monkeypatch.setattr(node, "rank", lambda team, best=improved: 10 if team == best else 0)
        node.insert(initial)
        start.append(initial)
        target.append(improved)
    monkeypatch.setattr(solver.Node, "options", lambda self: [])
    assert solver.improve(nodes, start) == target
    assert solver.joint(nodes) == target


def test_recall_respects_constraints(catalog, store):
    request = replay(catalog, store)
    store.save(pf(catalog, request, True))
    history = store.recall(request, catalog.version)
    for config in (replace(request.encounters[0], locked_ids={"Pela"}),
                   replace(request.encounters[0], excluded_ids={"SilverWolf"})):
        node = solver.HistoryNode(request.roster, config, catalog, True, set(), history=history, index=0)
        assert not node.pinned
    roster = tuple(replace(m, cone_empty=True) if m.id == "SilverWolf" else m for m in request.roster)
    plan = TeamBuilderService(catalog).plan(replace(request, roster=roster))
    assert plan.teams and all(not m.cone_empty for team in plan.teams for m in team.members)


def test_build_and_room_scope(catalog, store):
    req = replay(catalog, store)
    store.save(pf(catalog, req, True))
    original = store.recall(req, catalog.version)
    for key in ("Pela", "Firefly"):
        roster = tuple(replace(m, stats=(("spd", 101),)) if m.id == key else m for m in req.roster)
        history = store.recall(replace(req, roster=roster), catalog.version)
        assert (history == original) == (key == "Pela")
        assert history.delta(0, WIN[0]) == original.delta(0, WIN[0])
    for change in (dict(weaknesses={Element.Fire}), dict(season_id="next"), dict(level=3)):
        different = replace(req, encounters=(replace(req.encounters[0], **change), req.encounters[1]))
        history = store.recall(different, catalog.version)
        assert not history.wins and history.best == {1: WIN[1]}


def test_auto_team_history_respects_season_and_recency(catalog, store, monkeypatch):
    from tasks.challenge import auto_team

    now = 1_800_000_000
    monkeypatch.setattr(experience, "time", lambda: now)
    req = replay(catalog, store)
    weaknesses = frozenset({Element.Fire})
    req = replace(req, encounters=tuple(replace(c, weaknesses=weaknesses) for c in req.encounters))
    recent_record = pf(catalog, req, True)
    legacy = asdict(replace(recent_record, attempt=1))
    del legacy["recorded_at"]
    atomic_json(store.path, {"schema": 1, "records": [legacy]})
    assert store.save(recent_record)
    confirmed = replace(req, encounters=tuple(replace(c, season_id="current") for c in req.encounters))
    assert store.save(replace(pf(catalog, confirmed, True), attempt=3))

    monkeypatch.setattr(auto_team, "cfg", Mock(get_value=lambda *_: True))
    monkeypatch.setattr(auto_team, "load_snapshot", lambda _: (OWNER, req.roster))
    monkeypatch.setattr(auto_team, "verify_owner", lambda owner: owner)
    monkeypatch.setattr(auto_team.weakness, "detect", lambda *_: (weaknesses,) * 2)
    camera = Mock(take_screenshot=Mock(return_value=(object(),)))
    state = auto_team.AutoTeam(Mode.PF, TeamBuilderService(catalog), catalog, level=4)

    auto_team.prepare_auto_teams(state, camera)
    recent = store.recall(state.request, catalog.version)
    assert recent.wins == [WIN] and recent.delta(1, WIN[1]) > 0

    now += 45 * 24 * 60 * 60
    auto_team.prepare_auto_teams(state, camera)
    assert {c.season_id for c in state.request.encounters} == {""}
    assert store.recall(state.request, catalog.version) == experience.History()
    assert state.plan == state.provider.plan(replace(state.request, experience_store=None))

    for season in ("different", "current"):
        state = auto_team.AutoTeam.create("purefiction", season_id=season)
        state.level = 4
        auto_team.prepare_auto_teams(state, camera)
        assert {c.season_id for c in state.request.encounters} == {season}
        history = store.recall(state.request, catalog.version)
        if season == "current":
            assert history.wins == [WIN] and history.delta(1, WIN[1]) > 0
        else:
            assert history == experience.History()


def test_semantic_version(tmp_path, catalog):
    folder = tmp_path / "team_builder"
    folder.mkdir()
    for newline in ("\r\n", "\n"):
        for src in [CONFIG / "character_names.json", *DIRECTORY.glob("*.json")]:
            dst = (folder if src.parent == DIRECTORY else tmp_path) / src.name
            dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8", newline=newline)
        assert load_catalog(folder).version == catalog.version


@pytest.mark.parametrize("node", [1, 2])
def test_moc_only_played_rooms(catalog, store, node):
    req = replay(catalog, store, Mode.MOC)
    assert store.save(battle(catalog, req, WIN, ["战斗失败"], node=node))
    history = store.recall(req, catalog.version)
    assert len(store.records()[0].rooms) == node
    if node == 1:
        assert history.delta(0, WIN[0]) < 0 and history.delta(1, WIN[1]) == 0.
    else:
        assert history.delta(0, WIN[0]) > 0 > history.delta(1, WIN[1])


def test_as_boss_scores(catalog, store):
    req = replay(catalog, store, Mode.AS)
    lines = ["挑战结束", "击败2个首领", "积分5100", "节点一3500", "节点二1600"]
    assert store.save(battle(catalog, req, WIN, lines))
    history = store.recall(req, catalog.version)
    assert history.delta(0, WIN[0]) > 0 > history.delta(1, WIN[1])
    assert not history.wins


def test_as_final_loss_without_node_scores_assigns_no_feedback(catalog, store):
    req = replay(catalog, store, Mode.AS)
    lines = ["挑战失败"]
    outcome = settlement.parse(lines, mode=Mode.AS, node=2)
    assert outcome.state == "confirmed_loss" and not outcome.scores and not outcome.conflict
    assert not store.save(battle(catalog, req, WIN, lines))
    assert not store.records()
    assert store.recall(req, catalog.version) == experience.History()

    scored = battle(catalog, req, WIN, ["挑战失败", "积分5100", "节点一1600", "节点二3500"])
    assert store.save(scored)
    expected = store.recall(req, catalog.version)
    assert expected.delta(0, WIN[0]) < 0 < expected.delta(1, WIN[1])
    legacy = replace(scored, attempt=2, rooms=(
        replace(scored.rooms[0], cleared=True, score=None),
        replace(scored.rooms[1], cleared=False, score=None),
    ))
    atomic_json(store.path, {"schema": 1, "records": [asdict(scored), asdict(legacy)]})
    assert store.recall(req, catalog.version) == expected


@pytest.mark.parametrize("lines", [None, [], ["挑战成功", "挑战失败"],
                                  ["挑战成功", "积分26360", "获得30000分"],
                                  ["挑战失败", "积分26360", "节点一14240", "节点二22222"]])
def test_uncertain_never_saved(catalog, store, lines):
    req = replay(catalog, store)
    assert not store.save(battle(catalog, req, WIN, lines))
    assert not store.path.exists() and not store.recall(req, catalog.version).adjustments


def test_dedup_isolation_disable_clear_and_corruption(catalog, store):
    req = replay(catalog, store)
    service = TeamBuilderService(catalog)
    baseline = service.plan(replace(req, experience_store=None))
    assert service.plan(req) == baseline
    record = pf(catalog, req, True)
    assert store.save(record)
    history = store.recall(req, catalog.version)
    assert not store.save(record) and store.recall(req, catalog.version) == history
    for other in (ExperienceStore(("456", "cn")), ExperienceStore(("123", "global")),
                  ExperienceStore(OWNER, enabled=False)):
        assert not other.records()
        assert service.plan(replace(req, experience_store=other)) == baseline
    files = [paths.layout().root / "manual.yaml", paths.layout().root / "exports/characters.json"]
    for path in files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("保留", encoding="utf-8")
    assert store.clear() and not store.records() and service.plan(req) == baseline
    assert all(p.read_text(encoding="utf-8") == "保留" for p in files)
    for bad in ("{", '{"schema":1,"records":[{}]}', " " * (8 * 1024 * 1024 + 1)):
        store.path.write_text(bad, encoding="utf-8")
        assert service.plan(req) == baseline
        assert not store.save(record)


def test_cap_decay_and_shrinkage(catalog, store):
    req = replay(catalog, store, Mode.MOC)
    loss = battle(catalog, req, WIN, ["挑战失败"], node=1)
    win = battle(catalog, req, WIN, ["挑战成功"], attempt=2)
    store.save(loss)
    assert -6 < store.recall(req, catalog.version).delta(0, WIN[0]) < 0
    store.save(win)
    assert store.recall(req, catalog.version).delta(0, WIN[0]) > 0
    for attempt in range(3, 102):
        assert store.save(replace(win, attempt=attempt))
    assert len(store.records()) == 100 and store.records()[0].attempt == 2
    assert 2 < store.recall(req, catalog.version).delta(0, WIN[0]) <= 6


def test_automatic_settlement_opt_in(catalog, store, monkeypatch):
    from module.accounts.layers import make_shared_state_claim
    from module.team_builder import snapshots
    from tasks.challenge import auto_team

    config = {}
    owner = make_shared_state_claim(*OWNER)
    req = replay(catalog, store)
    monkeypatch.setattr(auto_team, "cfg", Mock(get_value=config.get))
    monkeypatch.setattr(auto_team, "load_snapshot", lambda _: (owner, req.roster))
    monkeypatch.setattr(snapshots, "current_owner", lambda: OWNER)
    monkeypatch.setattr(auto_team.weakness, "detect", lambda *_: (frozenset({Element.Fire}),) * 2)
    result = settlement.parse(["挑战成功", "积分34080", "节点一11200", "节点二22880"], mode=Mode.PF)
    monkeypatch.setattr(settlement, "capture", lambda *_: result)
    state = auto_team.AutoTeam.create("purefiction")
    camera = Mock(take_screenshot=Mock(return_value=(object(),)))
    assert state.prepare(camera, True)
    state.node = 2
    assert state.settle(camera) and not store.path.exists()
    config["team_builder_learning_enable"] = True
    assert state.prepare(camera, True)
    assert state.settle(camera)
    record, = store.records()
    assert record.attempt == 2 and record.run_id == state.run_id
    assert [r.score for r in record.rooms] == [11200, 22880]
    assert state.prepare(camera, True)
    monkeypatch.setattr(snapshots, "current_owner", lambda: ("456", "cn"))
    assert state.settle(camera) and store.records() == [record]


def test_history_controls(catalog, store, qtbot, monkeypatch):
    from PySide6.QtWidgets import QWidget
    from app import challenge_config_dialog as ui
    from module.accounts import layers
    from module.localization import tr

    store.save(pf(catalog, replay(catalog, store), True))
    monkeypatch.setattr(layers, "current_owner", lambda: OWNER)
    monkeypatch.setattr(ui, "cfg", Mock(get_value={}.get))
    parent = QWidget()
    parent.resize(952, 635)
    qtbot.addWidget(parent)
    dialog = ui.ChallengeConfigDialog("test", "purefiction", 4, parent)
    assert dialog.history_row.isHidden() and not dialog.learning.isChecked()
    dialog.auto_team.setChecked(True)
    dialog.learning.setChecked(True)
    assert dialog.values()["team_builder_learning_enable"]
    assert dialog.history_count.text() == tr("本机有效战绩 {count} 条").format(count=1)
    confirm = Mock()
    confirm.return_value.exec.side_effect = [False, True]
    monkeypatch.setattr(ui, "MessageBox", confirm)
    dialog.clear_history.click()
    assert store.records()
    dialog.clear_history.click()
    assert not store.records()
    assert dialog.history_count.text() == tr("本机有效战绩 {count} 条").format(count=0)


def test_missing_pf_split_never_assigns_team_credit(catalog, store):
    req = replay(catalog, store)
    assert store.save(battle(catalog, req, WIN, ["挑战成功"]))
    history = store.recall(req, catalog.version)
    assert history.wins == [WIN] and not history.best
    assert history.delta(0, WIN[0]) == history.delta(1, WIN[1]) == 0.
    assert not store.save(battle(catalog, req, LOSS, ["挑战失败", "节点一14240", "积分26360"], 2))


def test_concurrent_saves_preserve_distinct_attempts(catalog, store):
    from concurrent.futures import ThreadPoolExecutor

    record = pf(catalog, replay(catalog, store), True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(store.save, [replace(record, attempt=i) for i in (1, 2, 1)]))
    assert sum(results) == 2
    assert {r.attempt for r in store.records()} == {1, 2}

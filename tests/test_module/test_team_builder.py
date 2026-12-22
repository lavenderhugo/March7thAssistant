import json
from dataclasses import replace
from statistics import mean
from time import perf_counter

import pytest

from module.team_builder import (
    Catalog, DisjointTeamSolver, EncounterConfig, Mode, RosterEntry, challenge_config,
    load_catalog, load_roster, recommend, score_team,
)
from module.team_builder.catalog import CATALOG, NAMES, PORTRAITS, SKINS, read_json
from module.team_builder.scoring import sp_economy, synergy
from tests.test_tasks.test_purefiction_settlement import challenge
from tools.sync_team_catalog import merge


@pytest.fixture(scope="module")
def catalog():
    return load_catalog()


@pytest.fixture(scope="module")
def roster(catalog):
    return [RosterEntry(s) for s in catalog.specs.values()]


def pick(catalog, names):
    return [RosterEntry(catalog.resolve(k)) for k in names.split()]


def test_tc01_deterministic(roster):
    e = EncounterConfig(weaknesses={"Fire"})
    first = recommend(roster, e)
    assert len(first) == 5
    for _ in range(4):
        assert recommend(roster, e) == first


def test_tc02_sustain(roster):
    for team in recommend(roster[:18], EncounterConfig(), 100):
        assert 1 <= sum("SUSTAIN" in c.spec.roles for c in team.members) <= 2
    assert not recommend([c for c in roster if "SUSTAIN" not in c.spec.roles], EncounterConfig())


def test_tc03_sustainless(roster):
    assert recommend(roster[:4], EncounterConfig(allow_sustainless=True))


def test_tc04_lock(roster):
    e = EncounterConfig(locked_ids={"Arlan"}, excluded_ids={"FireflySpringMissive"})
    teams = recommend(roster, e)
    assert teams
    for team in teams:
        assert len(team.members) == 4 and "Arlan" in team.groups and "Firefly" not in team.groups
    for ids in ({"Firefly"}, {"CaelumImaginary", "StelleRemembrance"}):
        with pytest.raises(ValueError):
            recommend(roster, replace(e, locked_ids=ids))


def test_tc05_aliases(catalog):
    for skin, base in SKINS.items():
        assert catalog.resolve(skin).id == base
    assert catalog.resolve("阮·梅") == catalog.resolve("阮•梅") == catalog.resolve("Ruan Mei")
    for pair in ("CaelumImaginary StelleRemembrance", "March7th March7thImaginary", "Firefly FireflySpringMissive"):
        assert not recommend(pick(catalog, pair + " Bailu Saber"), EncounterConfig())


def test_tc06_synergy(catalog):
    def points(keys):
        return synergy([c.spec for c in pick(catalog, keys)])[0]

    assert points("Firefly RuanMei StelleImaginary Gallagher") == 100
    assert points("Arlan Asta Hanya Bailu") == 20
    assert points("Bailu Natasha") == 5
    assert points("Arlan Saber") == 8
    assert points("Arlan Saber Robin") == 20
    assert points("Kafka BlackSwan") == 67


def test_tc07_sp():
    assert sp_economy(.5) == (97.5, "SP-Positive")
    assert sp_economy(.49)[1] == sp_economy(0)[1] == "SP-Neutral"
    assert sp_economy(-1) == (65, "SP-Negative")


def test_tc08_mode(catalog):
    pool = pick(catalog, "Arlan Asta Hanya Bailu Saber")
    for i, scores in [(0, {"PF": 100, "AS": 50}), (4, {"PF": 50, "AS": 100})]:
        pool[i] = replace(pool[i], spec=replace(pool[i].spec, mode_scores=scores))
    for mode, expected, weights in [(Mode.PF, "Arlan", (.15, .25, .15, .15, .30)),
                                    (Mode.AS, "Saber", (.2, .25, .25, .1, .2))]:
        team = recommend(pool, EncounterConfig(mode, locked_ids={"Asta", "Hanya", "Bailu"}))[0]
        assert expected in team.groups
        assert team.score == pytest.approx(sum(x*y for x, y in zip(team.components.values(), weights)))


def test_tc09_nodes(roster):
    solver = DisjointTeamSolver()
    e = EncounterConfig()
    for sizes in ((4, 4), (4, 4, 4), (4, 4, 1)):
        result = solver.solve_nodes(roster, [replace(e, team_size=n) for n in sizes])[0]
        assert tuple(len(t.members) for t in result.teams) == sizes
        assert len(set.union(*(set(t.groups) for t in result.teams))) == sum(sizes)
        assert len({c.id for t in result.teams for c in t.members}) == sum(sizes)
    assert not solver.solve_nodes(roster[:7], [e, e]) and solver.diagnostic


def test_tc10_performance(roster):
    pool = roster[:50]
    a, b = EncounterConfig(weaknesses={"Fire"}), EncounterConfig(weaknesses={"Wind"})
    for label, run, limit in [
        ("single", lambda: recommend(pool, a), 150),
        ("double", lambda: DisjointTeamSolver().solve_nodes(pool, [a, b]), 300),
    ]:
        samples = []
        for _ in range(20):
            start = perf_counter()
            assert run()
            samples.append((perf_counter() - start) * 1000)
        p95 = sorted(samples)[18]
        print(f"{label} p95={p95:.2f} mean={mean(samples):.2f} ms")
        assert p95 < limit


def test_tc11_adapter(tmp_path, catalog, challenge, caplog):
    path = tmp_path / "characters.json"
    assert not load_roster(path)
    for bad in ("{", "null", "[]", '{"schema_version":2}'):
        path.write_text(bad, encoding="utf-8")
        assert not load_roster(path)
    rows = [None, {}, {"name": "未知"}, {"name": "三月七", "path": "巡猎", "level": 75},
            {"name": "昵称", "path": "同谐", "is_trailblazer": True, "level": 80},
            {"name": "阮•梅", "level": 80, "eidolon": 2, "light_cone": {"level": 80},
             "skills": [{"type": "普攻", "level": 3, "max_level": None}, {"level": 10, "max_level": 10}]}]
    rows.append({"name": "流萤「春日手信」", "level": 80})
    rows += [{"name": c.spec.name_zh, "level": 80} for c in pick(
        catalog, "Gallagher Bailu Saber Arlan Hanya Asta Natasha Kafka")]
    path.write_text(json.dumps({"schema_version": 1, "characters": rows}), encoding="utf-8")
    pool = load_roster(path, catalog)
    assert len(pool) == 12 and "跳过" in caplog.text
    assert pool[0].id == "March7thImaginary" and pool[1].id == "StelleImaginary"
    assert load_roster(path, catalog, gender="Caelum")[1].id == "CaelumImaginary"
    assert (pool[2].trace_ratio, pool[2].lc_score, pool[2].eidolon) == (.75, 1, 2)
    e = EncounterConfig()
    teams = [score_team([pool[i] for i in indices], e)
             for indices in ((1, 2, 3, 4), (0, 5, 6, 7), (8, 9, 10, 11))]
    from module.team_builder import MultiNodeRecommendation
    result = MultiNodeRecommendation(tuple(teams), 0, 0)
    config = challenge_config(result, "PF")
    assert config["purefiction_team1"][2:] == [["FireflySpringMissive", -1], ["Gallagher", 0]]
    runner = challenge.instance.stellar
    runner.enabled = True
    runner.challenge.level_range = (1, runner.highest_level)
    runner.challenge.team1, runner.challenge.team2, runner.team3 = config.values()
    runner.validate_teams()
    assert not challenge_config(replace(result, teams=(teams[0], teams[0])), "PF")


def test_tc12_catalog(catalog):
    names = read_json(NAMES)
    records = read_json(CATALOG)
    assert len(catalog.specs) == 97 and len(SKINS) == 10
    assert set(records) | SKINS.keys() == names.keys() == {p.stem for p in PORTRAITS.glob("*.png")}
    assert all(catalog.resolve(k).id == SKINS.get(k, k) for k in names)
    assert sum(bool(s.synergy_partners) for s in catalog.specs.values()) >= 40
    fact = dict(name="景元", path="Mage", element="Thunder", rarity=5)
    merged = merge({"JingYuan": "景元"}, {"JingYuan": records["JingYuan"]},
                   {"1": fact}, {"1": dict(fact, name="Jing Yuan")})
    assert merged["JingYuan"] == records["JingYuan"]
    records["Arlan"]["roles"] = ["bad"]
    with pytest.raises(ValueError):
        Catalog(records, names)


def test_solver_keeps_top_twenty_before_diversifying(catalog):
    pool = pick(catalog, "Argenti Aventurine Castorice Sampo StellePreservation Gallagher AeonAha "
                         "Tingyun MortenaxBlade Gilgamesh StelleImaginary Cerydra Lingsha Yukong Natasha SilverWolf")
    nodes = [EncounterConfig(Mode.PF), EncounterConfig(Mode.AS)]
    first, second = [recommend(pool, node, 20) for node in nodes]
    expected = max((round(a.score + b.score, 8), min(a.score, b.score))
                   for a in first for b in second if a.groups.isdisjoint(b.groups))
    result = DisjointTeamSolver().solve_nodes(pool, nodes)[0]
    assert (result.total_score, result.min_node_score) == expected


def test_manual_facts_when_source_lags():
    records = read_json(CATALOG)
    manual = dict(records["Arlan"], manual_facts=True)
    names = {"Arlan": "阿兰"}
    assert merge(names, {"Arlan": manual}, {}, {}) == {"Arlan": manual}
    with pytest.raises(ValueError):
        merge(names, {"Arlan": records["Arlan"]}, {}, {})


def test_explicit_gender_overrides_custom_nickname(catalog):
    assert catalog.resolve("星", trailblazer=True, path="同谐", gender="Caelum").id == "CaelumImaginary"
    assert catalog.resolve("穹", trailblazer=True, path="记忆").id == "CaelumRemembrance"


def test_malformed_export_fields_are_skipped(tmp_path, catalog):
    path = tmp_path / "characters.json"
    rows = [dict(name="白露", level=70, skills={}),
            dict(name="流萤", level=75, skills=[dict(level=6, max_level=0)]),
            dict(name="佩拉", level=80, max_level=70),
            dict(name="景元", level=80)]
    path.write_text(json.dumps(dict(schema_version=1, characters=rows)), encoding="utf-8")
    assert [c.id for c in load_roster(path, catalog)] == ["JingYuan"]


def test_reject_ambiguous_catalog():
    records, names = read_json(CATALOG), read_json(NAMES)
    records["Asta"]["name_en"] = "Arlan"
    with pytest.raises(ValueError):
        Catalog(records, names)


def test_cli_missing_and_empty_roster(monkeypatch, capsys):
    from module.team_builder.__main__ import main

    monkeypatch.setattr("sys.argv", ["team_builder", "--roster", ""])
    with pytest.raises(SystemExit, match="2"):
        main()
    assert not capsys.readouterr().out


def test_reserve_locked_groups_before_ranking(catalog):
    pool = pick(catalog, "TheHerta Sushang Saber Boothill StellePreservation DanHengImbibitorLunae "
                         "Gallagher Misha RuanMei Gilgamesh")
    locked = EncounterConfig(locked_ids={"Gallagher", "Boothill", "TheHerta", "RuanMei"})
    solver = DisjointTeamSolver()
    assert solver.solve_nodes(pool, [locked, EncounterConfig()])
    assert not solver.solve_nodes(pool, [locked, locked]) and solver.diagnostic


def test_non_regular_input_is_rejected(tmp_path):
    import os
    import subprocess
    import sys

    if not hasattr(os, "mkfifo"):
        pytest.skip("本平台无命名管道")
    fifo = tmp_path / "characters.json"
    os.mkfifo(fifo)
    result = subprocess.run([sys.executable, "-m", "module.team_builder", "--roster", str(fifo)],
                            capture_output=True, timeout=3)
    assert result.returncode == 1 and not result.stdout and b"Traceback" not in result.stderr


def test_cli_output_passes_stellar_validation(monkeypatch, capsys, challenge):
    from ruamel.yaml import YAML
    from module.team_builder.__main__ import main

    runner = challenge.instance.stellar
    runner.enabled = True
    runner.challenge.level_range = (1, runner.highest_level)
    for mode, prefix in (("MOC", "forgottenhall"), ("PF", "purefiction"), ("AS", "apocalyptic")):
        monkeypatch.setattr("sys.argv", ["team_builder", "--mode", mode, "--demo", "--nodes", "3",
                                       "--weaknesses", "Fire,Ice", "Lightning", "Wind"])
        assert main() == 0
        config = YAML(typ="safe").load(capsys.readouterr().out)
        runner.challenge.team1, runner.challenge.team2, runner.team3 = (
            config[f"{prefix}_team{i}"] for i in (1, 2, 3))
        runner.validate_teams()


def test_main_team_recommend_from_outside_installation(tmp_path):
    import subprocess
    import sys

    script = CATALOG.parents[2] / "main.py"
    roster = tmp_path / "中文 卡池.json"
    rows = [{"name": name, "level": 80} for name in "流萤 忘归人 阮·梅 灵砂 乱破 椒丘 杰帕德".split()]
    rows.append(dict(name="星", path="同谐", is_trailblazer=True, level=80))
    roster.write_text(json.dumps(dict(schema_version=1, characters=rows), ensure_ascii=False), encoding="utf-8")
    data_dir = tmp_path / "uninitialized"
    command = [sys.executable, str(script), "--data-dir", str(data_dir), "--team-recommend"]
    result = subprocess.run([*command, "--team-roster", roster.name], cwd=tmp_path, capture_output=True,
                            encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    assert "StelleImaginary" in result.stdout and "阮·梅" in result.stdout
    assert not data_dir.exists()
    conflict = subprocess.run([*command, "--team-demo", "--team-roster", roster.name],
                              cwd=tmp_path, capture_output=True, timeout=30)
    assert conflict.returncode == 2


def test_no_weakness_is_neutral(catalog):
    encounter = EncounterConfig()
    traditional = pick(catalog, "Arlan Asta Hanya Bailu")
    implant = pick(catalog, "Firefly Asta Hanya Bailu")
    for team in (traditional, implant):
        assert score_team(team, encounter).components["weakness"] == 50
    ice = replace(encounter, weaknesses={"Ice"})
    assert score_team(traditional, ice).components["weakness"] == 0
    assert score_team(implant, ice).components["weakness"] == 65


def test_roster_report(tmp_path, catalog):
    import os
    from module.accounts.layers import make_shared_state_claim
    from module.team_builder import load_roster_report, roster_ownership

    path = tmp_path / "characters.json"
    partial = tmp_path / "characters.partial.json"
    for invalid in (path, tmp_path):
        assert load_roster_report(invalid, catalog).error
    for bad in (b"bad", b" " * 8388609, b'{"schema_version":2,"characters":[]}'):
        path.write_bytes(bad)
        assert load_roster_report(path, catalog).error
    uid = "123456789"
    data = dict(schema_version=1, characters=[dict(name="流萤", level=80, warnings=["test"]), {}],
                exported_at="2026-12-22T12:30:00+08:00", complete=False, failed=["test"],
                account_claim=make_shared_state_claim(uid, "cn"), account_uid_masked="1•••789")
    path.write_text(json.dumps(data), encoding="utf-8")
    partial.write_text("{}", encoding="utf-8")
    os.utime(path, (1, 1))
    report = load_roster_report(path, catalog)
    assert report.entries == load_roster(path, catalog) and len(report.entries) == 1
    assert report.exported_at == data["exported_at"] and report.account_uid_masked == "1•••789"
    assert report.has_newer_partial and report.failed == ["test"] and not report.complete
    assert report.skipped_count == report.warning_count == 1
    assert roster_ownership(report, uid) == "matched"
    assert roster_ownership(report, "123456788") == "mismatch"
    assert roster_ownership(report, None) == "unknown"
    path.write_text(json.dumps(dict(schema_version=1, complete=True, failed=[],
                                    characters=data["characters"][:1])), encoding="utf-8")
    os.utime(partial, (1, 1))
    report = load_roster_report(path, partial_path=partial)
    assert report.complete and not report.error and not report.has_newer_partial
    assert roster_ownership(report, uid) == "unknown"


@pytest.mark.parametrize("bound", [True, False])
def test_export_masked_account(tmp_path, monkeypatch, bound):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from module.accounts import runtime
    from module.accounts.layers import claim_matches
    from module import config
    from module.config import platform
    from tasks import character_export

    uid = "123456789"
    monkeypatch.setattr(character_export, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(config, "cfg", SimpleNamespace(bound_account=uid if bound else None, game_path="game"))
    monkeypatch.setattr(platform, "get_control_backend", lambda _: "local")
    login = Mock(return_value=int(uid))
    monkeypatch.setattr(runtime, "current_login", login)
    monkeypatch.setattr(runtime, "server_for_path", lambda _: "cn")
    output = tmp_path / "characters.json"
    exporter = character_export.CharacterExport(reader=object())
    exporter._save(str(output), True)
    text = output.read_text(encoding="utf-8")
    data = json.loads(text)
    assert uid not in text and data["account_uid_masked"] == "1•••789"
    assert data["schema_version"] == 1 and claim_matches(data["account_claim"], uid)
    if bound:
        login.assert_not_called()
    else:
        login.assert_called_once_with("game", strict=False)
    monkeypatch.setattr(runtime, "server_for_path", Mock(side_effect=OSError))
    exporter._save(str(output), False)
    assert "account_claim" not in json.loads(output.read_bytes())
    monkeypatch.setattr(platform, "get_control_backend", lambda _: "cloud")
    assert character_export._account_metadata() == {}


def test_skip_portrait_scan(monkeypatch):
    from unittest.mock import Mock
    from module.team_builder import catalog as source
    folder = Mock()
    folder.glob.return_value = []
    monkeypatch.setattr(source, "PORTRAITS", folder)
    assert load_catalog(require_portraits=False)
    folder.glob.assert_not_called()
    assert load_catalog() is None
    folder.glob.assert_called_once()


def test_small_file_read_budget(tmp_path):
    import tracemalloc
    path = tmp_path / "tiny.json"
    path.write_bytes(b" " * 2600 + b"[]")
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        before = tracemalloc.get_traced_memory()[0]
        assert read_json(path) == []
        assert tracemalloc.get_traced_memory()[1] - before < 1_000_000
    finally:
        if not tracing:
            tracemalloc.stop()


def test_static_preview_cache(tmp_path, monkeypatch):
    from module.team_builder import catalog as source
    records = tmp_path / "catalog.json"
    records.write_bytes(CATALOG.read_bytes())
    monkeypatch.setattr(source, "CATALOG", records)
    first = load_catalog(require_portraits=False)
    assert first is load_catalog(require_portraits=False)
    with pytest.raises(TypeError):
        first.specs["Firefly"].mode_scores[Mode.AS] = 0
    with pytest.raises(TypeError):
        first.index["foo"] = "Firefly"
    records.write_bytes(b"{}")
    assert load_catalog(require_portraits=False) is None
    records.write_bytes(CATALOG.read_bytes() + b" ")
    assert load_catalog(require_portraits=False).specs == first.specs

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
from module.team_builder.rosters import ROSTER_CACHE_TTL_SECONDS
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
    assert sp_economy(.5) == (100, "SP-Positive")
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
    assert (pool[2].trace_ratio, pool[2].lc_score, pool[2].eidolon) == (.75, .9, 2)
    assert pool[2].cone_details_unknown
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
    assert len(catalog.specs) == 99 and len(SKINS) == 9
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
    monkeypatch.setattr(runtime, "check_client", Mock())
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
    login.assert_called_once_with("game", strict=True)
    monkeypatch.setattr(runtime, "server_for_path", Mock(side_effect=OSError))
    with pytest.raises(OSError):
        exporter._save(str(output), False)
    assert output.read_text(encoding="utf-8") == text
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


# 固定 60 候选最优分，另用笛卡尔积核对完整 Top-5。
@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("size, expected", [(10, 138.98202381), (18, 205.53047619)])
def test_full_candidate_search(catalog, roster, size, expected, legacy):
    from itertools import product

    pool = (pick(catalog, "DanHeng Serval Huohuo Lynx Cipher Jiaoqiu Acheron RinTohsaka Gallagher Cerydra")
            if size == 10 else roster[:18])
    if legacy:
        # 冻结旧池内原本不存在的搭档与持续伤害标签，保留原始搜索反例。
        changed = {"Cipher", "Asta", "Arlan", "DanHeng", "DanHengPermansorTerrae",
                   "FuXuan", "Guinaifen", "Hook", "Lynx"}
        pool = [replace(x, spec=replace(x.spec, synergy_partners=(), tags=())) if x.id in changed else x
                for x in pool]
    else:
        expected = 141.41105607 if size == 10 else 209.13047619
    nodes = [EncounterConfig(weaknesses={w}) for w in ("Fire", "Wind", "Ice")[:2 if size == 10 else 3]]
    options = [recommend(pool, e, 60, diverse=True) for e in nodes]
    groups = {id(team): team.groups for teams in options for team in teams}
    valid = [teams for teams in product(*options)
             if len(set().union(*(groups[id(t)] for t in teams))) == 4 * len(nodes)]
    valid.sort(key=lambda ts: (-round(sum(t.score for t in ts), 8), -min(t.score for t in ts)))
    solver = DisjointTeamSolver()
    assert round(sum(t.score for t in valid[0]), 8) == expected
    assert solver.solve_nodes(pool, nodes)[0].total_score == expected
    assert [r.teams for r in solver.solve_nodes(pool, nodes, 5)] == valid[:5]


def test_warm_start_preserves_ties_and_does_not_duplicate(catalog, roster, monkeypatch):
    from module.team_builder import solver

    def candidate(ids, score):
        return replace(score_team(pick(catalog, ids), EncounterConfig()), score=score)

    a = candidate("Arlan Asta Hanya Bailu", 80)
    b = candidate("Firefly RuanMei Gallagher Saber", 70)
    # 前 20 只有 b + c。完整候选里的 a + d 总分相同，最低分更高。
    c = candidate("Arlan Asta Hanya Bailu", 90)
    d = candidate("Firefly RuanMei Gallagher Saber", 80)
    blocked = [candidate(f"Arlan Saber Gallagher {x.id}", 85) for x in roster
               if x.id not in {"Arlan", "Saber", "Gallagher"}][:19]
    options = [[a, b], [c, *blocked, d]]
    nodes = [EncounterConfig(weaknesses={w}) for w in ("Fire", "Ice")]
    monkeypatch.setattr(solver, "recommend", lambda _, e, *args, **kwargs: options[nodes.index(e)])
    result = DisjointTeamSolver().solve_nodes([], nodes)
    assert result[0].teams == (a, d)
    assert [r.teams for r in DisjointTeamSolver().solve_nodes([], nodes, 3)] == [(a, d), (b, c)]


def test_scalar_search_only_explains_finalists(roster, monkeypatch):
    from module.team_builder import engine

    calls = []
    original = engine.explain_team

    def explain(indices, ctx):
        calls.append(indices)
        return original(indices, ctx)

    monkeypatch.setattr(engine, "explain_team", explain)
    for pool in (roster[:18], roster):
        calls.clear()
        encounter = EncounterConfig(Mode.AS, {"Fire"}, locked_ids={"Arlan"})
        teams = recommend(pool, encounter, 5)
        assert len(calls) == len(teams) == 5
        for team in teams:
            assert team == score_team(team.members, encounter)


def test_duplicate_traits_do_not_carry_into_adjacent_bits(catalog):
    from module.team_builder.scoring import SearchContext

    team = pick(catalog, "Acheron Jiaoqiu Pela Aventurine")
    spec = team[0].spec
    duplicate = replace(spec, roles=spec.roles * 2, tags=spec.tags * 2)
    changed = [replace(team[0], spec=duplicate), *team[1:]]
    e = EncounterConfig()
    assert SearchContext(changed, e).traits == SearchContext(team, e).traits
    assert score_team(changed, e).score == score_team(team, e).score


def test_acheron_requirement_only_for_full_team(catalog):
    team = pick(catalog, "Acheron Pela Sunday Aventurine")
    e = EncounterConfig()
    e1 = [replace(team[0], eidolon=1), *team[1:]]
    e2 = [replace(team[0], eidolon=2), *team[1:]]
    assert score_team(e1[:3], e).components["synergy"] == score_team(e2[:3], e).components["synergy"]
    assert score_team(e1, e).components["synergy"] == score_team(e2, e).components["synergy"] - 18
    assert "黄泉1魂·其他虚无 1/2 -18" in score_team(e1, e).reasons
    assert "黄泉2魂·其他虚无 1/1（已满足）" in score_team(e2, e).reasons


@pytest.mark.parametrize("partner, bonus", [("Herta", 18), ("Serval", 30)])
def test_erudition_partner_not_paid_twice(catalog, partner, bonus):
    team = pick(catalog, f"TheHerta {partner} Tribbie Huohuo")
    result = score_team(team, EncounterConfig())
    assert f"大黑塔双智识（扣除已有智识搭档分） +{bonus}" in result.reasons


@pytest.mark.parametrize("level, readiness", [(60, 1 / 3), (40, 2 / 9)])
def test_low_support_scaling_and_sustain_fallback(catalog, level, readiness):
    from module.team_builder.scoring import SearchContext, _eval_score, explain_team

    team = pick(catalog, "Firefly RuanMei Gallagher StelleImaginary")
    team[1] = replace(team[1], trace_ratio=0)
    team[3] = replace(team[3], level=level, trace_ratio=.2)
    ctx = SearchContext(team, EncounterConfig())
    result = explain_team(range(4), ctx)
    assert result.score == _eval_score(range(4), ctx)
    assert "击破辅助（生存位兼任） +12.5" in result.reasons
    assert f"超击破（练度折算） +{30 * readiness:g}" in result.reasons
    assert any(f"搭档（练度折算） +{12 * readiness:g}" in reason for reason in result.reasons)
    assert result.components["synergy"] == pytest.approx(20 + 12 + 12.5 + (12 + 30) * readiness)


@pytest.mark.parametrize("mode,core,eidolon,preferred,alternative", [
    (Mode.MOC, "Firefly RuanMei Gallagher", 0, "Sunday", "StelleImaginary"),
    (Mode.MOC, "Acheron Pela Aventurine", 1, "Jiaoqiu", "Sunday"),
    (Mode.MOC, "Acheron Pela Aventurine", 2, "Sunday", "Jiaoqiu"),
    (Mode.PF, "TheHerta Tribbie Huohuo", 0, "Serval", "Robin"),
])
def test_fourth_slot_tradeoff(catalog, mode, core, eidolon, preferred, alternative):
    def score(candidate):
        team = [replace(m, level=40, trace_ratio=.2, lc_score=.8) if m.id == "StelleImaginary" else
                replace(m, eidolon=eidolon if m.id == "Acheron" else 0, trace_ratio=1., lc_score=1.)
                for m in pick(catalog, f"{core} {candidate}")]
        return score_team(team, EncounterConfig(mode)).score

    assert score(preferred) > score(alternative)


def test_bypass_does_not_count_supports_as_natural_dps_hits(catalog):
    team = pick(catalog, "Firefly Jiaoqiu Pela Aventurine")
    e = EncounterConfig(weaknesses={"Ice", "Imaginary"})
    result = score_team(team, e)
    assert result.components["weakness"] == 65
    assert any("仅靠植弱" in reason for reason in result.reasons)
    assert score_team(team, EncounterConfig(weaknesses={"Fire"})).components["weakness"] == 77


def test_three_carries_charge_each_extra_slot_and_explain_floor(catalog):
    team = pick(catalog, "Arlan Saber Acheron Bailu")
    result = score_team(team, EncounterConfig())
    assert "主输出冲突 -30" in result.reasons
    assert "黄泉0魂·其他虚无 0/2 -36" in result.reasons
    assert result.components["synergy"] == 0
    assert any(reason.startswith("协同下限 +") for reason in result.reasons)


def test_diverse_keeps_high_scoring_ice_team_and_alternatives(roster):
    pool = roster[:18]
    ice = EncounterConfig(weaknesses={"Ice"})
    raw = recommend(pool, ice, 60)
    teams = recommend(pool, ice, 60, diverse=True)
    target = frozenset({"Asta", "Bronya", "Boothill", "DanHengPermansorTerrae"})
    assert teams[:20] == raw[:20]
    assert target in {t.groups for t in teams}
    assert len({t.groups for t in teams}) == 60
    assert any(t not in raw for t in teams[45:])


def test_acheron_penalty_after_synergy_cap(catalog):
    from module.team_builder.scoring import SearchContext, _eval_score, explain_team

    team = pick(catalog, "Acheron Gallagher Firefly Fugue")
    ctx = SearchContext(team, EncounterConfig())
    result = explain_team(range(4), ctx)
    assert result.components["synergy"] == 82
    assert result.reasons[-2:] == ("协同上限 -21", "黄泉0魂·其他虚无 1/2 -18")
    assert _eval_score(range(4), ctx) == result.score


def test_acheron_prefers_second_nihility_over_robin(catalog):
    core = "Acheron Pela Aventurine"
    pool = [replace(m, trace_ratio=1., lc_score=1.) for m in pick(catalog, core + " Guinaifen Robin")]
    first, second = recommend(pool, EncounterConfig(locked_ids=frozenset(core.split())), 2)
    assert "Guinaifen" in {m.id for m in first.members}
    assert "黄泉0魂·其他虚无 1/2 -18" in second.reasons


def test_moc_serval_activates_erudition_even_when_pela_competes(catalog):
    core = "TheHerta Tribbie Huohuo"
    # 同练度比较双智识收益，四星六魂与五星零魂对齐。
    pool = [replace(m, trace_ratio=1., lc_score=1., eidolon=6 if m.spec.rarity == 4 else 0)
            for m in pick(catalog, core + " Serval Pela")]
    options = recommend(pool, EncounterConfig(Mode.MOC, locked_ids=frozenset(core.split())), 2)
    by_id = {m.id: t for t in options for m in t.members if m.id in {"Serval", "Pela"}}
    serval, pela = by_id["Serval"], by_id["Pela"]
    assert serval.components["synergy"] == pela.components["synergy"] + 30
    # 佩拉净产 0.33 点，取消盈余扣分后比旧基线多 0.33 × 5 × 15%。
    assert pela.components["sp"] == 100
    assert round(pela.score - serval.score, 8) == .3675


def test_free_nodes_share_jiaoqiu_with_acheron_instead_of_firefly(catalog):
    pool = pick(catalog, "YaoGuang SilverWolf Hysilens Pela Acheron Jade Gepard March7th Luocha "
                         "DanHengPermansorTerrae Lingsha Jiaoqiu Fugue Firefly CaelumRemembrance "
                         "Tribbie StellePreservation")
    nodes = [EncounterConfig(Mode.PF, weaknesses={w}) for w in ("Fire", "Wind")]
    fire, wind = DisjointTeamSolver().solve_nodes(pool, nodes)[0].teams
    assert "Firefly" in {m.id for m in fire.members}
    assert {"Acheron", "Pela", "Jiaoqiu"} <= {m.id for m in wind.members}
    assert fire.groups.isdisjoint(wind.groups)


@pytest.mark.parametrize("mode, weakness, ids, baseline", [
    # Seed 9999，18 人第 4 池与 20 人第 11 池（从零计数）。45+15 分别无解、跌 25.505 分。
    (Mode.PF, "Wind", "DanHeng Boothill Huohuo Ashveil StelleImaginary BlackSwan Cyrene Evanescia "
     "StellePreservation Clara Saber Luocha Pearl Xueyi JingYuan Argenti Cipher Jade", 181.515),
    (Mode.AS, "Ice", "Phainon TheHerta Welt Jingliu Jiaoqiu Anaxa StelleRemembrance Luocha "
     "StelleImaginary FuXuan Hysilens Yukong Robin HimekoNova Guinaifen Arlan Castorice Cerydra "
     "Hyacine Misha", 203.71),
])
def test_same_weakness_three_nodes(catalog, mode, weakness, ids, baseline):
    nodes = [EncounterConfig(mode, {weakness})] * 3
    solutions = DisjointTeamSolver().solve_nodes(pick(catalog, ids), nodes)
    assert solutions
    best = solutions[0]
    assert len(set().union(*(t.groups for t in best.teams))) == 12
    assert best.total_score >= baseline


@pytest.mark.parametrize("limit", [1, 20, 21, 24, 40, 60, 90, 400])
def test_diverse_invariants_and_deep_tail(roster, limit):
    from itertools import combinations
    from module.team_builder.engine import _diverse
    from module.team_builder.scoring import SearchContext

    ctx = SearchContext(roster[:18], EncounterConfig())
    # 前 320 队都含第一个角色，只有窗口外最后一队与榜首完全互斥。
    ranked = [(100 - i // 5, (0, *ids)) for i, ids in enumerate(combinations(range(1, 17), 3)) if i < 320]
    ranked.append((0, (10, 11, 12, 13)))
    selected = _diverse(ranked, ctx, 4, limit)
    assert selected == _diverse(ranked, ctx, 4, limit)
    assert selected[:20] == ranked[:min(limit, 20)]
    assert len(selected) == len(set(selected)) == min(limit, len(ranked))
    assert set(selected) <= set(ranked)
    assert all(a[0] >= b[0] for a, b in zip(selected, selected[1:]))
    if limit > 20:
        assert ranked[-1] in selected


def test_golden_choice_candidates_are_available(catalog):
    # 黄金集脚本只在本地维护，干净检出时不随生产代码分发。
    from pathlib import Path

    if not (Path(__file__).resolve().parents[2] / "docs" / "team_builder_eval_skeleton.py").is_file():
        pytest.skip("本地黄金集脚本未随仓库分发")
    from docs import team_builder_eval_skeleton as evaluation

    class CheckedModel(evaluation.V1BaselineModel):
        checked = 0

        def solve(self, roster, encounters, top_k=1):
            first, other = encounters
            if first.locked_ids:
                assert first.locked_ids.isdisjoint(other.locked_ids)
                reserved = {m.spec.exclusivity_group for m in roster if m.id in other.locked_ids}
                pool = [m for m in roster if m.id not in other.locked_ids]
                assert reserved.isdisjoint(m.spec.exclusivity_group for m in pool)
                alternatives = {m.id for m in pool} - first.locked_ids
                assert len(alternatives) == 2
                options = recommend(pool, first, 2)
                assert len(options) == 2
                assert {m.id for t in options for m in t.members} - first.locked_ids == alternatives
                self.checked += 1
            return super().solve(roster, encounters, top_k)

    model = CheckedModel()
    evaluation._check_sanity_cases(model, catalog)
    assert model.checked == 9


def test_diverse_counts_sustain_frequency_across_forms(catalog, roster):
    from module.team_builder.engine import _diverse
    from module.team_builder.scoring import SearchContext

    members = pick(catalog, "Acheron StellePreservation Pela StelleImaginary")
    groups = {m.spec.exclusivity_group for m in members}
    for member in roster:
        if member.spec.exclusivity_group not in groups:
            members.append(member)
            groups.add(member.spec.exclusivity_group)
    ctx = SearchContext(members, EncounterConfig())
    # 所有队共用黄泉，首遍无互斥队，接下来三遍各取一队。最后一个名额由 MMR 决定。
    ranked = [(100, (0, 1, 2, i)) for i in range(4, 27)]
    # 存护星和佩拉同频。同谐星沿用同一互斥组的生存权重，故佩拉队胜出。
    ranked.extend([(80, (0, 3, 27, 28)), (79, (0, 2, 27, 28))])
    assert ctx.groups[1] == ctx.groups[3]
    assert _diverse(ranked, ctx, 4, 24) == ranked[:23] + [ranked[-1]]


def test_expand_tight_three_node_partition(catalog):
    # Seed 20261222，12 人第 3 池（从零计数），首轮各节点有队但无法组合。
    pool = pick(catalog, "RinTohsaka FuXuan TheHerta Yunli StelleRemembrance Serval Evanescia "
                         "Lynx March7th Kafka TheDahlia Seele")
    nodes = [EncounterConfig(Mode.MOC, {w}) for w in ("Physical", "Imaginary", "Fire")]
    solver = DisjointTeamSolver()
    initial = [recommend(pool, node, 60, diverse=True) for node in nodes]
    assert all(initial) and not solver._search(initial, 1)
    results = solver.solve_nodes(pool, nodes)
    assert results and not solver.diagnostic
    best = results[0]
    assert best.total_score >= 133.90
    assert len(best.teams) == 3
    assert all(len(t.members) == 4 and 1 <= sum("SUSTAIN" in m.spec.roles for m in t.members) <= 2
               for t in best.teams)
    assert len(set().union(*(t.groups for t in best.teams))) == 12
    assert {m.id for t in best.teams for m in t.members} == {m.id for m in pool}


def test_diverse_ties_preserve_original_rank(roster):
    from itertools import combinations
    from module.team_builder.engine import _diverse
    from module.team_builder.scoring import SearchContext

    ctx = SearchContext(roster[:18], EncounterConfig())
    # 第 22 名与榜首互斥，先于第 21 名被选入，但同分时仍须按原排名返回。
    ranked = [(90, (0, *ids)) for ids in list(combinations(range(1, 9), 3))[:20]]
    ranked.extend([(80, (0, 1, 8, 9)), (80, (10, 11, 12, 13)), (1, (0, 1, 2, 14))])
    assert _diverse(ranked, ctx, 4, 22) == ranked[:22]


def test_only_retry_once_for_nonempty_incompatible_candidates(catalog, roster, monkeypatch):
    from module.team_builder import solver

    limits = []

    def tracked(pool, node, limit, *, diverse, beam_width):
        assert diverse
        limits.append(limit)
        return recommend(pool, node, limit, diverse=diverse, beam_width=beam_width)

    monkeypatch.setattr(solver, "recommend", tracked)
    engine = DisjointTeamSolver()
    nodes = [EncounterConfig(weaknesses={"Fire"})] * 3
    pool = pick(catalog, "Bailu Gallagher Acheron Arlan Pela Sunday Robin Firefly Blade Herta Asta Hanya")
    assert not engine.solve_nodes(pool, nodes)
    assert engine.diagnostic and limits == [60, 120]
    limits.clear()
    assert engine.solve_nodes(roster, nodes)
    assert not engine.diagnostic and limits == [60]
    limits.clear()
    assert not engine.solve_nodes(pool[2:], nodes)
    assert engine.diagnostic and limits == [60]


def test_distinct_remembrance_robin_and_astra(catalog):
    from module.team_builder.adapter import parse_roster
    rows = [dict(name=name, path=path, level=80) for name, path in
            [("知更鸟", "同谐"), ("知更鸟·晴歌", "记忆"), ("耀嘉音", "同谐")]]
    report = parse_roster(dict(schema_version=1, characters=rows, complete=True), catalog)
    assert [e.id for e in report.entries] == ["Robin", "RobinSummeretto", "AstraYao"]
    assert len({e.spec.exclusivity_group for e in report.entries}) == 3


def test_break_core_beats_off_system_extra_hit(catalog):
    node = EncounterConfig(Mode.MOC, {"Physical", "Fire"})
    team = pick(catalog, "Firefly Fugue TopazandNumby Lingsha")
    original = score_team(team, node)
    team[2] = RosterEntry(catalog.specs["RuanMei"])
    assert score_team(team, node).score > original.score


def test_detonation_needs_an_independent_dot_source(catalog):
    team = pick(catalog, "Acheron Jiaoqiu Kafka Gallagher")
    mixed = score_team(team, EncounterConfig())
    assert any("副体系" in reason for reason in mixed.reasons)
    dedicated = score_team(pick(catalog, "Kafka BlackSwan RuanMei Gallagher"), EncounterConfig())
    assert "持续伤害引爆 +35" in dedicated.reasons


def test_panel_equivalence_and_unconfirmed_cone(catalog):
    from module.team_builder.adapter import parse_roster
    from module.team_builder.rosters import _scan_details
    def read(**fields):
        return parse_roster(dict(schema_version=1, characters=[dict(name="Bailu", level=80, **fields)]),
                            catalog).entries[0]
    smart = dict(totals={"生命值": 5000, "防御力": 1800}, light_cone=None)
    full = dict(stats={"base": {"hp": {"total": 5000}, "def": {"total": 1800}}}, light_cone=None)
    assert read(**smart) == read(**full) == read(**_scan_details(smart, set()))
    assert read(**smart).durability > 0
    assert read(totals={"生命值": 200000, "防御力": 1800}).durability == 0
    assert not read().cone_unconfirmed and read(**smart).cone_unconfirmed
    team = pick(catalog, "Acheron Jiaoqiu Pela")
    risky = score_team(team + [read(**smart)], EncounterConfig())
    assert any("光锥未确认" in r for r in risky.reasons)
    assert risky.score < score_team(team + [read(**dict(smart, light_cone={"equipped": True}))],
                                    EncounterConfig()).score


def test_sub_damage_alone_does_not_stack_support_weakness(catalog):
    team = pick(catalog, "DrRatio Jiaoqiu TopazandNumby Lingsha")
    result = score_team(team, EncounterConfig(Mode.MOC, {"Fire"}))
    assert result.components["weakness"] == 65
    assert any("仅副输出" in reason for reason in result.reasons)


def test_mechanism_roles_and_partners(catalog):
    from module.team_builder.models import Role, Tag

    assert Role.SUSTAIN in catalog.specs["Pearl"].roles
    assert Role.HYPERCARRY_DPS in catalog.specs["SilverWolfLV999"].roles
    assert Tag.SUPER_BREAK_ENABLER in catalog.specs["TheDahlia"].tags
    assert "Firefly" in catalog.specs["TheDahlia"].synergy_partners
    assert Tag.DOT_DPS in catalog.specs["Guinaifen"].tags
    assert not catalog.specs["Blade"].optional_basic
    assert not catalog.specs["SilverWolfLV999"].optional_basic


def test_candidate_trace_parity(catalog):
    from module.team_builder.adapter import parse_roster

    def ratio(name, skills):
        row = dict(name=name, level=80, skills=skills)
        return parse_roster(dict(schema_version=1, characters=[row]), catalog).entries[0].trace_ratio

    skill = dict(type="战技", level=10)
    basic = dict(type="普攻", level=3)
    assert ratio("流萤", [basic, skill]) == ratio("流萤", [skill]) == 1
    assert ratio("刃", [basic, skill]) == .75
    assert ratio("流萤", [basic]) == .5


def test_candidate_protects_providers_and_durable_sustain(roster):
    from module.team_builder.candidates import shortlist

    pool = [replace(x, durability=5) if x.id == "Pearl" else x for x in roster]
    ids = shortlist(pool, Mode.MOC, 2)
    assert {"Kafka", "Pearl"} <= ids
    assert 8 <= len(ids) < len(pool)
    for mode in Mode:
        assert DisjointTeamSolver().solve_nodes([x for x in pool if x.id in ids], [EncounterConfig(mode)] * 2)


def test_same_advice_different_wave_targets(catalog):
    from module.team_builder.models import EnemyIntel
    fire = frozenset(("Physical", "Fire", "Wind"))
    shock = frozenset(("Lightning", "Ice"))
    first = EncounterConfig(weaknesses=frozenset(("Fire", "Lightning")),
                            intel=EnemyIntel(((fire,), (fire,))))
    second = replace(first, intel=EnemyIntel(((shock,), (shock,))))
    team = pick(catalog, "Firefly Fugue RuanMei Lingsha")
    assert score_team(team, first).components["weakness"] > score_team(team, second).components["weakness"]
    assert score_team(team, replace(first, intel=None)) == score_team(team, EncounterConfig(weaknesses=first.weaknesses))
    dots = pick(catalog, "Kafka BlackSwan RuanMei Bailu")
    assert score_team(dots, second).components["weakness"] >= score_team(dots, first).components["weakness"]


def test_boss_bonus_once_even_for_two_matching_dps(catalog):
    from module.team_builder.models import EnemyIntel
    fire = frozenset(("Physical", "Fire", "Wind"))
    base = EncounterConfig(weaknesses=fire, intel=EnemyIntel(((fire,), (fire,))))
    swarm = replace(base, intel=replace(base.intel, boss="深魇蝗灾"))
    team = pick(catalog, "Kafka BlackSwan Sparkle Bailu")
    assert score_team(team, swarm).score == pytest.approx(score_team(team, base).score + 1)
    assert score_team(team, swarm).reasons.count("深魇蝗灾：击破或持续伤害应对暴击限制，弱点分 +5.0") == 1


def test_pf_discounts_only_hunt_follow_up_provider(catalog):
    from module.team_builder.models import Path
    members = pick(catalog, "Herta Himeko TopazandNumby Gallagher")
    area = members.copy()
    area[2] = replace(members[2], spec=replace(members[2].spec, path=Path.Erudition))
    for mode in Mode:
        node = EncounterConfig(mode)
        hunt_score = score_team(members, node).components["synergy"]
        area_score = score_team(area, node).components["synergy"]
        if mode == Mode.PF:
            assert hunt_score < area_score
        else:
            assert hunt_score == area_score


def test_a01_break_core_beats_split_on_four_weaknesses(catalog):
    nodes = [EncounterConfig(Mode.AS, frozenset(w.split())) for w in
             ("Fire Ice Lightning Quantum", "Fire Ice Physical Quantum")]
    fua = pick(catalog, "Herta Himeko Gallagher")
    core = pick(catalog, "Firefly RuanMei Lingsha")
    core[0] = replace(core[0], eidolon=3)
    fugue, sparkle, topaz = pick(catalog, "Fugue Sparkle TopazandNumby")
    intact = score_team(core + [fugue], nodes[1])
    split = score_team(core + [sparkle], nodes[1])
    assert intact.components["weakness"] > score_team(fua + [fugue], nodes[1]).components["weakness"]
    assert intact.score + score_team(fua + [topaz], nodes[0]).score > (
        split.score + score_team(fua + [fugue], nodes[0]).score)
    assert intact.components["synergy"] > score_team(
        pick(catalog, "Firefly Fugue Sparkle Lingsha"), nodes[1]).components["synergy"]


@pytest.mark.parametrize("carry,bonus", [("Firefly", 6), ("Kafka", 10), ("Himeko", 14), ("TheHerta", 20)])
def test_a02_advance_and_sp(catalog, carry, bonus):
    from module.team_builder.scoring import SearchContext
    team = pick(catalog, carry + " Sparkle")
    team[0] = replace(team[0], eidolon=3)
    assert score_team(team, EncounterConfig()).components["synergy"] == 20 + bonus
    if carry == "Firefly":
        for n in (0, 1, 3):
            assert SearchContext([replace(team[0], eidolon=n)], EncounterConfig()).sp[0] == (0 if n else -1)
    assert sp_economy(3)[0] == sp_economy(1)[0]


def test_a03_a04_nihility_stacks_and_dot_source(catalog):
    node = EncounterConfig(Mode.MOC, {"Ice", "Lightning"})
    acheron, kafka = [replace(x, eidolon=1) for x in pick(catalog, "Acheron Kafka")]
    mixed = score_team([acheron, kafka, *pick(catalog, "Jiaoqiu Gallagher")], node)
    dot = score_team([kafka, *pick(catalog, "Jiaoqiu Sparkle Pearl")], node)
    assert mixed.score > dot.score
    assert any("叠层" in r for r in mixed.reasons)
    assert dot.components["synergy"] < score_team(
        [kafka, *pick(catalog, "BlackSwan Sparkle Pearl")], node).components["synergy"]


def test_a05_eidolon_budget(catalog):
    from module.team_builder.scoring import investment
    small, large = [replace(x, trace_ratio=1, lc_score=1) for x in pick(catalog, "Herta TheHerta")]
    assert investment(small) < investment(replace(small, eidolon=6)) <= investment(large)


def _built(catalog, name="Himeko", **fields):
    from module.team_builder.adapter import parse_roster
    row = dict(name=name, level=80, **fields)
    return parse_roster(dict(schema_version=1, characters=[row]), catalog).entries[0]


def test_a06_panel_and_unknown_stats(catalog):
    from module.team_builder.scoring import investment
    low = _built(catalog, totals={"暴击率": 29.5, "暴击伤害": 73.3})
    assert low == _built(catalog, stats={"advanced": {"crit_rate": 29.5, "crit_dmg": 73.3}})
    assert investment(low) < investment(_built(catalog)) < investment(
        _built(catalog, totals={"暴击率": 75, "暴击伤害": 160}))
    for name in ("Kafka", "Himeko", "Bailu"):
        assert investment(_built(catalog, name, totals={"速度": 145, "攻击力": 3300})) > investment(
            _built(catalog, name, totals={"速度": 95, "攻击力": 1500}))
    for name in ("Kafka", "Firefly"):
        assert _built(catalog, name, totals={"暴击率": 10}) == _built(catalog, name)


def test_a08_cone_quality(catalog):
    from module.team_builder.scoring import investment

    def value(**cone):
        return investment(_built(catalog, light_cone=cone))

    good = value(path="智识", level=80, superimposition=1)
    assert max(value(path="巡猎", level=80), value(path="智识", level=1)) < good
    assert good < value(path="智识", level=80, superimposition=5) <= good + 2
    assert abs(value(equipped=True) - good) <= 2
    assert value(equipped=False) < good
    assert value(path=[], level=True, superimposition=999) == value(equipped=True)


def test_a14_disjoint_against_all_legal_partitions(catalog):
    from itertools import combinations
    pool = pick(catalog, "Firefly Fugue RuanMei Lingsha Himeko Herta Sparkle Gallagher")
    nodes = [EncounterConfig(Mode.AS, {w}) for w in ("Fire", "Ice")]
    totals = []
    for a in combinations(pool, 4):
        b = [x for x in pool if x not in a]
        if all(any("SUSTAIN" in x.spec.roles for x in team) for team in (a, b)):
            totals.append(score_team(a, nodes[0]).score + score_team(b, nodes[1]).score)
    assert DisjointTeamSolver().solve_nodes(pool, nodes)[0].total_score == pytest.approx(max(totals))


def test_scan_replays_features_and_three_modes(catalog):
    from module.team_builder.adapter import parse_roster
    from module.team_builder.rosters import _scan_details
    names = "Firefly Fugue RuanMei Lingsha Acheron Jiaoqiu SilverWolf Aventurine Kafka BlackSwan".split()
    panel = dict(生命值=3800, 攻击力=3100, 防御力=980, 速度=141, 暴击率=67.5, 暴击伤害=130)
    rows = [dict(name=k, level=80, totals={**panel, "nickname": "private"}, light_cone={
        "name": "宇宙市场趋势" if k == "Aventurine" else "private", "path": "存护",
        "level": 80, "superimposition": 5, "ocr": "private"}) for k in names]
    replay = [dict(name=r["name"], level=80, **_scan_details(r, set())) for r in rows]
    assert replay[0]["totals"] == panel and "private" not in json.dumps(replay)
    assert "path" not in _scan_details({"light_cone": {"path": "private"}}, set())["light_cone"]
    direct, scanned = [parse_roster(dict(schema_version=1, characters=items), catalog).entries
                       for items in (rows, replay)]
    assert direct == scanned and len(direct) == len(names)
    assert direct[7].passive == "受击灼烧" and not direct[0].passive
    for mode in Mode:
        nodes = [EncounterConfig(mode, {w}) for w in ("Fire", "Lightning")]
        solver = DisjointTeamSolver()
        result = solver.solve_nodes(direct, nodes)
        assert result and result == solver.solve_nodes(scanned, nodes)


def test_elation_implant_and_empty_intel(catalog, roster):
    from module.team_builder.engine import shortlist
    from module.team_builder.models import EnemyIntel
    node = EncounterConfig(Mode.AS, {"Ice"})
    team = pick(catalog, "SilverWolfLV999 StelleElation Sparxie Pearl")
    from module.team_builder.candidates import shortlist as detail_shortlist
    assert {x.id for x in team} <= detail_shortlist(roster, Mode.AS, 2)
    selected = shortlist(roster, node, set())
    assert all(x in selected for x in team)
    result = score_team(team, node)
    assert any("额外回合" in r for r in result.reasons)
    assert not any("主输出冲突 -" in r for r in result.reasons)
    team = pick(catalog, "Archer SilverWolf Sparkle Aventurine")
    assert score_team(team, node).components["weakness"] >= 60
    assert score_team(team, node) == score_team(team, replace(node, intel=EnemyIntel()))
    assert DisjointTeamSolver().solve_nodes(roster, [node] * 2) == DisjointTeamSolver().solve_nodes(
        roster, [replace(node, intel=EnemyIntel())] * 2)


def test_cone_passives_and_support_risk(catalog):
    node = EncounterConfig()
    core = pick(catalog, "Acheron Jiaoqiu SilverWolf")
    trend = dict(name="宇宙市场趋势", path="存护", level=80, superimposition=1)
    wearer = _built(catalog, "Aventurine", light_cone=trend)
    assert score_team(core + [wearer], node).score > score_team(core + [replace(wearer, passive="")], node).score
    assert not _built(catalog, "Aventurine", light_cone=dict(trend, path="同谐")).passive
    for name in ("Pela", "Bailu"):
        x = _built(catalog, name, totals={"生命值": 2041, "防御力": 704}, light_cone=None, cone_empty=True)
        assert x.fragile and x.cone_empty
        assert not _built(catalog, name, light_cone=None).cone_empty
        assert not _built(catalog, name).fragile
        assert any("生存风险" in r for r in score_team([x], node).reasons)


def test_local_swap_constraints(catalog):
    from module.team_builder.solver import _improve
    first = "BlackSwan Kafka Sparkle DanHengPermansorTerrae"
    second = "Firefly Fugue RuanMei Lingsha"
    pool = pick(catalog, first + " " + second)
    nodes = [EncounterConfig(Mode.PF, {"Lightning", "Physical"}, locked_ids=frozenset(first.split())),
             EncounterConfig(Mode.PF, {"Fire", "Quantum"}, locked_ids=frozenset(second.split()))]
    initial = DisjointTeamSolver().solve_nodes(pool, nodes)[0]
    bench = pick(catalog, "Jiaoqiu")[0]
    assert _improve(initial, pool + [bench], nodes) == initial
    nodes[0] = replace(nodes[0], locked_ids=nodes[0].locked_ids - {"Sparkle"})
    improved = _improve(initial, pool + [bench], nodes)
    assert improved.teams[0].groups == initial.teams[0].groups - {"Sparkle"} | {"Jiaoqiu"}
    assert improved.teams[1] == initial.teams[1]
    for risk in (replace(bench, cone_empty=True), replace(bench, durability=-5)):
        assert _improve(initial, pool + [risk], nodes) == initial
    nodes[0] = replace(nodes[0], excluded_ids={"Jiaoqiu"})
    assert _improve(initial, pool + [bench], nodes) == initial


@pytest.mark.parametrize("size", [18, 19])
def test_audit_beam_boundary(catalog, size):
    pool = pick(catalog, "Ashveil HimekoNova Qingque Cipher Fugue RobinSummeretto YaoGuang RuanMei Bronya Welt "
                         "Pela Robin Tribbie Asta Cerydra Lingsha Gepard Natasha Gallagher")[:size]
    result = DisjointTeamSolver().solve_nodes(pool, [EncounterConfig(Mode.MOC)] * 2)
    assert result and len(set.union(*(set(t.groups) for t in result[0].teams))) == 8


def test_audit_remaining_pool(catalog, monkeypatch):
    from module.team_builder import solver
    pool = pick(catalog, "Firefly RuanMei Fugue Lingsha JingYuan Tingyun Robin Bailu")
    widths = []

    def narrow(entries, node, limit, **kwargs):
        if len(entries) == 8:
            widths.append(kwargs.get("beam_width", 64))
            entries = entries[:4]
        return recommend(entries, node, limit, **kwargs)

    monkeypatch.setattr(solver, "recommend", narrow)
    result = DisjointTeamSolver().solve_nodes(pool, [EncounterConfig()] * 2)
    assert result and widths == [64, 192]
    assert result[0].teams[1].groups == frozenset(x.id for x in pool[4:])


@pytest.mark.parametrize("changes", [dict(level=0), dict(superimposition=9), dict(level=True), dict(superimposition=0)])
def test_audit_cone_states(catalog, changes):
    def entry(cone, **kwargs):
        return _built(catalog, "Aventurine", light_cone=cone, **kwargs)

    cone = dict(name="宇宙市场趋势", path="存护", level=80, superimposition=1)
    assert entry(cone).passive and entry(cone).lc_score == 1
    for value in (dict(cone, **changes), {"equipped": True}):
        item = entry(value)
        assert item.lc_score < 1 and not item.passive and not item.cone_unconfirmed
        assert item.cone_details_unknown
    assert entry(None).cone_unconfirmed and not entry(None).cone_empty
    assert entry(None, cone_empty=True).cone_empty


@pytest.mark.parametrize("walk", [{}, {"walk_complete": False}])
def test_legacy_complete_roster(catalog, tmp_path, monkeypatch, walk):
    from datetime import datetime, timezone
    from module.accounts.layers import make_shared_state_claim
    from module.team_builder.rosters import RosterStore
    from utils import paths

    monkeypatch.setattr(paths, "characters_path", lambda partial=False: str(tmp_path / f"{partial}.json"))
    store = RosterStore(123456789, "cn")
    data = dict(schema_version=1, complete=True, failed=[], exported_at=datetime.now(timezone.utc).isoformat(),
                account_claim=make_shared_state_claim(store.uid, store.server),
                characters=[dict(name="流萤", path="毁灭", level=80)], **walk)
    store.publish(data, store.revision())
    assert store.select(catalog)[1].entries
    assert bool(store.select(catalog, for_challenge=True)[1].entries) == ("walk_complete" not in walk)


@pytest.mark.parametrize("mode", ["smart", "candidates"])
@pytest.mark.parametrize("hours", [None, "bad", -1, 24, 45, 1, ROSTER_CACHE_TTL_SECONDS / 3600])
def test_audit_cache_time(catalog, tmp_path, monkeypatch, mode, hours):
    from datetime import datetime, timezone, timedelta
    from module.accounts.layers import make_shared_state_claim
    from module.team_builder.rosters import RosterStore
    from utils import paths

    monkeypatch.setattr(paths, "characters_path", lambda partial=False: str(tmp_path / f"{partial}.json"))
    store = RosterStore(123456789, "cn")
    now = datetime.now(timezone.utc)
    row = dict(name="流萤", path="毁灭", level=80, scan_status="reused", is_trailblazer=False)
    if hours is not None:
        row["checked_at"] = "bad" if hours == "bad" else (now - timedelta(hours=hours)).isoformat()
    data = dict(schema_version=1, characters=[row], roster_index=[row], complete=mode == "smart",
                scan_mode=mode, walk_complete=True, failed=[], exported_at=now.isoformat(),
                account_claim=make_shared_state_claim(store.uid, store.server))
    store.publish(data, store.revision())
    previous, report = store.select(catalog, for_challenge=True)
    assert previous == data
    if mode == "candidates":
        from module.team_builder.rosters import covers_candidates
        assert covers_candidates(data, catalog, "MOC", 2) == (hours in (1, 24, 45))
    assert bool(report.entries) == (hours in (1, 24, 45))
    assert store.select(catalog)[1].entries

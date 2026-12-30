"""Offline regressions using only public catalog data and synthetic exports."""
import ast
import json
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from time import perf_counter

import pytest

from module.team_builder import (
    Element, EncounterConfig, EnemyIntel, Mode, Role, RosterEntry, TeamBuilderService,
    TeamRequest, catalog_version, load_catalog,
)
from module.team_builder.adapter import parse_roster
from module.team_builder.catalog import CONFIG, DIRECTORY, read_json
from module.team_builder.engine import Node
from module.team_builder.scoring import Scorer, panel_score
from module.team_builder.solver import improve
from tools import sync_team_catalog as sync
from utils import paths

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "module/team_builder"


@pytest.fixture(scope="module")
def catalog():
    return load_catalog()


def roster(catalog, keys, **kwargs):
    return tuple(RosterEntry(catalog.characters[k], **kwargs) for k in keys.split())


def score(catalog, entries, encounter=EncounterConfig()):
    return Scorer(entries, encounter, catalog).result(range(4))


def reason(team, code):
    result, = (r for r in team.reasons if r.code == code)
    return result


def plan(catalog, entries, *configs):
    return TeamBuilderService(catalog).plan(TeamRequest(entries, configs or (EncounterConfig(),)))


def ids(team):
    return {m.id for m in team.members}


def test_catalog_alignment(catalog):
    names = read_json(CONFIG / "character_names.json")
    assert catalog.characters.keys() == read_json(DIRECTORY / "strategies.json").keys()
    aliases = []
    for key, spec in catalog.characters.items():
        assert spec.id == key and spec.name == names[key]
        assert catalog.characters[spec.form_group].form_group == spec.form_group
        assert spec.strategy.roles and set(spec.strategy.mode_scores) == set(Mode)
        for alias in (key, *spec.skins):
            aliases.append(alias)
            assert catalog.get_character_spec(alias) is catalog.get_character_spec(names[alias]) is spec
    assert sorted(aliases) == sorted(names)
    for cone in catalog.cones.values():
        assert catalog.get_light_cone_spec(cone.id) is catalog.get_light_cone_spec(cone.name) is cone
        assert set(cone.passives) <= catalog.passives.keys()


@pytest.fixture
def public_config(tmp_path):
    directory = tmp_path / "assets/config/team_builder"
    shutil.copytree(DIRECTORY, directory, ignore=shutil.ignore_patterns(".*"))
    shutil.copy(CONFIG / "character_names.json", directory.parent)
    return directory


@pytest.mark.parametrize("frozen", [False, True])
def test_load_catalog_from_resource_root(public_config, tmp_path, monkeypatch, frozen):
    strategy_path = public_config / "strategies.json"
    strategies = read_json(strategy_path)
    strategies["Asta"]["mode_scores"]["MOC"] = 13
    strategy_path.write_text(json.dumps(strategies), encoding="utf-8")
    if frozen:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "libraries"), raising=False)
        monkeypatch.setattr(sys, "executable", str(tmp_path / "March7th Launcher.exe"))
    else:
        monkeypatch.setattr(paths, "resource_dir", lambda: tmp_path)
    assert load_catalog().characters["Asta"].strategy.mode_scores[Mode.MOC] == 13


@pytest.mark.parametrize("field,value", [
    ("roles", ["unknown"]), ("tags", ["unknown"]), ("stat_profile", "unknown"),
    ("sp_delta", True), ("partners", ["Acheron"]), ("unexpected", 1),
    ("eidolon_overrides", {"2": {"count": 0}}),
])
def test_strict_strategy_schema(public_config, field, value):
    path = public_config / "strategies.json"
    data = read_json(path)
    data["Acheron"][field] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="Acheron"):
        load_catalog(public_config)


@pytest.mark.parametrize("field,value", [("path", "wrong"), ("passives", ["missing"])])
def test_invalid_cone_mapping(public_config, field, value):
    path = public_config / "effects.json"
    data = read_json(path)
    mapping = next(iter(data["cones"].values()))
    mapping[field] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        load_catalog(public_config)


def test_duplicate_keys(public_config):
    (public_config / "effects.json").write_bytes(b'{"cones":{"a":0,"a":1}}')
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_catalog(public_config)


def test_canonical_version(public_config):
    for ending in (b"\n", b"\r\n"):
        for path in public_config.glob("*.json"):
            path.write_bytes(ending.join(path.read_bytes().splitlines()) + ending)
        assert catalog_version(load_catalog(public_config)) == catalog_version()


def test_validate_public_files_only(public_config, tmp_path):
    script = tmp_path / "tools/sync_team_catalog.py"
    script.parent.mkdir()
    shutil.copy(ROOT / "tools" / script.name, script)
    shutil.copytree(PACKAGE, tmp_path / "module/team_builder", ignore=shutil.ignore_patterns("__pycache__"))
    result = subprocess.run([sys.executable, "-I", str(script), "--validate"], cwd=tmp_path,
                            capture_output=True, text=True, encoding="utf-8", timeout=20, check=True)
    assert catalog_version() in result.stdout


def test_generation_is_deterministic(tmp_path, catalog):
    # Reconstruct a minimal bilingual upstream index from the public facts.
    paths = {v: k for k, v in sync.PATHS.items()}
    characters = {str(i): dict(id=str(i), name=s.name, path=paths[s.path], element=s.element, rarity=s.rarity)
                  for i, s in enumerate(catalog.characters.values(), 1)}
    cones = {s.id: dict(id=s.id, name=s.name, path=paths[s.path], rarity=s.rarity)
             for s in catalog.cones.values()}
    (tmp_path / "info.json").write_text('{"version":"5.0.0"}', encoding="utf-8")
    results = []
    for reverse in (False, True):
        for lang in ("cn", "en"):
            folder = tmp_path / "index_min" / lang
            folder.mkdir(parents=True, exist_ok=True)
            for kind, rows in (("characters", characters), ("light_cones", cones)):
                data = dict(reversed(rows.items())) if reverse else rows
                (folder / f"{kind}.json").write_text(json.dumps(data), encoding="utf-8")
        results.append(sync.build(tmp_path))
    assert results[0] == results[1]
    for key in ("characters", "light_cones"):
        assert results[0][key] == read_json(DIRECTORY / f"{key}.json")


def test_offline_boundaries():
    keys = set(read_json(CONFIG / "character_names.json"))
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or "", *(alias.name for alias in node.names)]
            for name in modules:
                for part in name.split("."):
                    assert part not in {"tasks", "edition", "qfluentwidgets"}, (path, name)
                    assert not part.startswith(("PySide", "PyQt", "Qt", "qtpy")), (path, name)
            if path.stem in {"scoring", "adapter", "engine", "solver"} and isinstance(node, ast.Constant):
                assert node.value not in keys, (path, node.lineno, node.value)


def test_export_and_candidates(catalog):
    rows = [
        dict(name="艾丝妲", level=80, path="同谐", relics=[], eidolon=1,
             skills=[dict(type="普攻", level=3), dict(level=10, max_level=10)],
             stats={"base": {"hp": {"total": 4200}}, "advanced": {"crit_rate": 42}},
             light_cone=dict(name="轮契", level=70, superimposition=5)),
        dict(name="流萤", level=75, totals={"击破特攻": 222}, light_cone=None),
        dict(name="姬子", level=80, relics=[], light_cone=None),
        dict(name="佩拉", level=80, relics=[], light_cone=None, warnings=["光锥识别失败"]),
        dict(name="白露", level=80, cone_empty=True),
        dict(name="未知角色", level=80),
    ]
    skipped = []
    full, compact, empty, uncertain, flagged = parse_roster(
        dict(schema_version=1, characters=rows), catalog, skipped=skipped)
    assert skipped == ["未知角色"]
    assert (full.id, full.eidolon, full.trace_ratio) == ("Asta", 1, .75)
    assert dict(full.stats) == {"hp": 4200, "crit_rate": 42}
    assert (full.cone_state, full.cone.name, full.cone_level, full.cone_rank) == ("equipped", "轮契", 70, 5)
    assert compact.id == "Firefly" and dict(compact.stats) == {"break_effect": 222}
    assert compact.cone_state == uncertain.cone_state == "unknown"
    assert empty.cone_state == flagged.cone_state == "empty"


@pytest.mark.parametrize("warning,state", [
    ("未能识别属性", "empty"), ("遗器读取失败", "empty"),
    ("光锥识别失败", "unknown"), ("light_cone read failed", "unknown"),
    ("cone could not be read", "unknown"),
])
def test_full_export_cone_warning(catalog, warning, state):
    row = dict(name="佩拉", level=80, relics=[], light_cone=None, warnings=[warning])
    entry, = parse_roster(dict(schema_version=1, characters=[row]), catalog)
    assert entry.cone_state == state


@pytest.mark.parametrize("name,hint,expected", [
    ("自定义昵称", "male", "CaelumImaginary"),
    ("星", None, "StelleImaginary"),
])
def test_trailblazer_from_export(catalog, name, hint, expected):
    row = dict(name=name, level=80, path="同谐", is_trailblazer=True, trailblazer_gender=hint)
    entry, = parse_roster(dict(schema_version=1, characters=[row]), catalog)
    assert entry.id == entry.avatar_id == expected


def test_skin_uses_base_character_for_scoring(catalog):
    skin, base = (parse_roster(dict(schema_version=1, characters=[dict(name=name, level=80)]), catalog)[0]
                  for name in ("流萤「春日手信」", "流萤"))
    assert skin.spec is base.spec is catalog.characters["Firefly"]
    assert skin.avatar_id == "FireflySpringMissive"
    allies = roster(catalog, "Pela Gallagher RuanMei")
    skin_score = score(catalog, (skin, *allies))
    base_score = score(catalog, (base, *allies))
    assert (skin_score.score, skin_score.reasons) == (base_score.score, base_score.reasons)


@pytest.mark.parametrize("eidolon,ally,required,actual", [(1, "Asta", 2, 1), (1, "Welt", 2, 2), (2, "Asta", 1, 1)])
def test_acheron_other_nihility(catalog, eidolon, ally, required, actual):
    carry, *others = roster(catalog, f"Acheron Pela {ally} Gallagher")
    rule = reason(score(catalog, (replace(carry, eidolon=eidolon), *others)), "other_path_count")
    assert rule.params == dict(character="Acheron", target="Nihility", required=required, actual=actual)
    assert rule.value > 0 if actual >= required else rule.value < 0


def test_firefly_e1_and_sp_cap(catalog):
    carry, *others = roster(catalog, "Firefly Pela Gallagher RuanMei")
    before = reason(score(catalog, (carry, *others)), "sp")
    after = reason(score(catalog, (replace(carry, eidolon=1), *others)), "sp")
    assert after.params["delta"] == pytest.approx(before.params["delta"] + 1)
    assert before.params["delta"] > 1 and before.value == after.value == 100


def test_elation_survives_shortlist(catalog):
    core = roster(catalog, "Pearl Sparxie Evanescia YaoGuang")
    rivals = roster(catalog, "Blade Hook Clara Arlan Seele Jingliu Bailu Gepard Lynx Natasha", trace_ratio=1)
    node = Node(core + rivals, EncounterConfig(), catalog, True, set())
    sustains = [i for i in node.available if Role.SUSTAIN in node.roster[i].spec.strategy.roles]
    assert sustains.index(0) >= 3  # Pearl would miss the ordinary sustain cutoff.
    assert set(range(4)) <= set(node.shortlist())
    node.search()
    assert (0, 1, 2, 3) in node.candidates
    team = node.result((0, 1, 2, 3))
    assert reason(team, "tag_count").value > 0
    assert "dual_dps" not in {r.code for r in team.reasons}
    assert ids(plan(catalog, core + rivals).teams[0]) == ids(team)


@pytest.mark.parametrize("key,stat,low,high", [
    ("Blade", "hp", 2500, 8500), ("Pela", "effect_hit_rate", 20, 180),
    ("Firefly", "break_effect", 50, 250),
])
def test_profile_only_scores_observed_stats(catalog, key, stat, low, high):
    entry, = roster(catalog, key)
    assert panel_score(entry) == panel_score(replace(entry, stats=(("def", 900),))) == 0
    assert panel_score(replace(entry, stats=((stat, low),))) <= -5
    assert panel_score(replace(entry, stats=((stat, high),))) >= 5


def test_himeko_traces_in_pf(catalog):
    carry, *others = roster(catalog, "Himeko Herta Asta Gallagher")
    pf = EncounterConfig(Mode.PF)
    trained = score(catalog, (carry, *others), pf)
    low = score(catalog, (replace(carry, trace_ratio=.1), *others), pf)
    assert trained.score - low.score > 8


@pytest.mark.parametrize("stat,value", [("hp", 2100), ("def", 500)])
def test_support_readiness(catalog, stat, value):
    support, *others = roster(catalog, "Asta Blade Pela Gallagher")
    empty = replace(support, cone_empty=True, stats=((stat, value),))
    ready = replace(support, cone=catalog.get_light_cone_spec("轮契"), cone_level=80)
    risky = score(catalog, (empty, *others))
    assert reason(risky, "empty_cone").value < 0 and reason(risky, "fragile").value < 0
    assert risky.score < score(catalog, (ready, *others)).score
    alternative = replace(ready, spec=catalog.characters["Tingyun"])
    assert "Tingyun" in ids(plan(catalog, (empty, alternative, *others)).teams[0])


def test_implant_targets_main_dps(catalog):
    entries = roster(catalog, "Blade SilverWolf Asta Gallagher")
    off = score(catalog, entries, EncounterConfig(weaknesses=frozenset({Element.Quantum})))
    on = score(catalog, entries, EncounterConfig(weaknesses=frozenset({Element.Wind})))
    assert reason(off, "weakness_implant").value > 0
    assert "weakness_implant" not in {r.code for r in on.reasons}


def test_smooth_ranking_above_display_cap(catalog):
    encounter = EncounterConfig(Mode.AS, frozenset(Element), intel=EnemyIntel(effects=("击破", "深魇蝗灾")))
    entries = roster(catalog, "Firefly Fugue RuanMei Gallagher", trace_ratio=1, cone_level=80,
                     eidolon=2, stats=(("break_effect", 250), ("spd", 155)))
    teams = [score(catalog, (replace(entries[0], stats=entries[0].stats + (("atk", atk),)), *entries[1:]),
                   encounter) for atk in (2600, 2800, 3000)]
    a, b, c = [team.rank_score for team in teams]
    assert 100 < a < b < c and c - b < b - a
    assert all(team.score == 100 for team in teams)


def test_minimum_offense(catalog):
    supports = roster(catalog, "Asta Pela Tingyun Gallagher", trace_ratio=1)
    assert plan(catalog, supports).error == "no_feasible_team"
    weak = roster(catalog, "Blade", level=1, trace_ratio=.1)
    assert "Blade" in ids(plan(catalog, supports + weak).teams[0])
    subs = roster(catalog, "Herta Jade")
    assert all(Role.SUB_DPS in e.spec.strategy.roles for e in subs)
    assert {"Herta", "Jade"} <= ids(plan(catalog, supports + subs).teams[0])


def test_forms_locks_exclusions_and_order(catalog):
    entries = roster(catalog, "March7th March7thImaginary Blade Clara Asta Pela Gallagher Bailu Herta Jade")
    first = EncounterConfig(locked_ids=frozenset({"March7th"}), excluded_ids=frozenset({"Blade"}))
    second = EncounterConfig(locked_ids=frozenset({"Clara"}))
    result = plan(catalog, entries, first, second)
    a, b = result.teams
    assert "March7th" in ids(a) and "Blade" not in ids(a) and "Clara" in ids(b)
    assert len({m.spec.form_group for t in result.teams for m in t.members}) == 8
    assert plan(catalog, entries[::-1], first, second) == result
    conflict = replace(second, locked_ids=frozenset({"March7thImaginary"}))
    impossible = plan(catalog, entries, first, conflict)
    assert not impossible.teams and impossible.error == "no_feasible_team"


def test_two_best_single_swaps(catalog):
    entries = roster(catalog, "Blade Asta Pela Gallagher", trace_ratio=.1) + roster(
        catalog, "Clara Tingyun Welt Bailu", trace_ratio=1)
    node = Node(entries, EncounterConfig(), catalog, True, set())
    start = (0, 1, 2, 3)
    node.insert(start)
    best, = improve([node], [start])
    assert len(set(best) - set(start)) == 2
    assert len(node.candidates) == 3
    middle = next(team for team in node.candidates if team not in (start, best))
    assert len(set(middle) - set(start)) == len(set(best) - set(middle)) == 1
    assert node.rank(best) > node.rank(middle) > node.rank(start)
    # A third improvement is possible, so convergence cannot explain the limit.
    further, = improve([node], [best])
    assert node.rank(further) > node.rank(best)


@pytest.mark.parametrize("size,count", [(50, 2), (97, 3)])
def test_plan_latency(catalog, size, count):
    entries = tuple(RosterEntry(catalog.characters[k]) for k in sorted(catalog.characters)[:size])
    assert len(entries) == size
    request = TeamRequest(entries, tuple(EncounterConfig(Mode.PF, frozenset({e}))
                                         for e in list(Element)[:count]))
    service = TeamBuilderService(catalog)
    expected = service.plan(request)
    assert len(expected.teams) == count
    assert len({m.spec.form_group for t in expected.teams for m in t.members}) == 4 * count
    samples = []
    for _ in range(40):
        start = perf_counter()
        result = service.plan(request)
        samples.append((perf_counter() - start) * 1000)
        assert result == expected
    p95 = sorted(samples)[37]  # nearest rank, 38th of 40
    print(f"{size} characters / {count} teams P95 = {p95:.3f} ms")
    assert p95 < 200

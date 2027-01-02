"""独立版从任务入口使用真实解析、求解及挑战配置，替换游戏和系统账号读取。"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ruamel.yaml import YAML

from module.accounts import runtime
from module.accounts.layers import make_shared_state_claim
from tasks import challenge, character_export
from utils import paths
from module.team_builder import EncounterConfig
from module.team_builder.rosters import ROSTER_CACHE_TTL_SECONDS, RosterStore, scan_token

ORIGINAL_EXPORT_RUN = character_export.CharacterExport.run


@pytest.fixture
def world(tmp_path, monkeypatch):
    defaults = YAML(typ='safe').load(Path('assets/config/config.example.yaml'))
    env = SimpleNamespace(uid=123456789, scans=0, games=[], defaults=defaults)
    monkeypatch.setattr(challenge.edition, 'SMART_TEAM', True)
    monkeypatch.setattr(paths, 'characters_path', lambda partial=False: str(tmp_path / (
        'characters.partial.json' if partial else 'characters.json')))
    monkeypatch.setattr(runtime, 'current_login', lambda *a, **kw: env.uid)
    monkeypatch.setattr(runtime, 'check_client', Mock())
    monkeypatch.setattr(runtime, 'server_for_path', lambda _: 'cn')
    monkeypatch.setattr(challenge, 'cfg', SimpleNamespace(
        **defaults, bound_account=None, get_game_hotkey=lambda *a: 'e', get_value=defaults.get))
    monkeypatch.setattr(challenge, 'game_option_enabled', lambda *a: True)
    from module.config import platform
    monkeypatch.setattr(platform, 'get_control_backend', lambda _: 'local')

    def scan(export):
        env.scans += 1
        data = dict(schema_version=1, complete=True, walk_complete=True, characters=[
            dict(name=n, level=80) for n in 'Asta JingYuan Tingyun Huohuo FuXuan Bronya Pela Qingque Himeko Herta Gallagher Firefly RuanMei Robin Kafka Bailu'.split()
        ], exported_at=datetime.now(timezone.utc).isoformat(), failed=[],
            account_claim=make_shared_state_claim(env.uid, 'cn'))
        for row in data["characters"]:
            row["checked_at"] = data["exported_at"]
        env.edit(data)
        Path(export.output).write_text(json.dumps(data), encoding='utf-8')
        return True

    env.edit = lambda data: None
    monkeypatch.setattr(character_export.CharacterExport, 'run', scan)
    monkeypatch.setattr(character_export, 'CharacterReader', Mock())
    def play(game):
        if game.prepare_auto_team:
            game.prepare_auto_team()
            game.prepare_auto_team = None
        env.games.append(game)
        return True
    for cls in (challenge.MemoryOfChaos, challenge.PureFiction, challenge.Apocalyptic):
        monkeypatch.setattr(cls, 'run', play)
    return env


def test_single_then_full_reuses_verified_roster(world, monkeypatch):
    from tasks.daily import daily
    from tasks.base import task_steps
    monkeypatch.setattr(task_steps, "screen", Mock())
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())

    assert challenge.start('memoryofchaos')
    modes = ('forgottenhall', 'purefiction', 'apocalyptic')
    monkeypatch.setattr(daily, 'cfg', challenge.cfg)
    monkeypatch.setattr(daily.plan, 'main_order', lambda cfg: modes)
    for prefix in modes:
        setattr(challenge.cfg, prefix + '_enable', True)
        setattr(challenge.cfg, prefix + '_timestamp', 0)
    assert daily.Daily.start()
    assert world.scans == 1
    assert [g.name for g in world.games] == ['混沌回忆', '混沌回忆', '虚构叙事', '末日幻影']
    for game in world.games:
        assert len({k for k, _ in game.team1 + game.team2}) == 8
    assert challenge.cfg.forgottenhall_team1 == challenge._EXAMPLE_TEAMS[0]
    challenge.cfg.forgottenhall_enable = False
    assert daily.Daily.start()
    assert [g.name for g in world.games[4:]] == ['虚构叙事', '末日幻影']
    world.uid += 1
    assert challenge.start('purefiction')
    assert world.scans == 2


@pytest.mark.parametrize('last,count', [(11, 2), (12, 3)])
def test_stellar_only_at_highest(world, last, count):
    world.defaults['forgottenhall_stellar_enable'] = True
    challenge.cfg.forgottenhall_level = [10, last]
    assert challenge.start('memoryofchaos')
    game = world.games[0]
    game.stellar.validate_teams()
    teams = [game.team1, game.team2, game.stellar.team3][:count]
    assert len({k for team in teams for k, _ in team}) == 4 * count
    if count == 2:
        assert game.stellar.team3 == [['DanHeng', -1]]


@pytest.mark.parametrize('bad', ['partial', 'empty', 'failed', 'few', 'mismatch', 'switch'])
def test_no_fallback_to_examples(world, bad):
    def edit(data):
        if bad == 'switch':
            world.uid += 1
        else:
            if bad == 'partial':
                del data["walk_complete"]
            data.update({'partial': dict(complete=False), 'empty': dict(characters=[]),
                         'failed': dict(failed=['x']), 'few': dict(characters=data['characters'][:7]),
                         'mismatch': dict(account_claim=make_shared_state_claim('999999999', 'cn'))}[bad])
    world.edit = edit
    with pytest.raises(RuntimeError):
        challenge.start('memoryofchaos')
    assert not world.games


def test_bound_account_mismatch_stops_before_scan(world):
    challenge.cfg.bound_account = '999999999'
    with pytest.raises(RuntimeError, match='账号'):
        challenge.start('purefiction')
    assert not world.games and not world.scans


@pytest.mark.parametrize('reason', ['expired', 'future', 'unknown', 'broken', 'interrupted'])
def test_refresh_invalid_cache(world, tmp_path, reason):
    assert challenge.start('memoryofchaos')
    cache = RosterStore(world.uid, 'cn').target
    data = json.loads(cache.read_text(encoding='utf-8'))
    if reason in ('expired', 'future'):
        age = ROSTER_CACHE_TTL_SECONDS + 60 if reason == 'expired' else -3600
        data['exported_at'] = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
    elif reason == 'unknown':
        del data['account_claim']
    cache.write_text('{' if reason == 'broken' else json.dumps(data), encoding='utf-8')
    if reason == 'interrupted':
        import os
        partial = Path(paths.characters_path(partial=True))
        partial.touch()
        os.utime(partial, (cache.stat().st_mtime + 1,) * 2)
    assert challenge.start('apocalyptic')
    assert world.scans == 2


def test_unknown_login_only_uses_fresh_scan(world, tmp_path):
    world.uid = None
    assert challenge.start('memoryofchaos')
    assert challenge.start('purefiction')
    assert world.scans == 2
    assert not list(tmp_path.glob("*.json"))


def test_failed_scan_never_uses_old_or_manual_file(world, tmp_path, monkeypatch):
    assert challenge.start('memoryofchaos')
    manual = Path(paths.characters_path())
    RosterStore(world.uid, 'cn').target.rename(manual)
    original = manual.read_bytes()
    assert challenge.start('apocalyptic')
    assert world.scans == 1
    world.uid += 1
    monkeypatch.setattr(character_export.CharacterExport, 'run', Mock(return_value=False))
    with pytest.raises(RuntimeError, match='扫描未完成'):
        challenge.start('purefiction')
    assert len(world.games) == 2 and manual.read_bytes() == original


def test_partial_custom_stellar_not_overwritten(world):
    world.defaults.update(forgottenhall_stellar_enable=True, forgottenhall_team3=[['Asta', 1]])
    world.defaults["forgottenhall_team_source"] = "inherit"
    assert challenge.start("memoryofchaos")
    assert world.defaults["forgottenhall_team3"] == [["Asta", 1]]
    assert len(world.games[-1].stellar.team3) == 4


def test_change_after_solving_aborts_before_game(world, monkeypatch):
    from tasks.challenge import auto_team
    convert = auto_team.challenge_config

    def switch(*args):
        world.uid += 1
        return convert(*args)

    monkeypatch.setattr(auto_team, 'challenge_config', switch)
    with pytest.raises(RuntimeError, match='账号'):
        challenge.start('purefiction')
    assert not world.games


def test_real_export_writer_then_verified_reuse(world, monkeypatch, tmp_path):
    monkeypatch.setattr(character_export.CharacterExport, 'run', ORIGINAL_EXPORT_RUN)
    monkeypatch.setattr(character_export, 'screen', Mock())
    monkeypatch.setattr(character_export, '_account_metadata', lambda: {
        'account_claim': make_shared_state_claim(world.uid, 'cn')})

    def walk(export):
        world.scans += 1
        export.characters = [dict(name=n, level=80, warnings=[], checked_at=datetime.now(timezone.utc).isoformat())
                             for n in 'Asta Himeko Herta Gallagher Firefly RuanMei Robin Kafka Bailu'.split()]
        export._save(export.partial, False)
        return True

    monkeypatch.setattr(character_export.CharacterExport, '_walk_with_restarts', walk)
    assert challenge.start('purefiction')
    assert challenge.start('memoryofchaos')
    assert world.scans == 1
    assert list(tmp_path.glob('*.json')) == [RosterStore(world.uid, 'cn').target]
    for game in world.games:
        assert all(key not in ('FuXuan', 'JingYuan') for key, _ in game.team1 + game.team2)


def test_switch_back_and_legacy_cache_are_reusable(world, tmp_path):
    first = world.uid
    assert challenge.start('purefiction')
    store = RosterStore(first, "cn")
    store.target.rename(store.auto)
    assert challenge.start('purefiction')
    assert world.scans == 1
    world.uid += 1
    assert challenge.start('apocalyptic')
    assert world.scans == 2
    world.uid = first
    assert challenge.start('memoryofchaos')
    assert world.scans == 2


@pytest.mark.parametrize("action", ["ok", "switch", "conflict", "stale", "interrupted"])
def test_repair_is_bound_to_preview_and_account(world, monkeypatch, action):
    import module.config
    from module.team_builder import load_catalog
    monkeypatch.setattr(module.config, "cfg", challenge.cfg)
    world.edit = lambda data: data["characters"][0].update(warnings=["攻击力 数值未识别"], path="同谐")
    assert challenge.start("memoryofchaos")
    store = RosterStore(world.uid, "cn")
    old, report = store.select(load_catalog())
    assert report.warning_count == 1
    token = scan_token(store, store.revision(), True)
    original = store.target.read_bytes()
    if action == "stale":
        store.target.write_bytes(original + b" ")
    def scan(job):
        assert job.targets == {("Asta", "同谐")}
        data = dict(old, characters=[dict(old["characters"][0], level=70, warnings=[])])
        Path(job.output).write_text(json.dumps(data), encoding="utf-8")
        job.walk_complete = action != "interrupted"
        if action == "switch":
            world.uid += 1
        elif action == "conflict":
            store.target.write_bytes(original + b" ")
        return job.walk_complete

    monkeypatch.setattr(character_export.CharacterExport, "run", scan)
    if action == "ok":
        assert character_export.smart_scan(token)
        new, report = store.select(load_catalog())
        assert not report.warning_count and new["characters"][0]["level"] == 70
        assert new["characters"][1:] == old["characters"][1:]
        assert challenge.start("purefiction")
        assert world.scans == 1
    else:
        with pytest.raises((RuntimeError, ValueError)):
            character_export.smart_scan(token)
        assert store.target.read_bytes() == original + (b" " if action in ("conflict", "stale") else b"")


def test_verified_gui_scan_reused_by_automatic_challenge(world, monkeypatch):
    import module.config
    from module.team_builder import load_catalog
    monkeypatch.setattr(module.config, "cfg", challenge.cfg)
    store = RosterStore(world.uid, "cn")
    original = character_export.CharacterExport.run

    def scan(job):
        job.walk_complete = True
        return original(job)

    monkeypatch.setattr(character_export.CharacterExport, "run", scan)
    assert character_export.smart_scan(scan_token(store, store.revision(), False))
    data, report = store.select(load_catalog())
    assert data and len(report.entries) == 16
    assert challenge.start("memoryofchaos")
    assert world.scans == 1
    assert not store.manual.exists()


def test_incomplete_scan_preserves_complete_file_and_is_repairable(world):
    from module.team_builder import load_catalog
    assert challenge.start("memoryofchaos")
    store = RosterStore(world.uid, "cn")
    original = store.target.read_bytes()
    data = json.loads(original)
    failed = [dict(name="黑塔", path="智识")]
    store.publish(dict(data, complete=False, failed=failed), store.revision())
    assert store.target.read_bytes() == original
    assert store.select(load_catalog())[1].failed == failed
    store.publish(data, store.revision())
    assert store.select(load_catalog())[1].complete


def test_same_uid_different_server_and_other_account_partial(world, monkeypatch):
    assert challenge.start("memoryofchaos")
    cn = RosterStore(world.uid, "cn")
    other = RosterStore(world.uid, "global")
    assert other.target != cn.target
    cn.partial.write_text(json.dumps(dict(account_claim=make_shared_state_claim("999999999", "cn"))), encoding="utf-8")
    assert challenge.start("purefiction")
    assert world.scans == 1
    monkeypatch.setattr(runtime, "server_for_path", lambda _: "global")
    world.edit = lambda data: data.update(account_claim=make_shared_state_claim(world.uid, "global"))
    assert challenge.start("apocalyptic")
    assert world.scans == 2 and cn.target.exists() and other.target.exists()


def test_server_change_before_selection_stops_even_if_uid_unchanged(world, monkeypatch):
    from tasks.challenge import auto_team
    build = auto_team.challenge_config

    def change_server(*args):
        result = build(*args)
        monkeypatch.setattr(runtime, "server_for_path", lambda _: "global")
        return result

    monkeypatch.setattr(auto_team, "challenge_config", change_server)
    with pytest.raises(RuntimeError, match="区服"):
        challenge.start("memoryofchaos")
    assert not world.games


def _panel(rows):
    from PIL import Image
    image = Image.new("RGB", (1920, 1080), "#202035")
    for node, row in enumerate(rows):
        for i, key in enumerate(row):
            with Image.open(f"assets/images/share/character_panel/element_{key.lower()}.png") as icon:
                image.paste(icon.convert("RGB").resize((30, 30)), (1100 + i * 32, 600 + node * 120))
    return image


def test_weakness_requires_complete_stable_rows(monkeypatch):
    from tasks.challenge import weakness
    from module.team_builder import Mode
    monkeypatch.setattr(weakness, 'time', SimpleNamespace(sleep=Mock()))
    rows = (("Fire", "Physical"), ("Ice", "Lightning"), ("Quantum", "Imaginary", "Wind"))
    image = _panel(rows)
    assert weakness.detect(image, Mode.PF, 3) == tuple(map(frozenset, rows))
    assert not weakness.detect(image, Mode.AS, 2)
    assert not weakness.detect(_panel([rows[0], ["Fire"]]), Mode.MOC, 2)
    camera = Mock()
    camera.take_screenshot.side_effect = [(image,), (_panel(rows[::-1]),)] * 3
    assert weakness.read(camera, Mode.AS, 3) == (frozenset(),) * 3


@pytest.mark.parametrize("mode", ["memoryofchaos", "purefiction", "apocalyptic"])
def test_level_refresh_replaces_weaknesses_and_checks_owner(world, mode, monkeypatch):
    import importlib
    from tasks.challenge import auto_team, weakness
    module = importlib.import_module("tasks.challenge." + mode)
    camera = Mock()
    for item in (module, weakness):
        monkeypatch.setattr(item, "time", SimpleNamespace(sleep=Mock()))
    monkeypatch.setattr(module, "auto", camera)
    assert challenge.start(mode)
    game = world.games[0]
    game.select_characters = game.select_buff = Mock(return_value=True)
    game.character_list.begin = Mock()
    rows = (("Fire", "Physical"), ("Ice", "Lightning"))
    camera.take_screenshot.return_value = (_panel(rows),)
    encounter = Mock(wraps=auto_team.EncounterConfig)
    monkeypatch.setattr(auto_team, "EncounterConfig", encounter)
    assert game.prepare_level(True)
    assert [c.args[1] for c in encounter.call_args_list] == list(map(frozenset, rows))
    camera.take_screenshot.return_value = (_panel([]),)
    assert game.prepare_level(True)
    assert not any(c.args[1] for c in encounter.call_args_list[-2:])
    world.uid += 1
    with pytest.raises(RuntimeError, match="账号"):
        game.prepare_level(True)
    assert game.character_list.begin.call_count == 2
    assert world.scans == 1


def test_unknown_valid_row_preserved_without_accepting_duplicates(world, tmp_path):
    from module.team_builder import load_catalog
    from module.team_builder.rosters import export_file
    assert challenge.start("purefiction")
    store = RosterStore(world.uid, "cn")
    data = store.check_import(store.target)
    row = dict(name="未来新角色", path="智识", level=80)
    data["characters"].append(row)
    export_file(tmp_path / "future.json", data)
    store.publish(store.check_import(tmp_path / "future.json"), store.revision())
    saved, report = store.select(load_catalog())
    assert saved == data and len(report.entries) == 16
    assert report.unsupported_count == 1 and report.invalid_count == 0
    data["characters"].append(row)
    export_file(tmp_path / "duplicate.json", data)
    with pytest.raises(ValueError):
        store.check_import(tmp_path / "duplicate.json")


def test_mixed_levels_rebuild_three_teams_before_stellar_validation(world, monkeypatch):
    from tasks.challenge import basechallenge, stellar, weakness
    world.defaults["forgottenhall_stellar_enable"] = True
    challenge.cfg.forgottenhall_level = [11, 12]
    assert challenge.start("memoryofchaos")
    game = world.games[0]
    runner = game.stellar
    camera = Mock()
    camera.take_screenshot.return_value = (_panel([["Fire", "Ice"], ["Wind", "Physical"], ["Lightning", "Quantum"]]),)
    monkeypatch.setattr(stellar, "auto", camera)
    monkeypatch.setattr(basechallenge, "auto", camera)
    for module in (basechallenge, stellar, weakness):
        monkeypatch.setattr(module, "time", SimpleNamespace(sleep=Mock()))
    runner.ensure_mode = runner._click_node_control = game.collect_rewards = Mock()
    game.character_list.select = Mock(return_value=True)

    def regular():
        game.refresh_teams(game, None, 2)
        runner.team3 = game.team1
        return True

    def highest():
        runner.validate_teams()
        runner._prepare_teams()
        return True

    game.start_challenges = regular
    runner.run = highest
    assert runner.run_selected_levels()
    assert game.character_list.select.call_count == 3
    assert len({k for team in (game.team1, game.team2, runner.team3) for k, _ in team}) == 12
    assert camera.take_screenshot.call_count == 2 and world.scans == 1


def test_file_change_before_level_does_not_clear_teams(world, monkeypatch):
    from tasks.challenge import memoryofchaos
    assert challenge.start("memoryofchaos")
    game = world.games[0]
    camera = Mock()
    camera.take_screenshot.return_value = (_panel([]),)
    monkeypatch.setattr(memoryofchaos, "auto", camera)
    store = RosterStore(world.uid, "cn")
    store.publish(store.check_import(store.target), store.revision())
    with pytest.raises(RuntimeError, match="角色库已变化"):
        game.prepare_level(True)
    camera.click_element.assert_not_called()


def test_run_scan_trace_stays_with_its_account_after_switch(world, monkeypatch, tmp_path):
    from utils import runs
    from module.team_builder import load_catalog
    from module.team_builder.adapter import parse_roster
    monkeypatch.setattr(runs, "runs_dir", lambda: str(tmp_path))
    for source in ("scan", "cache"):
        rid = runs.new_run_id()
        session = runs.RunSession(dict(run_id=rid, status="running"))
        monkeypatch.setattr(runs, "_current_session", session)
        assert challenge.start("memoryofchaos")
        snapshot = tmp_path / (rid + ".MOC.scan")
        data = json.loads(snapshot.read_bytes())
        assert data["scan"]["source"] == source
        assert "account_claim" not in data["replay"]
        assert parse_roster(data["replay"], load_catalog()).entries == RosterStore(world.uid, "cn").select(load_catalog())[1].entries
    before = snapshot.read_bytes()
    world.uid += 1
    monkeypatch.setattr(runs, "_current_session", runs.RunSession(dict(run_id=runs.new_run_id())))
    assert challenge.start("purefiction")
    assert snapshot.read_bytes() == before


@pytest.mark.parametrize("switch", [True, False])
def test_interrupted_scan_only_keeps_verified_diagnostic(world, tmp_path, monkeypatch, switch):
    from utils import runs
    rid = runs.new_run_id()
    monkeypatch.setattr(runs, "runs_dir", lambda: str(tmp_path))
    monkeypatch.setattr(runs, "_current_session", runs.RunSession(dict(run_id=rid)))
    store = RosterStore(world.uid, "cn")

    def interrupt(job):
        job.characters = [dict(name="流萤", level=80)]
        if switch:
            world.uid += 1
        raise RuntimeError("模拟中断")

    monkeypatch.setattr(character_export.CharacterExport, "run", interrupt)
    with pytest.raises(RuntimeError, match="模拟中断"):
        challenge.start("memoryofchaos")
    assert not store.target.exists()
    snapshot = tmp_path / (rid + ".MOC.scan")
    assert snapshot.exists() is not switch
    if not switch:
        assert json.loads(snapshot.read_bytes())["scan"]["source"] == "interrupted"


@pytest.mark.parametrize("walked", [True, False])
def test_partial_verified_roster_reaches_battle(world, monkeypatch, walked):
    from tasks.challenge import memoryofchaos, basechallenge, auto_team
    original = character_export.CharacterExport.run

    def scan(job):
        assert job.smart
        original(job)
        return False

    def edit(data):
        data.update(complete=False, walk_complete=walked, failed=[dict(name="黑塔", path="智识")])
        data["characters"] = [r for r in data["characters"] if r["name"] != "Herta"]

    world.edit = edit
    monkeypatch.setattr(character_export.CharacterExport, "run", scan)
    assert challenge.start("memoryofchaos")
    game = world.games[-1]
    monkeypatch.setattr(memoryofchaos, "auto", Mock())
    memoryofchaos.auto.take_screenshot.return_value = None
    memoryofchaos.auto.find_element.side_effect = lambda key, *a, **kw: key != "详情"
    monkeypatch.setattr(basechallenge, "auto", Mock())
    monkeypatch.setattr(memoryofchaos.time, "sleep", Mock())
    monkeypatch.setattr(auto_team.weakness, "read", lambda *_: (frozenset(),) * 2)
    game.character_list = Mock()
    game.click_message_box = Mock()
    game.start_battle = Mock(return_value=True)
    assert game.start_challenge(12)
    assert game.character_list.select.call_count == 2
    game.start_battle.assert_called_once_with(True)
    assert len({k for k, _ in game.team1 + game.team2}) == 8
    assert "Herta" not in dict(game.team1 + game.team2)
    assert not RosterStore(world.uid, "cn").target.exists()


@pytest.mark.parametrize("fault", ["switch", "selection"])
def test_smart_stops_before_start_if_selection_not_safe(world, monkeypatch, fault):
    from tasks.challenge import memoryofchaos, basechallenge, auto_team
    assert challenge.start("memoryofchaos")
    game = world.games[-1]
    monkeypatch.setattr(memoryofchaos, "auto", Mock())
    memoryofchaos.auto.take_screenshot.return_value = None
    memoryofchaos.auto.find_element.side_effect = lambda key, *a, **kw: key != "详情"
    monkeypatch.setattr(basechallenge, "auto", Mock())
    monkeypatch.setattr(memoryofchaos.time, "sleep", Mock())
    monkeypatch.setattr(auto_team.weakness, "read", lambda *_: (frozenset(),) * 2)
    game.character_list = Mock()
    game.start_level = Mock()

    def select(team):
        if team == game.team2:
            if fault == "switch":
                world.uid += 1
            else:
                return False
        return True

    game.character_list.select.side_effect = select
    if fault == "switch":
        with pytest.raises(RuntimeError, match="账号"):
            game.start_challenge(12)
    else:
        assert not game.start_challenge(12)
    game.start_level.assert_not_called()


@pytest.mark.parametrize("full", [True, False])
def test_gui_full_or_smart_worker_forces_refresh(world, monkeypatch, full):
    import module.config
    monkeypatch.setattr(module.config, "cfg", challenge.cfg)
    store = RosterStore(world.uid, "cn")
    original = character_export.CharacterExport.run

    row = dict(name="流萤", path="毁灭", level=80, warnings=[], skills=[{"level": 6}], eidolon=1,
               light_cone=dict(name="测试", path="毁灭", level=80, superimposition=1),
               checked_at=datetime.now(timezone.utc).isoformat())
    store.publish(dict(schema_version=1, complete=True, walk_complete=True, scan_mode="smart", failed=[],
                       characters=[row], exported_at=row["checked_at"],
                       account_claim=make_shared_state_claim(world.uid, "cn")), store.revision())

    def scan(job):
        assert not job.previous
        assert job.smart is not full
        job.walk_complete = True
        return original(job)

    monkeypatch.setattr(character_export.CharacterExport, "run", scan)
    token = scan_token(store, store.revision(), False, full=full)
    assert character_export.smart_scan(token)
    assert store.target.exists()
    with pytest.raises(RuntimeError, match="角色文件"):
        character_export.smart_scan(token)


@pytest.mark.parametrize("fault", ["unknown", "switch", "few", "other", "server", "invalid"])
def test_partial_scan_requires_account_and_enough_usable_roles(world, fault):
    def edit(data):
        data.update(complete=False, walk_complete=False, scan_mode="smart")
        if fault == "unknown":
            data.pop("account_claim")
        elif fault == "switch":
            world.uid += 1
        elif fault == "few":
            data["characters"] = data["characters"][:7]
        elif fault == "invalid":
            data.update(complete=True, walk_complete=True)
            data["characters"][0]["level"] = 999
        else:
            data["account_claim"] = make_shared_state_claim(
                world.uid if fault == "server" else 999999999, "global" if fault == "server" else "cn")
    world.edit = edit
    if fault == "invalid":
        assert challenge.start("memoryofchaos")
        game = world.games[-1]
        assert "Asta" not in dict(game.team1 + game.team2)
        assert RosterStore(world.uid, "cn").incomplete.exists()
    else:
        with pytest.raises(RuntimeError):
            challenge.start("memoryofchaos")
        assert not world.games


@pytest.mark.parametrize("walked", [False, True])
def test_recent_partial_cache_requires_finished_walk(world, walked):
    assert challenge.start("memoryofchaos")
    store = RosterStore(world.uid, "cn")
    original = store.target.read_bytes()
    data = json.loads(original)
    for row in data["characters"]:
        row["checked_at"] = data["exported_at"]
    data.update(complete=False, walk_complete=walked, scan_mode="smart")
    store.publish(data, store.revision())
    assert store.target.read_bytes() == original
    assert challenge.start("purefiction")
    assert world.scans == (1 if walked else 2)
    if walked:
        assert store.target.read_bytes() == original


def test_practice_is_single_floor_even_when_full_stars(world, monkeypatch):
    from tasks.challenge.basechallenge import BaseChallenge
    store = RosterStore(world.uid, 'cn')
    token = scan_token(store, store.revision(), False)
    world.defaults['forgottenhall_stellar_enable'] = True
    original = list(challenge.cfg.forgottenhall_level)
    assert challenge.practice(10, token)
    game = world.games[-1]
    assert game.practice and game.level_range == (10, 10) and not game.stellar.enabled
    game.prepare = Mock(return_value=True)
    game.stellar.ensure_mode = Mock()
    game.find_level = Mock(return_value=(1, 2))
    game.judge_stars = Mock(return_value=3)
    game.collect_rewards = game.save_timestamp_into_config = Mock()
    game.start_challenge = Mock(return_value=True)
    assert BaseChallenge.run(game)
    game.start_challenge.assert_called_once_with(10)
    game.collect_rewards.assert_not_called()
    assert list(challenge.cfg.forgottenhall_level) == original
    attempts = game.attempts(10)
    assert next(attempts)
    game.room, game.settled = 1, True
    assert list(attempts) == []


def test_practice_rejects_changed_scope_and_invalid_level(world, monkeypatch):
    store = RosterStore(world.uid, 'cn')
    token = scan_token(store, store.revision(), False)
    world.uid += 1
    with pytest.raises(RuntimeError, match="账号"):
        challenge.practice(10, token)
    for level in (0, True, 12):
        with pytest.raises(ValueError):
            challenge.practice(level, token)
    monkeypatch.setattr(challenge.edition, 'SMART_TEAM', False)
    with pytest.raises(ValueError):
        challenge.practice(10, token)
    assert not world.games and not world.scans


def test_smart_battle_captures_before_exit_and_replans_failed_room(world, monkeypatch):
    from tasks.base import task_steps
    from tasks.challenge import memoryofchaos, auto_team
    assert challenge.start("memoryofchaos")
    game = world.games[-1]
    camera = Mock()
    monkeypatch.setattr(memoryofchaos, "auto", camera)
    monkeypatch.setattr(memoryofchaos, "time", SimpleNamespace(sleep=Mock(), monotonic=lambda: 1))
    monkeypatch.setattr(auto_team.weakness, "read", lambda *_: (frozenset(),) * 2)
    events = []
    monkeypatch.setattr(task_steps, "save_error_screenshot", lambda _, **kw: events.append(kw["error"]))
    game.return_to_stage_list = lambda **kw: events.append("return")
    attempts = game.attempts(12)
    assert next(attempts)
    monkeypatch.setattr(auto_team.weakness, "inspect_enemies", lambda a, check, rows: rows)
    game.refresh_teams(game, camera, 2)
    before = game.last_groups
    game.begin_room(1)
    camera.find_element.side_effect = lambda key, *a, **kw: key.endswith("battle_pause.png")
    for _ in range(5):
        game.observe_auto(camera, challenge.cfg, True)
    assert camera.press_key.call_count == 2
    camera.find_element.side_effect = lambda key, *a, **kw: key.endswith(("back.png", "again.png"))
    assert not game.check_fight(5, first_room=True)
    assert len(events) == 3 and "建议属性未确认" in events[0]
    assert "第1间" in events[1] and events[2] == "return"
    assert next(attempts)
    game.refresh_teams(game, camera, 2)
    assert game.retry_room == 1 and game.attempt == 2
    assert game.last_groups[0] not in before
    assert list(attempts) == []


def test_timeout_and_switch_do_not_retry_or_attach_wrong_account(world, monkeypatch):
    from tasks.base import task_steps
    assert challenge.start("memoryofchaos")
    game = world.games[-1]
    attempts = game.attempts(12)
    assert next(attempts)
    game.begin_room(1)
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    game.battle_failure("timeout")
    assert list(attempts) == []
    world.uid += 1
    with pytest.raises(RuntimeError, match="账号"):
        game.battle_failure("failure")
    task_steps.save_error_screenshot.assert_called_once()


def test_single_mode_candidate_is_not_a_multi_mode_cache(world):
    def edit(data):
        data.update(complete=False, walk_complete=True, scan_mode="candidates",
                    candidate_mode="MOC", candidate_nodes=2)
    world.edit = edit
    assert challenge.start("memoryofchaos")
    assert challenge.start("memoryofchaos")
    assert world.scans == 2
    assert not RosterStore(world.uid, "cn").target.exists()
    assert challenge.start("purefiction")
    assert world.scans == 3
    world.uid += 1
    assert challenge.start("memoryofchaos")
    assert world.scans == 4


def test_shared_candidates_leave_full_library_intact(world):
    from module.team_builder import load_catalog
    assert challenge.start("memoryofchaos")
    store = RosterStore(world.uid, "cn")
    original = store.target.read_bytes()
    data = json.loads(original)
    from module.team_builder.models import PATHS_ZH
    catalog = load_catalog()
    index = [dict(r, is_trailblazer=False, scan_status="detailed", checked_at=data["exported_at"],
                  path=next(k for k, v in PATHS_ZH.items() if v == catalog.specs[r["name"]].path))
             for r in data["characters"]]
    data.update(characters=index, roster_index=index, complete=False, walk_complete=True,
                scan_mode="candidates", candidate_mode="MOC", candidate_nodes=2)
    store.publish(data, store.revision())
    assert store.target.read_bytes() == original
    assert store.select(load_catalog())[1].complete
    assert not store.select(load_catalog(), for_challenge=True)[1].complete
    assert challenge.start("purefiction") and challenge.start("apocalyptic")
    assert world.scans == 1
    assert not RosterStore(world.uid, "global").candidates.exists()
    data["characters"] = index[:-1]
    data["roster_index"] = [*index[:-1], dict(index[-1], scan_status="summary_only")]
    store.publish(data, store.revision())
    assert challenge.start("memoryofchaos")
    assert world.scans == 2


def test_weakness_recovers_after_animation(monkeypatch):
    from tasks.challenge import weakness
    from module.team_builder import Mode
    monkeypatch.setattr(weakness, "time", SimpleNamespace(sleep=Mock()))
    rows = (("Ice", "Lightning", "Wind"), ("Fire", "Physical"))
    image = _panel(rows)
    camera = Mock()
    camera.take_screenshot.side_effect = [(_panel([]),), (image,), (image,)]
    assert weakness.read(camera, Mode.MOC, 2) == tuple(map(frozenset, rows))


def test_already_auto_observed_without_toggle(world):
    assert challenge.start("memoryofchaos")
    game = world.games[-1]
    game.begin_room(2)
    camera = Mock()
    for _ in range(2):
        game.observe_auto(camera, challenge.cfg, False)
    assert game.auto_clear == 2
    camera.press_key.assert_not_called()
    game.observe_auto(camera, challenge.cfg, True)
    camera.press_key.assert_not_called()


def test_retry_preserves_first_room_and_feedback_is_scoped(world, monkeypatch):
    from tasks.challenge import auto_team
    from tasks.base import task_steps
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(auto_team.weakness, "read", lambda *_: (frozenset(),) * 2)
    monkeypatch.setattr(auto_team.weakness, "inspect_enemies", lambda a, check, rows: rows)
    challenge.start("memoryofchaos")
    game = world.games[-1]
    attempts = game.attempts(10)
    assert next(attempts)
    game.refresh_teams(game, Mock(), 2)
    first, second = game.last_groups
    game.begin_room(2)
    game.battle_failure("出现再来一次", settled=True)
    assert next(attempts)
    game.refresh_teams(game, Mock(), 2)
    assert game.last_groups[0] == first and game.last_groups[1] != second
    path = game.history_target.with_suffix(".MOC.10.feedback.json")
    assert auto_team._recent_failures(path, auto_team._feedback_key(game.floor_encounters))[2][1] == second
    assert not auto_team._recent_failures(path, auto_team._feedback_key([EncounterConfig(weaknesses={"Ice"}), EncounterConfig()]))
    for uid, server in ((world.uid + 1, "cn"), (world.uid, "global")):
        other = RosterStore(uid, server).target.with_suffix(".MOC.10.feedback.json")
        assert not auto_team._recent_failures(other, auto_team._feedback_key(game.floor_encounters))
    monkeypatch.setattr(auto_team, "time", lambda: 0)
    assert not auto_team._recent_failures(path, auto_team._feedback_key(game.floor_encounters))


def test_battle_frame_is_scoped_and_released(world, monkeypatch):
    from tasks.base import task_steps
    save = Mock()
    monkeypatch.setattr(task_steps, "save_error_screenshot", save)
    challenge.start("memoryofchaos")
    game = world.games[-1]
    assert next(game.attempts(8))
    camera = Mock()
    camera.take_screenshot.return_value = (_panel([]),)
    game.begin_room(1)
    game.observe_auto(camera, challenge.cfg, False)
    assert game.before_failure is not None
    game.battle_failure("timeout")
    assert save.call_count == 2 and "frame" in save.call_args_list[0].kwargs
    assert game.before_failure is None
    game.begin_room(2)
    game.observe_auto(camera, challenge.cfg, False)
    world.uid += 1
    with pytest.raises(RuntimeError):
        game.battle_failure("timeout")
    assert save.call_count == 2


def test_close_alternative_when_carry_cone_unverified():
    from module.team_builder import DisjointTeamSolver, EncounterConfig, Mode, load_catalog
    from module.team_builder.adapter import parse_roster
    from tasks.challenge.auto_team import _choose

    rows = [dict(name=k, level=80, light_cone={"equipped": True}) for k in
            "Firefly Fugue RuanMei Lingsha DrRatio SilverWolf Sparkle Aventurine Kafka Jiaoqiu".split()]
    rows[4]["light_cone"] = None
    rows[4]["cone_empty"] = True
    solver = DisjointTeamSolver()
    nodes = [EncounterConfig(Mode.MOC)] * 2
    for pool, expected in ((rows, False), (rows[:8], True)):
        entries = parse_roster(dict(schema_version=1, characters=pool), load_catalog()).entries
        assert entries[4].cone_empty and entries[4].cone_unconfirmed
        result = _choose(entries, nodes, solver, None, (), {})
        assert any("DrRatio" in t.groups for t in result.teams) is expected


def test_auto_conflict_and_lost_hud_never_toggle(world):
    challenge.start("memoryofchaos")
    game = world.games[-1]
    game.begin_room(1)
    camera = Mock()
    for visible in (True, False):
        camera.find_element.return_value = visible
        for _ in range(3):
            game.observe_auto(camera, challenge.cfg, True)
    camera.press_key.assert_not_called()
    assert game.auto_clear == game.auto_highlight == 0


def test_enemy_waves_and_safe_return(monkeypatch):
    from PIL import Image
    from tasks.challenge import weakness
    monkeypatch.setattr(weakness, "time", SimpleNamespace(sleep=Mock()))
    frame = _panel([])
    rows = ((("Physical", "Fire", "Wind"), ("Physical", "Fire", "Ice")), (("Physical", "Fire"),))
    for row, wave in enumerate(rows):
        for col, card in enumerate(wave):
            for j, key in enumerate(card):
                with Image.open(f"assets/images/share/character_panel/element_{key.lower()}.png") as icon:
                    frame.paste(icon.convert("RGB").resize((20, 20)), (80+162*col+23*j, 330+122*row))
    assert weakness.enemy_waves(frame) == tuple(tuple(map(frozenset, wave)) for wave in rows)
    assert not weakness.enemy_waves(_panel([]))
    camera = Mock()
    camera.find_element.side_effect = [True, True, True, True, True, False] * 2
    camera.take_screenshot.return_value = (frame,)
    known = frozenset(("Ice", "Lightning"))
    monkeypatch.setattr(weakness, "_text", lambda *_: "")
    result = weakness.inspect_enemies(camera, Mock(), (EncounterConfig(weaknesses=known), EncounterConfig()))
    assert result[0].weaknesses == known and result[1].weaknesses == {"Physical", "Fire"}
    assert result[0].intel.waves == result[1].intel.waves == weakness.enemy_waves(frame)
    assert camera.click_element_with_pos.call_count == camera.press_key.call_count == 2


def test_enemy_detail_missing_or_unsafe(monkeypatch):
    from tasks.challenge import weakness
    monkeypatch.setattr(weakness, "time", SimpleNamespace(sleep=Mock()))
    rows = (EncounterConfig(),) * 2
    camera = Mock()
    camera.take_screenshot.return_value = None
    camera.find_element.side_effect = [True, False] * 2
    assert weakness.inspect_enemies(camera, Mock(), rows) == rows
    camera.find_element.side_effect = [True, True]
    with pytest.raises(RuntimeError, match="账号"):
        weakness.inspect_enemies(camera, Mock(side_effect=[None, RuntimeError("账号")]), rows)
    camera.click_element_with_pos.assert_not_called()
    camera.find_element.side_effect = [True, True, False, False]
    with pytest.raises(RuntimeError, match="无法确认"):
        weakness.inspect_enemies(camera, Mock(), rows)
    camera.press_key.assert_not_called()
    camera.take_screenshot.return_value = None
    camera.find_element.side_effect = [True] * 6
    with pytest.raises(RuntimeError, match="返回"):
        weakness.inspect_enemies(camera, Mock(), rows)
    camera.press_key.assert_called_once_with("esc")


@pytest.mark.parametrize("confirmed", [True, False])
def test_enemy_details_once_per_confirmed_floor(world, monkeypatch, confirmed):
    from module.team_builder.models import EnemyIntel
    from tasks.challenge import weakness
    from tasks.base import task_steps
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(weakness, "read", lambda *_: (frozenset(),) * 2)
    rows = (("Fire", "Physical"), ("Ice", "Lightning"))
    complete = tuple(EncounterConfig(weaknesses=frozenset(row), intel=EnemyIntel(((frozenset(row),),) * 2))
                     for row in rows)
    partial = (complete[0], EncounterConfig(weaknesses=frozenset(rows[1])))
    retry = (EncounterConfig(weaknesses=frozenset({"Ice"})), complete[1])
    inspect = Mock(side_effect=[complete if confirmed else partial, retry, complete])
    monkeypatch.setattr(weakness, "inspect_enemies", inspect)
    assert challenge.start("memoryofchaos")
    game = world.games[-1]
    attempts = game.attempts(8)
    assert next(attempts)
    game.refresh_teams(game, Mock(), 2)
    assert game.floor_encounters.waves_confirmed is confirmed
    game.begin_room(1)
    game.battle_failure("出现再来一次", settled=True)
    assert next(attempts)
    game.refresh_teams(game, Mock(), 2)
    assert inspect.call_count == (1 if confirmed else 2)
    assert game.floor_encounters.waves_confirmed is True
    assert game.floor_encounters == complete
    from module.team_builder import calibration
    assert game.save_battle.args[1]["intel_fingerprint"] == calibration.intel_fingerprint(complete)
    assert next(game.attempts(10))
    game.refresh_teams(game, Mock(), 2)
    assert inspect.call_count == (2 if confirmed else 3)


def test_two_wave_score_and_cache_separate_same_suggestions():
    from module.team_builder import DisjointTeamSolver, load_catalog, score_team, RosterEntry
    from module.team_builder.scoring import SearchContext, _eval_score
    from module.team_builder.models import EnemyIntel
    catalog = load_catalog()
    pool = [RosterEntry(catalog.resolve(k)) for k in
            "Firefly Fugue RuanMei Lingsha Kafka Jiaoqiu Sparkle Aventurine".split()]
    fire = frozenset(("Fire", "Physical", "Wind"))
    ice = frozenset(("Ice", "Lightning"))
    a = EncounterConfig(weaknesses=fire, intel=EnemyIntel(((fire,), (fire,)), "深魇蝗灾"))
    b = EncounterConfig(weaknesses=fire, intel=EnemyIntel(((ice,), (ice,))))
    assert score_team(pool[:4], a).score > score_team(pool[:4], b).score
    result = DisjointTeamSolver().solve_nodes(pool, [a, b])[0]
    assert not result.teams[0].groups & result.teams[1].groups
    for team, node in zip(result.teams, (a, b)):
        assert team.score == score_team(team.members, node).score
        assert team.score == _eval_score(range(4), SearchContext(team.members, node))
        assert "逐波" in "".join(team.reasons)


def test_detail_name_guard():
    from tasks.challenge import weakness
    card = frozenset(("Physical", "Fire", "Wind"))
    rows = ((card,), (card,))
    assert weakness.boss_name("示死祸源：深魔蝗灾", rows) == "深魇蝗灾"
    assert not weakness.boss_name("示死祸源：深魔蝗灾", ((card,), (frozenset(("Ice", "Lightning")),)))
    assert not weakness.boss_name("未知蝗灾", rows)


def test_mechanic_evidence_and_feedback_key(monkeypatch):
    from dataclasses import replace
    from tasks.challenge import weakness, auto_team
    from module.team_builder.models import EnemyIntel
    from module.ocr import ocr
    card = frozenset(("Fire", "Lightning", "Wind"))
    waves = ((card,), (card,))
    assert weakness.boss_name("史瓦罗", waves) == "史瓦罗"
    assert weakness.basic_boost("我方全体目标造成的普攻伤害提高50%")
    assert not weakness.basic_boost("敌方全体目标造成的普攻伤害提高50%")
    low = Mock(return_value=[([], ("史瓦罗", .7))])
    monkeypatch.setattr(ocr, "recognize_multi_lines", low)
    assert not weakness._text(_panel([]), (80, 176, 750, 245))
    low.side_effect = RuntimeError("OCR unavailable")
    assert not weakness._text(_panel([]), (80, 176, 750, 245))
    node = EncounterConfig(weaknesses=card, intel=EnemyIntel(waves, "史瓦罗"))
    keys = {json.dumps(auto_team._feedback_key([replace(node, intel=intel), node]))
            for intel in (None, node.intel, EnemyIntel(waves), EnemyIntel(waves, "史瓦罗", True),
                          EnemyIntel(((card, card), (card,)), "史瓦罗"))}
    assert len(keys) == 5


def test_details_to_score_with_buff_and_fallback(monkeypatch):
    from tasks.challenge import weakness
    from module.team_builder import load_catalog, score_team, RosterEntry
    camera = Mock()
    camera.find_element.side_effect = [True, True, True, True, True, False, True, False]
    camera.take_screenshot.return_value = (_panel([]),)
    monkeypatch.setattr(weakness, "time", SimpleNamespace(sleep=Mock()))
    monkeypatch.setattr(weakness, "_text", Mock(side_effect=["我方全体目标造成的普攻伤害提高50%", "史瓦罗"]))
    card = frozenset(("Fire", "Lightning", "Wind"))
    monkeypatch.setattr(weakness, "enemy_waves", lambda frame: ((card,), (card,)))
    original = EncounterConfig(weaknesses=card)
    first, second = weakness.inspect_enemies(camera, Mock(), (original, original))
    assert first.intel.boss == "史瓦罗" and not second.intel.waves
    catalog = load_catalog()
    team = [RosterEntry(catalog.resolve(k)) for k in ("Blade", "Bronya", "Pela", "Bailu")]
    result = score_team(team, first)
    assert "机械臂" in "".join(result.reasons) and "普攻增益" in "".join(result.reasons)
    assert score_team(team, second).score == pytest.approx(score_team(team, original).score + .6)
    assert result.components["weakness"] <= 100


@pytest.mark.parametrize("mode,prefix", [("memoryofchaos", "forgottenhall"), ("purefiction", "purefiction"),
                                         ("apocalyptic", "apocalyptic")])
def test_explicit_source_preserves_saved_teams(world, mode, prefix):
    saved = [["Firefly", -1]]
    setattr(challenge.cfg, prefix + "_team1", saved)
    world.defaults[prefix + "_team_source"] = "manual"
    assert challenge.start(mode) and world.scans == 0
    world.defaults[prefix + "_team_source"] = "auto"
    assert challenge.start(mode) and world.scans == 1
    assert len(world.games[-1].team1) == 4 and saved == [["Firefly", -1]]


def test_pf_result_requires_consistent_evidence():
    from tasks.challenge.settlement import parse
    rows = ["挑战失败", "积分8400", "节点—5600", "节点二 2800", "通关目标", "获得30000分"]
    assert parse(rows) == (False, 8400, (5600, 2800), 30000)
    assert parse(rows[1:])[0] is False
    assert parse(["挑战成功", *rows[1:]])[0] is None
    assert parse(["挑战结束", "获得30000分"])[0] is None
    assert parse(["积分8401", *rows[2:]])[2] is None
    assert parse(["挑战成功", "积分40000", "节点一10000", "节点二30000"])[0] is True


def test_apocalyptic_nodes_effects_and_noise(monkeypatch):
    from tasks.challenge import weakness
    from module.team_builder import Mode
    rows = (("Fire", "Physical"), ("Ice", "Lightning"))
    image = _panel([["Wind"], *rows])
    assert weakness.detect(image, Mode.AS, 2) == tuple(map(frozenset, rows))
    assert not weakness.detect(image, Mode.PF, 2)
    monkeypatch.setattr(weakness, "_text", lambda *a: "节点一首领弱点击破后受到的伤害提高")
    brief = weakness.boss_brief(image)
    assert brief[0] == 0
    camera = Mock()
    camera.take_screenshot.return_value = (image,)
    nodes = weakness.inspect_nodes(camera, [EncounterConfig(Mode.AS)] * 2, dict([brief]))
    assert nodes[0].intel.effects == ("破韧易伤",) and not nodes[1].intel.effects
    assert weakness.effects("我方全体目标造成的追加攻击伤害提高") == ("追加攻击",)
    assert not weakness.effects("敌方全体目标造成的追加攻击伤害提高")


def test_joint_retry_and_no_unverified_win(world, monkeypatch):
    from tasks.challenge import purefiction, weakness
    from module.ocr import ocr
    from tasks.base import task_steps
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(purefiction, "time", SimpleNamespace(sleep=Mock(), monotonic=lambda: 1))
    camera = Mock()
    camera.find_element.side_effect = lambda key, *a, **kw: key == "返回虚构叙事"
    monkeypatch.setattr(purefiction, "auto", camera)
    monkeypatch.setattr(weakness, "read", lambda *_: (frozenset(["Physical", "Lightning"]), frozenset(["Fire", "Quantum"])))
    assert challenge.start("purefiction")
    game = world.games[-1]
    game.return_to_stage_list = Mock()
    game.is_battle_active = lambda: False
    attempts = game.attempts(4)
    assert next(attempts)
    game.refresh_teams(game, camera, 2)
    previous = game.last_groups
    game.begin_room(2)
    camera.take_screenshot.return_value = (_panel([]),)
    rows = ["积分8400", "节点一5600", "节点二2800", "通关目标", "获得30000分"]
    monkeypatch.setattr(ocr, "recognize_multi_lines", lambda _: [([], (t, .95)) for t in rows])
    assert not game.check_fight(5, final=True)
    from tasks.challenge.auto_team import _recent_failures, _feedback_key, _pair
    saved = _recent_failures(game.history_target.with_suffix(".PF.4.feedback.json"), _feedback_key(game.floor_encounters))
    assert set(saved) == {0} and saved[0][1] == _pair(previous)
    path = game.history_target.with_suffix(".PF.4.feedback.json")
    record, = json.loads(path.read_text(encoding="utf-8"))["history"]
    assert record["node_scores"] == [5600, 2800] and record["settlement"] == "low_score"
    assert next(attempts) and game.retry_room == (5600, 2800)
    game.refresh_teams(game, camera, 2)
    assert len(set.union(*map(set, game.last_groups))) == 8
    assert game.last_groups != previous
    game.begin_room(2)
    rows.clear()
    assert not game.check_fight(5, final=True) and not game.settled
    assert not list(attempts)


def test_challenge_frames_do_not_replace_error_or_cross_sessions(tmp_path, monkeypatch):
    from utils import runs
    monkeypatch.setattr(runs, "runs_dir", lambda: str(tmp_path))
    session = runs.RunSession(dict(run_id=runs.new_run_id(), screenshot="error", frames=[]))
    monkeypatch.setattr(runs, "_current_session", session)
    marker = runs.failure_screenshot_marker()

    def action():
        for i in range(15):
            runs.register_failure_screenshot(f"{i}.png", kind="challenge")
        return True

    assert runs.observe_step("apocalyptic", action)()
    assert runs.failure_screenshot_marker() == marker and not session.record["frames"]
    assert len(session.record["challenge_frames"]) == 12
    other = runs.RunSession(dict(run_id=runs.new_run_id()))
    monkeypatch.setattr(runs, "_current_session", other)
    assert not other.record.get("challenge_frames")


@pytest.mark.parametrize("outcome,expected", [(True, True), (None, False), (False, False)])
def test_apocalyptic_back_button_alone_is_not_a_win(world, monkeypatch, outcome, expected):
    from tasks.challenge import apocalyptic, settlement
    from tasks.base import task_steps
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(apocalyptic, "time", SimpleNamespace(sleep=Mock(), monotonic=lambda: 1))
    camera = Mock()
    camera.find_element.side_effect = lambda key, *a, **kw: key.endswith("back.png")
    monkeypatch.setattr(apocalyptic, "auto", camera)
    monkeypatch.setattr(settlement, "capture", lambda *_: (outcome, None))
    assert challenge.start("apocalyptic")
    game = world.games[-1]
    game.return_to_stage_list = Mock()
    assert next(game.attempts(4))
    game.begin_room(2)
    assert game.check_fight(5) is expected
    assert game.settled == (outcome is False)


def test_intel_bonus_is_mode_specific_and_capped():
    from module.team_builder import load_catalog, score_team, RosterEntry, Mode
    from module.team_builder.models import EnemyIntel
    catalog = load_catalog()
    team = [RosterEntry(catalog.resolve(k)) for k in ("Himeko", "Herta", "RuanMei", "Gallagher")]
    for mode, effects in [(Mode.PF, ("追加攻击",)), (Mode.AS, ("破韧易伤",))]:
        plain = score_team(team, EncounterConfig(mode, frozenset(["Fire"])))
        boosted = score_team(team, EncounterConfig(mode, frozenset(["Fire"]), intel=EnemyIntel(effects=effects)))
        assert 100 >= boosted.components["mode"] > plain.components["mode"]
        assert any(("群怪" if mode == Mode.PF else "易伤") in reason for reason in boosted.reasons)


def test_apocalyptic_small_icons_in_two_offset_cards():
    from PIL import Image
    from module.team_builder import Mode
    from tasks.challenge.weakness import detect

    image = _panel([])
    for (x, y), names in [((1040, 286), ["fire", "wind"]), ((1420, 614), ["ice", "lightning"]),
                          ((900, 614), ["physical"])]:
        for i, name in enumerate(names):
            with Image.open(f"assets/images/share/character_panel/element_{name}.png") as icon:
                image.paste(icon.convert("RGB").resize((24, 24)), (x + i*26, y))
    assert detect(image, Mode.AS, 2) == ({"Fire", "Wind"}, {"Ice", "Lightning"})


def test_manual_examples_blocked_and_auto_stellar_preserves_third(world):
    world.defaults["forgottenhall_team_source"] = "manual"
    with pytest.raises(RuntimeError, match="示例"):
        challenge.start("memoryofchaos")
    assert not world.games and not world.scans
    world.defaults.update(forgottenhall_team_source="auto", forgottenhall_stellar_enable=True,
                          forgottenhall_team3=[["Firefly", -1]])
    challenge.cfg.forgottenhall_level = [12]
    assert challenge.start("memoryofchaos")
    assert len(world.games[-1].stellar.team3) == 4
    assert world.defaults["forgottenhall_team3"] == [["Firefly", -1]]


def test_weakness_stop_during_wait(monkeypatch):
    from tasks.challenge import weakness
    from utils.pause import pause_ctl, RunStopRequested
    from module.team_builder import Mode
    camera = Mock()
    camera.take_screenshot.return_value = None
    checkpoint = Mock()
    monkeypatch.setattr(pause_ctl, "checkpoint", checkpoint)

    def stop(_):
        checkpoint.side_effect = RunStopRequested

    monkeypatch.setattr(weakness, "time", SimpleNamespace(sleep=stop))
    with pytest.raises(RunStopRequested):
        weakness.read(camera, Mode.MOC, 2)
    camera.take_screenshot.assert_called_once()


@pytest.mark.parametrize("rows,code,outcome", [
    (None, "settlement_no_frame", None),
    (["挑战结束"], "settlement_unconfirmed", None),
    (["挑战结束", "击败2个首领", "积分4000", "节点一2000", "节点二2000"], "settlement_as_cleared", True),
    (["挑战结束", "击败2个首领", "积分4000", "节点一1999", "节点二2001"], "settlement_as_boss_undefeated", False),
    (["挑战胜利"], "settlement_success", True),
    (["挑战胜利", "挑战失败"], "settlement_conflict", None),
    (["积分8400", "节点一5600", "节点二2800", "通关目标", "获得30000分"], "settlement_low_score", False),
])
def test_settlement_evidence(monkeypatch, rows, code, outcome):
    from tasks.challenge import settlement
    from module.ocr import ocr
    camera = Mock()
    camera.take_screenshot.return_value = (_panel([]),) if rows else None
    logger = Mock()
    monkeypatch.setattr(settlement, "log", logger)
    saved = bool(rows) and outcome is not False
    save = Mock(return_value="saved" if saved else None)
    monkeypatch.setattr(settlement.task_steps, "save_error_screenshot", save)
    lines = [([], (t, .88)) for t in rows or []] + [([], ("挑战成功", .879))]
    monkeypatch.setattr(ocr, "recognize_multi_lines", lambda _: lines)
    game = Mock()
    game._room_summary.return_value = "第2间"
    assert settlement.capture(game, camera)[0] is outcome
    message = (logger.info if outcome else logger.warning).call_args_list[0].args[0]
    assert code in message and f"frame_saved={saved}" in message
    assert f"frame_available={bool(rows)}" in message
    assert save.call_count == int(bool(rows))
    if rows:
        assert "ocr_min=0.879" in message and f"accepted={len(rows)}" in message


@pytest.mark.parametrize("floor", [8, 10])
def test_chaos_unconfirmed_never_records_win(world, monkeypatch, floor):
    from tasks.challenge import memoryofchaos, weakness, auto_team
    from tasks.base import task_steps
    from module.ocr import ocr
    camera = Mock()
    camera.find_element.side_effect = lambda key, *a, **kw: key.endswith("back.png")
    camera.take_screenshot.return_value = (_panel([]),)
    monkeypatch.setattr(memoryofchaos, "auto", camera)
    monkeypatch.setattr(memoryofchaos, "time", SimpleNamespace(sleep=Mock(), monotonic=lambda: 1))
    monkeypatch.setattr(weakness, "time", SimpleNamespace(sleep=Mock()))
    monkeypatch.setattr(weakness, "detect", lambda *_: ())
    monkeypatch.setattr(weakness, "inspect_enemies", lambda a, check, rows: rows)
    monkeypatch.setattr(ocr, "recognize_multi_lines", lambda _: [([], ("星数未确认", .99))])
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock(return_value="saved"))
    monkeypatch.setattr(auto_team, "log", Mock())
    assert challenge.start("memoryofchaos")
    game = world.games[-1]
    game.return_to_stage_list = Mock()
    attempts = game.attempts(floor)
    assert next(attempts)
    game.refresh_teams(game, camera, 2)
    assert camera.take_screenshot.call_count == 5
    message = auto_team.log.warning.call_args.args[0]
    assert "weakness_unconfirmed" in message and "frame_saved=True" in message
    game.remember_result = Mock()
    game.begin_room(2)
    assert not game.check_fight(5) and not game.settled and not list(attempts)
    game.remember_result.assert_not_called()


def test_failure_cooldown_stays_one_day(tmp_path, monkeypatch):
    from tasks.challenge import auto_team
    monkeypatch.setattr(auto_team, "time", lambda: 100000)
    path = tmp_path / "feedback.json"
    failed = {str(i): [100000 - age, list("abcd")] for i, age in enumerate((86399, 86400), 1)}
    path.write_text(json.dumps(dict(key="test", failed=failed)), encoding="utf-8")
    assert set(auto_team._recent_failures(path, "test")) == {1}


def test_shared_cache_expires_at_roster_ttl(world):
    assert challenge.start("memoryofchaos")
    store = RosterStore(world.uid, "cn")
    assert ROSTER_CACHE_TTL_SECONDS == 604800
    for seconds, expected in [(ROSTER_CACHE_TTL_SECONDS - 60, 1), (ROSTER_CACHE_TTL_SECONDS + 60, 2)]:
        data = json.loads(store.target.read_bytes())
        data["exported_at"] = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
        store.publish(data, store.revision())
        assert challenge.start("purefiction") and challenge.start("apocalyptic")
        assert world.scans == expected


@pytest.mark.parametrize("mode", ["purefiction", "apocalyptic"])
def test_practice_lower_floor_ignores_stars_and_quick_unlock(world, monkeypatch, mode):
    from tasks.challenge import apocalyptic, purefiction
    from tasks.challenge.basechallenge import BaseChallenge
    store = RosterStore(world.uid, "cn")
    token = scan_token(store, store.revision(), False)
    with pytest.raises(ValueError):
        challenge.practice(5, token, mode)
    world.defaults[mode + "_stellar_enable"] = True
    assert challenge.practice(2, token, mode)
    game = world.games[-1]
    module = apocalyptic if mode == "apocalyptic" else purefiction
    camera = Mock()
    camera.ocr_result = [(None, ("12/12", 1))]
    camera.find_element.side_effect = lambda key, *a, **kw: (
        key != "选择最高解锁关卡" or camera.click_element.call_args.args[0] != "03")
    monkeypatch.setattr(module, "auto", camera)
    monkeypatch.setattr(module, "screen", Mock())
    monkeypatch.setattr(module, "time", Mock())
    game.stellar.ensure_mode = Mock()
    game.find_level = Mock(return_value=(1, 2))
    game.judge_stars = Mock(return_value=3)
    game.collect_rewards = game.save_timestamp_into_config = Mock()
    game.return_to_stage_list = Mock()
    game.start_challenge = Mock(return_value=True)
    assert BaseChallenge.run(game)
    assert game.level_range == (2, 2) and not game.stellar.enabled
    game.start_challenge.assert_called_once_with(2)
    game.collect_rewards.assert_not_called()
    assert len(list(game.attempts(2))) == 1


@pytest.fixture
def apocalyptic_level_bar(monkeypatch):
    from module.automation.automation import Automation
    from tasks.challenge import apocalyptic

    # 只借用坐标换算与新鲜度判断，避免单例遗留的截图时间影响本组模拟帧。
    camera = object.__new__(Automation)
    origin = (60, 40)
    rows = {}

    def capture(crop, *_args):
        x, y, width, height = (round(value * size) for value, size in
                               zip(crop, (1920, 1080, 1920, 1080)))
        camera.screenshot_pos = (origin[0] + x, origin[1] + y, width, height)
        camera.screenshot_scale_factor = 1
        camera.ocr_result = rows.get(crop, [])
        return True

    monkeypatch.setattr(camera, "take_screenshot", Mock(side_effect=capture))
    monkeypatch.setattr(camera, "perform_ocr", Mock())
    monkeypatch.setattr(camera, "click_element_with_pos", Mock(return_value=True))
    monkeypatch.setattr(apocalyptic, "auto", camera)
    monkeypatch.setattr(apocalyptic.Screenshot, "get_window", lambda _: None)
    monkeypatch.setattr(apocalyptic.Screenshot, "get_window_region", lambda _: (*origin, 1920, 1080))
    return apocalyptic.Apocalyptic([], []), camera, rows


def test_apocalyptic_find_level_prefers_bar_and_rejects_score_substrings(apocalyptic_level_bar):
    from tasks.challenge.apocalyptic import _LEVEL_BAR_CROP

    game, camera, rows = apocalyptic_level_bar
    score = [(20, 11), (102, 11), (102, 43), (20, 43)]
    label = [(19, 11), (61, 11), (61, 43), (19, 43)]
    rows[_LEVEL_BAR_CROP] = [(score, ("3010", 1)), (label, ("01", 1))]

    assert game.find_level(1, max_retries=1) == (403, 950)
    assert [invocation.args[0] for invocation in camera.take_screenshot.call_args_list] == [_LEVEL_BAR_CROP]


def test_apocalyptic_level_matching_strips_trailing_ocr_punctuation(apocalyptic_level_bar):
    from tasks.challenge.apocalyptic import _LEVEL_BAR_CROP

    game, _, rows = apocalyptic_level_bar
    box = [(19, 11), (61, 11), (61, 43), (19, 43)]
    rows[_LEVEL_BAR_CROP] = [(box, ("034030.", 1))]

    assert game.find_level(3, max_retries=1)
    rows[_LEVEL_BAR_CROP] = [(box, ("3010.", 1))]
    assert game.find_level(1, max_retries=1) is False


@pytest.mark.parametrize("text", ["3010", "1020", "4030", "20:04"])
def test_apocalyptic_score_or_timestamp_alone_is_not_a_level(apocalyptic_level_bar, text):
    from tasks.challenge.apocalyptic import _LEVEL_BAR_CROP, _LEGACY_LEVEL_CROP

    game, _, rows = apocalyptic_level_bar
    score = [(20, 11), (102, 11), (102, 43), (20, 43)]
    rows[_LEVEL_BAR_CROP] = rows[_LEGACY_LEVEL_CROP] = [(score, (text, 1))]

    assert all(game.find_level(level, max_retries=1) is False for level in range(1, 5))


def test_apocalyptic_find_level_falls_back_when_bar_is_empty(apocalyptic_level_bar):
    from tasks.challenge.apocalyptic import _LEVEL_BAR_CROP, _LEGACY_LEVEL_CROP

    game, camera, rows = apocalyptic_level_bar
    label = [(73, 859), (115, 859), (115, 892), (73, 892)]
    rows[_LEGACY_LEVEL_CROP] = [(label, ("01", 1))]

    assert game.find_level(1, max_retries=1) == (403, 949)
    assert [invocation.args[0] for invocation in camera.take_screenshot.call_args_list] == [
        _LEVEL_BAR_CROP, _LEGACY_LEVEL_CROP,
    ]


@pytest.mark.parametrize("entry", ["regular", "full_stars"])
def test_apocalyptic_clicks_level_number_when_ocr_joins_score(apocalyptic_level_bar, monkeypatch, entry):
    from tasks.challenge import apocalyptic

    game, camera, rows = apocalyptic_level_bar
    score = [(20, 11), (102, 11), (102, 43), (20, 43)]
    label = [(583, 10), (710, 10), (710, 43), (583, 43)]
    rows[apocalyptic._LEVEL_BAR_CROP] = [(score, ("4030", 1)), (label, ("034030", 1))]
    monkeypatch.setattr(apocalyptic, "time", Mock())

    if entry == "regular":
        monkeypatch.setattr(camera, "find_element", Mock(return_value=True))
        assert game._open_regular_teams(3)
    else:
        game.level_range = (3, 3)
        monkeypatch.setattr(game, "judge_stars", Mock(return_value=game.max_star))
        monkeypatch.setattr(game, "start_challenge", Mock(return_value=False))
        assert game.start_challenges()
        game.start_challenge.assert_not_called()

    camera.click_element_with_pos.assert_called_once_with(((1043, 1005), (1043, 1005)))


def test_apocalyptic_skips_click_when_slow_ocr_frame_has_changed(apocalyptic_level_bar, monkeypatch):
    import time
    from tasks.challenge.apocalyptic import _LEVEL_BAR_CROP

    game, camera, rows = apocalyptic_level_bar
    label = [(19, 11), (61, 11), (61, 43), (19, 43)]
    rows[_LEVEL_BAR_CROP] = [(label, ("01", 1))]
    camera._last_screenshot_at = time.monotonic() - 20
    recheck = Mock(return_value=None)
    monkeypatch.setattr(camera, "_recheck_stale_text_click", recheck)

    assert not game._click_level(1, max_retries=1)
    recheck.assert_called_once_with(((463, 990), (505, 1022)), _LEVEL_BAR_CROP, False, None, True)
    camera.click_element_with_pos.assert_not_called()


def test_apocalyptic_rechecks_changed_frame_after_short_pause(apocalyptic_level_bar, monkeypatch):
    import time
    from PIL import Image
    from tasks.challenge import apocalyptic

    game, camera, rows = apocalyptic_level_bar
    crop = apocalyptic._LEVEL_BAR_CROP
    label = [(19, 11), (61, 11), (61, 43), (19, 43)]
    rows[crop] = [(label, ("01", 1))]
    capture = camera.take_screenshot.side_effect
    pause = SimpleNamespace(paused_seconds=0)

    def checkpoint():
        pause.paused_seconds = 0.1

    def capture_frame(region, *_args):
        capture(region)
        color = "white" if pause.paused_seconds else "gray"
        camera.screenshot = Image.new("RGB", camera.screenshot_pos[2:], color)
        camera._last_screenshot_at = time.monotonic()
        return camera.screenshot, camera.screenshot_pos, camera.screenshot_scale_factor

    pause.checkpoint = Mock(side_effect=checkpoint)
    monkeypatch.setattr(apocalyptic, "pause_ctl", pause)
    camera.take_screenshot.side_effect = capture_frame

    assert not game._click_level(1, max_retries=1)
    assert [call.args[0] for call in camera.take_screenshot.call_args_list] == [
        crop, crop, apocalyptic._LEGACY_LEVEL_CROP,
    ]
    camera.click_element_with_pos.assert_not_called()


def test_apocalyptic_star_crop_stays_at_level_when_window_moves_during_ocr(apocalyptic_level_bar, monkeypatch):
    from tasks.challenge import apocalyptic

    game, camera, rows = apocalyptic_level_bar
    label = [(19, 11), (61, 11), (61, 43), (19, 43)]
    rows[apocalyptic._LEVEL_BAR_CROP] = [(label, ("01", 1))]
    region = Mock(return_value=(60, 40, 1920, 1080))
    monkeypatch.setattr(apocalyptic.Screenshot, "get_window_region", region)
    camera.perform_ocr.side_effect = lambda: setattr(region, "return_value", (260, 40, 1920, 1080))
    monkeypatch.setattr(camera, "find_element", Mock(return_value=3))

    assert game.judge_stars(game.find_level(1, max_retries=1)) == 3
    assert camera.find_element.call_args.kwargs["crop"][:2] == (403 / 1920, 950 / 1080)


def test_as_split_scores_and_boss_target():
    from tasks.challenge.settlement import parse
    rows = ["挑战结束", "积分4030", "节点一", "3525", "节点二", "505",
            "对首领造成总伤害量：25%", "505", "通关目标", "击败2个首领", "星级目标", "获得4000分"]
    assert parse(rows) == (False, 4030, (3525, 505), 4000)
    assert parse([*rows, "挑战成功"]) == (True, 4030, (3525, 505), 4000)
    assert parse([*rows, "挑战失败"])[0] is False
    assert parse([*rows, "挑战成功", "挑战失败"])[0] is None
    assert parse([*rows, "节点二510"])[2] is None
    win = ["挑战结束", "积分7121", "节点一3382", "节点二3739", "击败2个首领"]
    assert parse(win + ["获得4000分"])[0] is True
    assert parse(win + ["获得7500分"])[0] is True
    assert parse(win + ["挑战失败"])[0] is False
    rows[5] = "500"
    assert parse(rows)[2] is None


@pytest.mark.parametrize("scores,cleared", [((2800, 2200), True), ((3525, 505), False), ((3382, 3739), True)])
def test_as_boss_clear_independent_of_visible_star_tier(monkeypatch, scores, cleared):
    from tasks.challenge import settlement

    rows = ["挑战结束", f"积分{sum(scores)}", f"节点一{scores[0]}", f"节点二{scores[1]}",
            "通关目标", "击败2个首领", "星级目标", "获得6000分"]
    monkeypatch.setattr(settlement, "_ocr", lambda *args, **kwargs: ("\n".join(rows), ""))
    monkeypatch.setattr(settlement.task_steps, "save_error_screenshot", Mock(return_value=None))
    logger = Mock()
    monkeypatch.setattr(settlement, "log", logger)
    camera = Mock()
    camera.take_screenshot.return_value = (_panel([]),)
    game = Mock()
    game._room_summary.return_value = "末日幻影"
    assert settlement.capture(game, camera) == (cleared, scores)
    assert game.settlement_target == 6000
    code = "settlement_as_cleared" if cleared else "settlement_as_boss_undefeated"
    assert code in (logger.info if cleared else logger.warning).call_args_list[0].args[0]


def test_as_tight_rows_confirm_independently(monkeypatch):
    from PIL import Image
    from tasks.challenge import weakness
    from module.team_builder import Mode
    groups = [("Quantum", "Lightning", "Ice", "Fire"), ("Quantum", "Ice", "Fire", "Physical")]
    frames = []
    for y, group in zip((418, 701), groups):
        frame = _panel([])
        for i, name in enumerate(group):
            with Image.open(f"assets/images/share/character_panel/element_{name.lower()}.png") as icon:
                frame.paste(icon.convert("RGB").resize((16, 16)), (876 + i*20, y-8))
        frames.append((frame,))
    camera = Mock()
    camera.take_screenshot.side_effect = frames[:1]*2 + frames[1:]*2
    monkeypatch.setattr(weakness, "time", Mock())
    assert weakness.read(camera, Mode.AS, 2) == tuple(map(frozenset, groups))


def _roster_frame(color="white"):
    from PIL import Image
    frame = Image.new("RGB", (80, 400), "black")
    for y in range(0, 400, 100):
        frame.paste(color, (10, y + 10, 70, y + 70))
    return (frame,)


def test_engagement_baseline_frame_failure_still_attacks_and_stop_propagates(monkeypatch):
    from unittest.mock import call
    from tasks.challenge import basechallenge
    from utils.pause import RunStopRequested

    camera = Mock()
    recover = Mock()
    monkeypatch.setattr(basechallenge, "auto", camera)
    monkeypatch.setattr(basechallenge, "time", Mock())
    monkeypatch.setattr(basechallenge, "_roster_strip", Mock(side_effect=basechallenge._FrameUnavailable))
    game = basechallenge.BaseChallenge("测试", 12, "e", True)
    monkeypatch.setattr(game, "_recover_attack", recover)

    game.use_technique_and_attack_monster([])

    camera.press_key.assert_has_calls([call("w", 4), call("e")])
    assert camera.press_mouse.call_count == 3
    recover.assert_not_called()

    monkeypatch.setattr(basechallenge, "_roster_strip", Mock(side_effect=RunStopRequested))
    with pytest.raises(RunStopRequested):
        game.use_technique_and_attack_monster([])


@pytest.mark.parametrize("before, after", [
    (_roster_frame(), _roster_frame("red")),
    (None, _roster_frame()),
    (_roster_frame(), None),
    (_roster_frame("black"), _roster_frame("black")),
])
def test_engagement_uncertain_room_skips_recovery(monkeypatch, before, after):
    from tasks.challenge import basechallenge
    camera = Mock()
    camera.take_screenshot.side_effect = [before, after]
    camera.find_element.side_effect = lambda target, *a, **kw: target.endswith("prepare_fight.png")
    monkeypatch.setattr(basechallenge, "auto", camera)
    monkeypatch.setattr(basechallenge, "time", Mock())
    monkeypatch.setattr(basechallenge, "monotonic", Mock(side_effect=range(100)))
    basechallenge.BaseChallenge("测试", 12, "e", True).use_technique_and_attack_monster([])
    assert [c.args for c in camera.press_key.call_args_list] == [("w", 4), ("e",)]
    assert camera.press_mouse.call_count == 3


@pytest.mark.parametrize("kind", ["minimized", "missing", "exit", "stop", "account", "frame", "game_exited"])
def test_engagement_probe_interruption(monkeypatch, kind):
    from module.game.adb_transport import AdbError
    from module.accounts.errors import AccountError
    from module.automation.automation import _screenshot_retry_timeout
    from module.automation.input_base import GameWindowLost, InputInterrupted
    from tasks.challenge import basechallenge
    from utils.pause import RunStopRequested

    error = {
        "frame": AdbError("frame_timeout", "截图超时"),
        "game_exited": AdbError("game_exited", "游戏进程已退出"),
        "minimized": InputInterrupted("游戏窗口已最小化"),
        "missing": GameWindowLost("未找到游戏窗口"),
        "exit": GameWindowLost("游戏进程已退出，游戏窗口已关闭"),
        "stop": RunStopRequested(),
        "account": AccountError("changed", "切换账号"),
    }[kind]
    camera = Mock()
    camera.input_handler.is_background = True
    if kind == "minimized":
        error.frame_only = True
    camera.take_screenshot.return_value = _roster_frame()
    budgets = []

    def interrupt(*args, **kwargs):
        budgets.append(_screenshot_retry_timeout.get())
        raise error

    camera.find_element.side_effect = interrupt
    monkeypatch.setattr(basechallenge, "auto", camera)
    monkeypatch.setattr(basechallenge, "time", Mock())
    game = basechallenge.BaseChallenge("测试", 12, "e", True)
    if kind in ("minimized", "missing", "frame"):
        game.use_technique_and_attack_monster([])
    else:
        with pytest.raises(type(error)):
            game.use_technique_and_attack_monster([])
    assert budgets == [0]
    assert [c.args for c in camera.press_key.call_args_list] == [("w", 4), ("e",)]
    assert camera.press_mouse.call_count == 3


@pytest.mark.parametrize("attempt", [0, 1, 3, None])
def test_engagement_recovery_and_diagnostic(monkeypatch, attempt):
    from tasks.challenge import basechallenge
    from tasks.base import task_steps
    camera = Mock()
    camera.take_screenshot.return_value = _roster_frame()
    monkeypatch.setattr(basechallenge, "auto", camera)
    monkeypatch.setattr(basechallenge, "time", Mock())
    monkeypatch.setattr(basechallenge, "monotonic", Mock(side_effect=range(100)))
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    camera.find_element.side_effect = lambda target, *a, **kw: (
        target.endswith("prepare_fight.png") or
        attempt is not None and camera.press_mouse.call_count == 3 + 2*attempt and target.endswith("battle_speed.png"))
    game = basechallenge.BaseChallenge("测试", 12, "e", True)
    game.use_technique_and_attack_monster([])
    walks = [c.args for c in camera.press_key.call_args_list if c.args[0] == "w"]
    retries = 3 if attempt is None else attempt
    assert walks == [("w", 4)] + [("w", 1.5)] * retries
    assert camera.press_mouse.call_count == 3 + 2*retries
    assert task_steps.save_error_screenshot.call_count == int(attempt is None)


@pytest.mark.parametrize("error", [OSError(), RuntimeError(), None])
def test_engagement_unknown_frame_returns_to_settlement(monkeypatch, error):
    from module.automation.automation import _screenshot_retry_timeout
    from tasks.challenge import basechallenge
    from tasks.base import task_steps

    now = 0
    budgets = []

    def advance(seconds):
        nonlocal now
        now += seconds

    def probe(*args, **kwargs):
        budget = _screenshot_retry_timeout.get()
        budgets.append(budget)
        if error:
            advance(budget)
            raise error
        advance(min(.5, budget))
        return False

    camera = Mock()
    camera.take_screenshot.return_value = _roster_frame()
    camera.find_element.side_effect = probe
    monkeypatch.setattr(basechallenge, "auto", camera)
    monkeypatch.setattr(basechallenge, "time", Mock(sleep=advance))
    monkeypatch.setattr(basechallenge, "monotonic", lambda: now)
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    game = basechallenge.BaseChallenge("测试", 12, "e", True)
    game.use_technique_and_attack_monster([])
    assert budgets[0] == 4
    if not error:
        assert budgets[:3] == [4, 3.5, 3]
    assert now <= 7 + 4  # 初始走近和三次点击后的等待共 7 秒
    assert camera.press_mouse.call_count == 3
    assert [c.args for c in camera.press_key.call_args_list] == [("w", 4), ("e",)]


def test_engagement_account_error_propagates(monkeypatch):
    from module.accounts.errors import AccountError
    from tasks.challenge import basechallenge
    camera = Mock()
    camera.find_element.side_effect = AccountError("changed", "切换账号")
    monkeypatch.setattr(basechallenge, "auto", camera)
    with pytest.raises(AccountError):
        basechallenge.BaseChallenge("测试", 12, "e", True)._wait_for_combat()


@pytest.mark.parametrize("stop", [False, True])
def test_engagement_rechecks_before_click(monkeypatch, stop):
    from tasks.challenge import basechallenge
    from utils.pause import RunStopRequested
    camera = Mock()
    camera.take_screenshot.return_value = _roster_frame()
    monkeypatch.setattr(basechallenge, "auto", camera)
    monkeypatch.setattr(basechallenge, "time", Mock())
    monkeypatch.setattr(basechallenge, "monotonic", Mock(side_effect=range(100)))

    def probe(target, *args, **kwargs):
        if camera.press_key.call_count == 3:
            if stop:
                raise RunStopRequested
            return False
        return target.endswith("prepare_fight.png")

    camera.find_element.side_effect = probe
    game = basechallenge.BaseChallenge("测试", 12, "e", True)
    if stop:
        with pytest.raises(RunStopRequested):
            game.use_technique_and_attack_monster([])
    else:
        game.use_technique_and_attack_monster([])
    camera.press_key.assert_called_with("w", 1.5)
    assert camera.press_mouse.call_count == 3


def test_engagement_stop_propagates(monkeypatch):
    from tasks.challenge import basechallenge
    from utils.pause import RunStopRequested
    camera = Mock()
    monkeypatch.setattr(basechallenge, "auto", camera)
    monkeypatch.setattr(basechallenge, "time", Mock())
    monkeypatch.setattr(basechallenge, "_roster_strip", Mock(return_value=_roster_frame()))
    monkeypatch.setattr(basechallenge.pause_ctl, "checkpoint", Mock(side_effect=RunStopRequested))
    with pytest.raises(RunStopRequested):
        basechallenge.BaseChallenge("测试", 12, "e", True).use_technique_and_attack_monster([])
    assert camera.press_mouse.call_count == 3


@pytest.mark.parametrize("fatal", [False, True])
def test_daily_challenge_chain_recovers_except_account_errors(world, monkeypatch, fatal):
    from tasks.daily import daily
    from tasks.base import task_steps
    from module.accounts.errors import AccountError
    modes = ("forgottenhall", "purefiction", "apocalyptic")
    monkeypatch.setattr(daily, "cfg", challenge.cfg)
    monkeypatch.setattr(daily.plan, "main_order", lambda cfg: modes)
    for prefix in modes:
        setattr(challenge.cfg, prefix + "_enable", True)
        setattr(challenge.cfg, prefix + "_timestamp", 0)
    monkeypatch.setattr(task_steps, "screen", Mock())
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    error = AccountError("account_mismatch", "账号变化") if fatal else RuntimeError("普通失败")
    monkeypatch.setattr(challenge, "start", Mock(side_effect=[error, False, True]))
    if fatal:
        with pytest.raises(AccountError):
            daily.Daily.start()
        assert challenge.start.call_count == 1
    else:
        assert daily.Daily.start() is False
        assert [c.args[0] for c in challenge.start.call_args_list] == ["memoryofchaos", *modes[1:]]
        assert task_steps.screen.change_to.call_count == 2


@pytest.mark.parametrize("extra, expected", [("奇珍琳琅", True), ("当期信息>", True), ("挑战结束", False)])
def test_stage_list_requires_multiple_same_frame_cues(monkeypatch, extra, expected):
    from tasks.challenge import apocalyptic, weakness
    camera = Mock()
    camera.take_screenshot.return_value = (object(),)
    monkeypatch.setattr(apocalyptic, "auto", camera)
    monkeypatch.setattr(apocalyptic, "screen", Mock(check_screen=Mock(return_value=False)))
    monkeypatch.setattr(weakness, "_ocr", Mock(return_value=(f"末日幻影\n更换编队\n{extra}", "")))
    assert apocalyptic.Apocalyptic._on_stage_list() is expected
    camera.click_element.assert_not_called()


@pytest.mark.parametrize("strong", [0, 1])
def test_pf_retry_keeps_strong_side_and_both_settlements(world, monkeypatch, strong):
    from tasks.challenge import weakness
    from tasks.base import task_steps
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(weakness, "read", lambda *_: (frozenset(["Lightning"]), frozenset(["Fire"])))
    assert challenge.start("purefiction")
    game = world.games[-1]
    attempts = game.attempts(4)
    teams = []
    rounds = [(16960, 800), (5600, 2400)]
    if strong:
        rounds = [pair[::-1] for pair in rounds]
    for scores in rounds:
        assert next(attempts)
        game.refresh_teams(game, Mock(), 2)
        teams.append([game.team1, game.team2])
        game.begin_room(2)
        game.joint_retry = scores
        game.battle_failure("积分不足", settled=True)
    assert teams[0][strong] == teams[1][strong]
    assert teams[0][1 - strong] != teams[1][1 - strong]
    path = game.history_target.with_suffix(".PF.4.feedback.json")
    history = json.loads(path.read_text(encoding="utf-8"))["history"]
    assert [h["node_scores"] for h in history] == list(map(list, rounds))
    assert [h["teams"] for h in history] == teams
    assert all(h["reason"] == "积分不足" for h in history)


@pytest.mark.parametrize("reserve", ["Acheron", None])
def test_a09_moc_retry_prefers_new_carry_to_sustain_swap(reserve):
    from module.team_builder import DisjointTeamSolver, RosterEntry, load_catalog
    from tasks.challenge.auto_team import _choose
    catalog = load_catalog()
    first = "Firefly Fugue RuanMei Lingsha".split()
    second = "Jiaoqiu Kafka Sparkle Pearl".split()
    entries = [RosterEntry(catalog.resolve(k)) for k in first + second + ["Aventurine"]]
    if reserve:
        entries.append(RosterEntry(catalog.resolve(reserve), level=60, eidolon=1))
    previous = [frozenset(first), frozenset(second)]
    nodes = [EncounterConfig(weaknesses=frozenset(w)) for w in (["Fire", "Physical"], ["Ice", "Lightning"])]
    result = _choose(entries, nodes, DisjointTeamSolver(), 2, previous, {2: previous[1]})
    assert result.teams[0].groups == previous[0]
    assert result.teams[1].groups != previous[1]
    assert (reserve or "Aventurine") in result.teams[1].groups


def test_feedback_history_cap_and_success(world, monkeypatch):
    from tasks.challenge import auto_team
    from module.team_builder.models import EnemyIntel
    assert challenge.start("memoryofchaos")
    game = world.games[-1]
    nodes = (EncounterConfig(intel=EnemyIntel(waves=((frozenset(["Fire"]),),), effects=("追击",))),) * 2
    monkeypatch.setattr(auto_team.weakness, "inspect_enemies", lambda *_: nodes)
    path = game.history_target.with_suffix(".MOC.12.feedback.json")
    for i in range(11):
        attempts = game.attempts(12)
        assert next(attempts)
        game.floor_encounters = nodes
        game.refresh_teams(game, Mock(), 2)
        game.failure_signal = str(i)
        game.outcome = "confirmed_loss"
        game.remember_result(2, False)
    game.begin_room(1)
    game.room_completed()
    game.begin_room(2)
    game.failure_signal = None
    game.room_completed()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert not data["failed"]
    assert [h["reason"] for h in data["history"]] == [str(i) for i in range(2, 11)] + [None]
    assert data["history"][-1]["success"]
    assert data["history"][-1]["nodes"][0]["waves"] == [[["Fire"]]]
    assert data["history"][-1]["nodes"][0]["effects"] == ["追击"]


def test_legacy_multi_mode_flag_cannot_prove_coverage(world):
    def edit(data):
        data.update(complete=False, walk_complete=True, scan_mode="candidates",
                    candidate_mode="MOC", candidate_nodes=2, multi_mode=True)
    world.edit = edit
    assert challenge.start("memoryofchaos")
    assert challenge.start("purefiction")
    assert world.scans == 2


@pytest.mark.parametrize("verified", [1, 9])
def test_a07_robin_rechecked_traces_reach_roster(tmp_path, verified):
    from tests.test_tasks.test_character_export import SectionReader
    from module.team_builder import load_catalog
    from module.team_builder.adapter import parse_roster

    reader = SectionReader()
    reader.read_cone_presence = Mock(return_value={"equipped": True})
    reader.finish_light_cone = Mock(side_effect=character_export.parser.ParseError("光锥"))

    def skills(n):
        return [{"type": k, "level": n} for k in ("战技", "终结技", "天赋")]

    reader.finish_traces = Mock(side_effect=[(skills(1), []), (skills(verified), [])])
    job = character_export.CharacterExport(reader, partial=str(tmp_path / "partial.json"))
    job.configure_smart()
    job._read_smart(dict(job._current_summary(), name="知更鸟", path="同谐"))
    entry, = parse_roster(dict(schema_version=1, characters=job.characters), load_catalog()).entries
    assert reader.finish_traces.call_count == 2
    assert entry.id == "Robin" and entry.trace_ratio == pytest.approx(verified / 10)


def test_a10_a11_pf_target_and_joint_rebuild():
    from module.team_builder import DisjointTeamSolver, Mode, RosterEntry, load_catalog
    from tasks.challenge.auto_team import _choose, _weak_node
    assert _weak_node((5600, 2400)) is None
    assert _weak_node((16960, 800)) == 1
    assert _weak_node((16960, 800), Mode.PF, 40000) is None
    pool = [RosterEntry(load_catalog().resolve(k)) for k in
            "Firefly Fugue RuanMei Lingsha Acheron Jiaoqiu Pela Gallagher".split()]
    nodes = [EncounterConfig(Mode.PF, {w}) for w in ("Fire", "Lightning")]
    solver = DisjointTeamSolver()
    previous = [t.groups for t in solver.solve_nodes(pool, nodes)[0].teams]
    result = _choose(pool, nodes, solver, (5600, 2400), previous, {})
    assert all(t.groups not in previous for t in result.teams)


@pytest.mark.parametrize("scores", [(3525, 505), (505, 3525), (2800, 2200)])
def test_a12_as_score_retry_after_return(world, monkeypatch, scores):
    from tasks.challenge import apocalyptic, weakness
    from tasks.base import task_steps
    from module.team_builder import Role, load_catalog
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(weakness, "read", lambda *_: (frozenset(["Fire"]), frozenset(["Lightning"])))
    monkeypatch.setattr(apocalyptic, "auto", Mock())
    assert challenge.start("apocalyptic")
    game = world.games[-1]
    game.return_to_stage_list = Mock()
    attempts = game.attempts(3)
    assert next(attempts)
    game.refresh_teams(game, Mock(), 2)
    before = game.last_groups
    game.begin_room(2)
    game.node_scores = scores
    game.settlement_reason = "as_boss_undefeated" if min(scores) < 2000 else "low_score"
    assert not game._failed_node()
    record = json.loads(game.history_target.with_suffix(".AS.3.feedback.json").read_text(encoding="utf-8"))
    assert record["history"][-1]["room"] == scores.index(min(scores)) + 1
    assert next(attempts)
    game.refresh_teams(game, Mock(), 2)
    strong = scores.index(max(scores))
    assert game.last_groups[strong] == before[strong]
    assert any(Role.HYPERCARRY_DPS in load_catalog().resolve(k).roles
               for k in game.last_groups[1-strong] - before[1-strong])


def test_as_early_room_one_failure_retries_team_one(world, monkeypatch):
    from module.team_builder import Role, load_catalog
    from tasks.base import task_steps
    from tasks.challenge import apocalyptic, settlement, weakness

    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(apocalyptic.time, "sleep", lambda _: None)
    monkeypatch.setattr(weakness, "read", lambda *_: (frozenset(["Fire"]), frozenset(["Lightning"])))
    camera = Mock()
    camera.find_element.side_effect = lambda image, *_, **kw: image.endswith("/back.png")
    monkeypatch.setattr(apocalyptic, "auto", camera)

    def capture(game, _camera):
        game.node_scores = (505, 0)
        game.settlement_reason = "as_boss_undefeated"
        return False, game.node_scores

    monkeypatch.setattr(settlement, "capture", capture)
    assert challenge.start("apocalyptic")
    game = world.games[-1]
    game.return_to_stage_list = Mock()
    attempts = game.attempts(3)
    assert next(attempts)
    game.refresh_teams(game, Mock(), 2)
    before = game.last_groups
    game.begin_room(1)

    assert game.check_fight(60) is False
    game.return_to_stage_list.assert_called_once()
    record = json.loads(game.history_target.with_suffix(".AS.3.feedback.json").read_text(encoding="utf-8"))
    assert record["history"][-1]["room"] == 1
    assert game.joint_retry is None
    assert next(attempts)
    assert game.retry_room == 1
    game.refresh_teams(game, Mock(), 2)
    assert game.last_groups[1] == before[1]
    assert any(Role.HYPERCARRY_DPS in load_catalog().resolve(k).roles
               for k in game.last_groups[0] - before[0])


def test_a13_recent_failure_changes_core_when_close():
    from module.team_builder import DisjointTeamSolver, RosterEntry, load_catalog
    from tasks.challenge.auto_team import _choose
    pool = [RosterEntry(load_catalog().resolve(k)) for k in
            "Firefly Fugue RuanMei Lingsha Arlan Saber Asta Hanya Bailu Natasha".split()]
    nodes = [EncounterConfig(locked_ids=frozenset(x.id for x in pool[:4])), EncounterConfig()]
    solver = DisjointTeamSolver()
    previous = solver.solve_nodes(pool, nodes)[0].teams[1].groups
    new = _choose(pool, nodes, solver, None, (), {2: previous}).teams[1].groups
    assert (new - previous) & {"Arlan", "Saber"}


def test_scrolled_as_requires_complete_consistent_detail():
    from tasks.challenge.settlement import parse
    rows = ["挑战结束", "积分7286", "对首领造成总伤害量：100%", "2000", "剩余行动值", "1665", "击败2个首领"]
    assert parse(rows) == (True, 7286, (3621, 3665), None)
    for i, value in enumerate(["", "积分5500", "对首领造成总伤害量：90%", "1800", "", "2100", ""]):
        assert parse(rows[:i] + [value] + rows[i+1:])[0] is None
    assert parse(rows + ["节点一3333"])[0] is None


def test_as_global_environment_applies_to_both_nodes(monkeypatch):
    from tasks.challenge import weakness
    from module.team_builder import Mode
    text = "敌方全体目标受到的普攻伤害提高25%，欢愉伤害提高15%"
    monkeypatch.setattr(weakness, "_text", lambda frame, box: text if box[0] < 100 else "")
    camera = Mock()
    camera.take_screenshot.return_value = (object(),)
    nodes = weakness.inspect_nodes(camera, [EncounterConfig(Mode.AS)] * 2, {})
    assert all(n.intel.basic_boost and n.intel.effects == ("欢愉",) for n in nodes)
    assert not weakness.basic_boost("敌方造成的普攻伤害提高")
    assert not weakness.effects("我方受到的欢愉伤害提高")


def test_unconfirmed_and_execution_errors_never_record_losses(world, monkeypatch):
    from PIL import Image
    from tasks.base import task_steps
    from tasks.challenge import settlement
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    assert challenge.start("apocalyptic")
    game = world.games[-1]
    assert next(game.attempts(2))
    game.begin_room(2)
    game.remember_result = Mock()
    camera = Mock()
    camera.take_screenshot.return_value = (Image.new("RGB", (160, 90)),)
    monkeypatch.setattr(settlement, "_ocr", lambda *args, **kwargs: ("挑战结束", ""))
    assert settlement.capture(game, camera)[0] is None
    assert game.outcome == "settlement_unconfirmed"
    game.battle_failure("等待战斗结算超时", settled=True)
    assert game.outcome == "execution_error"
    game.remember_result.assert_not_called()
    from tasks.challenge.auto_team import _remember
    path = game.history_target.with_suffix(".AS.2.feedback.json")
    for game.outcome in ("execution_error", "settlement_unconfirmed"):
        _remember(game, path, [], 2, False)
        assert not path.exists()


def test_wave3_real_assignment_persists_once_and_calibrates(world, monkeypatch):
    from tasks.challenge import auto_team
    from tasks.base import task_steps
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    assert challenge.start("memoryofchaos")
    game = world.games[-1]
    path = game.history_target.with_suffix(".MOC.battles.json")
    nodes = tuple(EncounterConfig(weaknesses=frozenset([e])) for e in ("Fire", "Lightning"))
    log = Mock()
    monkeypatch.setattr(auto_team, "log", log)
    for status in ("execution_error", "settlement_unconfirmed", "confirmed_win", "confirmed_loss"):
        attempts = game.attempts(12)
        assert next(attempts)
        game.floor_encounters = nodes
        game.refresh_teams(game, Mock(), 2)
        game.begin_room(2)
        if status == "confirmed_win":
            game.stars = 3
            game.room_completed()
        elif status == "confirmed_loss":
            game.downed = True
            game.battle_failure("识别到失败结算", settled=True)
            assert next(attempts) and game.retry_cause == "character_death"
        elif status == "execution_error":
            game.battle_failure("补攻失败")
        else:
            game.outcome = status
            assert not list(attempts)
        game.finish_battle()
        if status in ("execution_error", "settlement_unconfirmed"):
            assert not game.history_target.with_suffix(".MOC.12.feedback.json").exists()
    raw = path.read_text(encoding="utf-8")
    assert str(world.uid) not in raw
    records = json.loads(raw)["records"]
    assert [row["outcome_status"] for row in records] == [
        "execution_error", "settlement_unconfirmed", "confirmed_win", "confirmed_loss"]
    assert [row["failure_reason"] for row in records] == [
        "execution_error", "settlement_unconfirmed", None, "character_death"]
    assert all(row["run_id"] and len(row["chosen_teams"]) == 2 for row in records)
    assert any("本地实战校准 +2.0" in str(call) for call in log.info.call_args_list)


@pytest.mark.parametrize("mode", ["memoryofchaos", "purefiction", "apocalyptic"])
def test_full_stars_skip_before_auto_team(world, monkeypatch, mode):
    from tasks.challenge.basechallenge import BaseChallenge
    from tasks.challenge import auto_team
    manager = challenge.ChallengeManager()
    game = manager.game_modes[mode]
    game.run = BaseChallenge.run.__get__(game)
    game.save_timestamp_into_config = Mock()
    game.check_star_in_ocr_results = Mock(return_value=True)
    for key in ("auto", "screen", "time"):
        monkeypatch.setitem(game.prepare.__globals__, key, Mock())
    monkeypatch.setattr(auto_team, "load_catalog", Mock(side_effect=AssertionError("不应读角色库")))
    assert manager.run(mode) is None
    game.save_timestamp_into_config.assert_called_once()
    assert not world.scans


@pytest.mark.parametrize("stars", [0, 3])
def test_stellar_skip_before_auto_team(world, stars, monkeypatch):
    from tasks.challenge import stellar
    monkeypatch.setattr(stellar, "auto", Mock(click_element=Mock(return_value=False)))
    from tasks.challenge.basechallenge import BaseChallenge
    world.defaults["forgottenhall_stellar_enable"] = True
    manager = challenge.ChallengeManager()
    game = manager.game_modes["memoryofchaos"]
    game.run = BaseChallenge.run.__get__(game)
    game.level_range = (12, 12)
    game.prepare = Mock(return_value=True)
    game.stellar.ensure_mode = Mock()
    game.find_level = Mock(return_value=(10, 20))
    game.judge_stars = Mock(side_effect=[stars, 3])
    game.save_timestamp_into_config = game.collect_rewards = Mock()
    assert manager.run("memoryofchaos") is None
    assert world.scans == int(stars == 0)
    assert game.prepare.call_count == game.find_level.call_count == 1 + world.scans


@pytest.mark.parametrize("cached", [True, False])
def test_regular_auto_team_resumes_only_after_scan(world, cached):
    from tasks.challenge.basechallenge import BaseChallenge
    if cached:
        assert challenge.start("purefiction")
    manager = challenge.ChallengeManager()
    game = manager.game_modes["memoryofchaos"]
    game.run = BaseChallenge.run.__get__(game)
    game.level_range = (1, 3)
    game.prepare = Mock(return_value=True)
    game.stellar.ensure_mode = Mock()
    game.find_level = Mock(return_value=(10, 20))
    game.judge_stars = Mock(side_effect=[3, 0, 0])
    game.start_challenge = Mock(return_value=True)
    game.collect_rewards = Mock()
    assert manager.run("memoryofchaos")
    assert world.scans == 1
    assert game.prepare.call_count == game.stellar.ensure_mode.call_count == (1 if cached else 2)
    assert [c.args[0] for c in game.find_level.call_args_list] == ([1, 2, 3] if cached else [1, 2, 2, 3])
    assert [c.args[0] for c in game.start_challenge.call_args_list] == [2, 3]


def test_full_run_missing_timestamps_skips_all_modes(world, monkeypatch):
    from tasks.challenge.basechallenge import BaseChallenge
    from tasks.daily import daily
    from tasks.base import task_steps
    modes = ("forgottenhall", "purefiction", "apocalyptic")
    monkeypatch.setattr(daily, "cfg", challenge.cfg)
    monkeypatch.setattr(daily.plan, "main_order", lambda cfg: modes)
    monkeypatch.setattr(task_steps, "screen", Mock())
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    for prefix in modes:
        setattr(challenge.cfg, prefix + "_enable", True)
        setattr(challenge.cfg, prefix + "_timestamp", 0)
    challenge.cfg.save_timestamp = Mock()
    for cls in (challenge.MemoryOfChaos, challenge.PureFiction, challenge.Apocalyptic):
        monkeypatch.setattr(cls, "run", BaseChallenge.run)
        monkeypatch.setattr(cls, "check_star_in_ocr_results", Mock(return_value=True))
        for key in ("auto", "screen", "time"):
            monkeypatch.setitem(cls.prepare.__globals__, key, Mock())
        monkeypatch.setitem(cls.prepare.__globals__, "cfg", challenge.cfg)
    assert daily.Daily.start()
    assert [c.args[0] for c in challenge.cfg.save_timestamp.call_args_list] == [p + "_timestamp" for p in modes]
    assert world.scans == 0

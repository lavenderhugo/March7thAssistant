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
        data = dict(schema_version=1, complete=True, characters=[
            dict(name=n, level=80) for n in 'Asta JingYuan Tingyun Huohuo FuXuan Bronya Pela Qingque Himeko Herta Gallagher Firefly RuanMei Robin Kafka Bailu'.split()
        ], exported_at=datetime.now(timezone.utc).isoformat(), failed=[],
            account_claim=make_shared_state_claim(env.uid, 'cn'))
        env.edit(data)
        Path(export.output).write_text(json.dumps(data), encoding='utf-8')
        return True

    env.edit = lambda data: None
    monkeypatch.setattr(character_export.CharacterExport, 'run', scan)
    monkeypatch.setattr(character_export, 'CharacterReader', Mock())
    def play(game):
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
    cache = tmp_path / 'characters.auto.json'
    data = json.loads(cache.read_text(encoding='utf-8'))
    if reason in ('expired', 'future'):
        days = -2 if reason == 'expired' else 1
        data['exported_at'] = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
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
    assert not (tmp_path / 'characters.auto.json').exists()


def test_failed_scan_never_uses_old_or_manual_file(world, tmp_path, monkeypatch):
    assert challenge.start('memoryofchaos')
    manual = Path(paths.characters_path())
    (tmp_path / 'characters.auto.json').rename(manual)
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
    with pytest.raises(RuntimeError, match='第三队'):
        challenge.start('memoryofchaos')
    assert not world.games and not world.scans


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
        export.characters = [dict(name=n, level=80, warnings=[]) for n in
                             'Asta Himeko Herta Gallagher Firefly RuanMei Robin Kafka Bailu'.split()]
        export._save(export.partial, False)
        return True

    monkeypatch.setattr(character_export.CharacterExport, '_walk_with_restarts', walk)
    assert challenge.start('purefiction')
    assert challenge.start('memoryofchaos')
    assert world.scans == 1
    assert [p.name for p in tmp_path.iterdir()] == ['characters.auto.json']
    for game in world.games:
        assert all(key not in ('FuXuan', 'JingYuan') for key, _ in game.team1 + game.team2)

"""主任务入口按挑战配置选择常规或星启模式。"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

import pytest


@pytest.mark.parametrize('configured,expected', [(None, False), (False, False), (True, True)])
def test_adapted_stellar_modes_follow_config(configured, expected):
    package = '_challenge_manager_stellar_test'
    constructors = {}
    stubs = {}
    for name, class_name in {
        'memoryofchaos': 'MemoryOfChaos', 'memoryone': 'MemoryOne',
        'purefiction': 'PureFiction', 'apocalyptic': 'Apocalyptic',
    }.items():
        stub = ModuleType(f'{package}.{name}')
        constructor = Mock()
        setattr(stub, class_name, constructor)
        constructors[name] = constructor
        stubs[stub.__name__] = stub
    config_module = ModuleType('module.config')
    config = Mock()
    config.get_value.side_effect = lambda key, default=None: (
        configured if configured is not None else default
    ) if key in ('purefiction_stellar_enable', 'forgottenhall_stellar_enable',
                 'apocalyptic_stellar_enable') else []
    config_module.cfg = config
    stubs['module.config'] = config_module
    path = Path(__file__).parents[2] / 'tasks/challenge/__init__.py'
    spec = importlib.util.spec_from_file_location(package, path, submodule_search_locations=[str(path.parent)])
    module = importlib.util.module_from_spec(spec)
    stubs[package] = module
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
        module.ChallengeManager()
    for name in ('purefiction', 'memoryofchaos', 'apocalyptic'):
        assert constructors[name].call_args.kwargs == {
            'team3': [['DanHeng', -1]], 'stellar_enable': expected,
        }


@pytest.mark.parametrize('mode,prefix', [
    ('memoryofchaos', 'forgottenhall'), ('purefiction', 'purefiction'), ('apocalyptic', 'apocalyptic'),
])
def test_smart_team_auto_by_default_for_saved_pairs(monkeypatch, mode, prefix):
    from ruamel.yaml import YAML
    from tasks import challenge

    defaults = YAML(typ='safe').load(Path('assets/config/config.example.yaml'))
    manager = challenge.ChallengeManager()
    monkeypatch.setattr(challenge, 'ChallengeManager', lambda: manager)
    game = manager.game_modes[mode]
    game.team1 = defaults[prefix + '_team1']
    game.team2 = defaults[prefix + '_team2']
    game.run = Mock(return_value=True)
    monkeypatch.setattr(challenge.edition, 'SMART_TEAM', False)
    assert challenge.start(mode)
    monkeypatch.setattr(challenge.edition, 'SMART_TEAM', True)
    with patch('tasks.challenge.auto_team.prepare') as prepare:
        assert challenge.start(mode)
        prepare.assert_called_once_with(game, mode, challenge.cfg)
        game.team1 = [['Firefly', -1], ['Fugue', 1], ['RuanMei', 1], ['Lingsha', 1]]
        assert challenge.start(mode)
        assert prepare.call_count == 2


@pytest.mark.parametrize('ready', [False, None])
def test_prepare_failure_distinct_from_full_stars(ready):
    from tasks import challenge

    game = challenge.ChallengeManager().game_modes['memoryofchaos']
    game.stellar = Mock()
    game.prepare = Mock(return_value=ready)
    assert game.run() is ready
    game.stellar.run_selected_levels.assert_not_called()


@pytest.mark.parametrize('mode', ['memoryofchaos', 'purefiction', 'apocalyptic'])
@pytest.mark.parametrize('stellar', [False, True])
@pytest.mark.parametrize('outcome', [False, True, None])
def test_challenge_result_reaches_task_entry(monkeypatch, mode, stellar, outcome):
    from tasks import challenge

    manager = challenge.ChallengeManager()
    game = manager.game_modes[mode]
    monkeypatch.setattr(challenge, 'ChallengeManager', lambda: manager)
    monkeypatch.setattr(game, 'prepare', Mock(return_value=True))
    monkeypatch.setattr(game, 'stellar', Mock(enabled=stellar))
    game.stellar.run_selected_levels.return_value = outcome
    monkeypatch.setattr(game, 'start_challenges', Mock(return_value=outcome))
    monkeypatch.setattr(game, 'collect_rewards', Mock())
    assert (challenge.start(mode) is False) == (outcome is False)
    if stellar:
        game.stellar.run_selected_levels.assert_called_once()
        game.start_challenges.assert_not_called()
    else:
        game.start_challenges.assert_called_once()

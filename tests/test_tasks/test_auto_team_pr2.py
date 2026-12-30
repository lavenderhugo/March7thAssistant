"""Regular two-node challenge integration, without a running game."""
import ast
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

from module.accounts.layers import make_shared_state_claim
from module.team_builder import Mode, TeamBuilderService
from utils import paths

MODES = {"memoryofchaos": "forgottenhall", "purefiction": "purefiction", "apocalyptic": "apocalyptic"}


def test_manual_isolated():
    script = """
import sys
from unittest.mock import Mock, call
class Block:
    def find_spec(self, fullname, *args):
        if fullname.startswith('module.team_builder'):
            raise AssertionError(fullname)
sys.meta_path.insert(0, Block())
import tasks.challenge as challenge
for source in (None, 'manual', 'invalid'):
    config = Mock()
    config.get_value.side_effect = lambda key, default=None: (
        source if key.endswith('_team_source') and source else default)
    challenge.cfg = config
    manager = challenge.ChallengeManager()
    for name in ('memoryofchaos', 'purefiction', 'apocalyptic'):
        game = manager.game_modes[name]
        game.prepare = lambda: True
        game.stellar.ensure_mode = Mock()
        sys.modules[type(game).__module__].auto = Mock()
        game._open_regular_teams = Mock(return_value=True)
        game.start_challenges = lambda: game.start_challenge(3)
        game.prepare_level = Mock(return_value=True)
        game.start_level = Mock(return_value=True)
        game.start_battle = Mock(side_effect=[False, True])
        game.collect_rewards = Mock()
        assert manager.run(name) is True
        assert game.start_battle.call_args_list == [call(True), call(False)]
        assert game.prepare_level.call_args_list == [call(True), call(False)]
        assert game.auto_team is None
"""
    subprocess.run([sys.executable, "-c", script], text=True, encoding="utf-8", check=True, timeout=45)


def test_export_independent():
    for path in Path("tasks/character_export").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                assert "team_builder" not in ast.unparse(node)


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    from module.team_builder import snapshots

    provider = TeamBuilderService()
    keys = "Blade Asta Pela Gallagher Himeko Herta Tingyun Bailu Firefly Fugue RuanMei Lingsha".split()
    path = tmp_path / "characters.json"
    monkeypatch.setattr(snapshots, "paths", Mock(characters_path=Mock(return_value=path)))
    monkeypatch.setattr(snapshots, "current_owner", lambda: ("123", "cn"))
    data = dict(schema_version=1, complete=True, owner=make_shared_state_claim("123", "cn"),
                exported_at=datetime.now(timezone.utc).isoformat(),
                characters=[dict(name=provider.catalog.characters[k].name, level=80) for k in keys])
    path.write_text(json.dumps(data), encoding="utf-8")
    return path, data, provider


@pytest.mark.parametrize("case", ["missing", "corrupt", "account", "server", "legacy", "expired", "partial", "failed"])
def test_snapshot_rejection(snapshot, case):
    from module.team_builder.snapshots import load_snapshot

    path, data, provider = snapshot
    if case == "missing":
        path.unlink()
    elif case == "corrupt":
        path.write_text("{", encoding="utf-8")
    else:
        data.update({
            "account": dict(owner=make_shared_state_claim("456", "cn")),
            "server": dict(owner=make_shared_state_claim("123", "global")),
            "legacy": dict(owner=None), "partial": dict(complete=False), "failed": dict(failed=[{}]),
            "expired": dict(exported_at=(datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()),
        }[case])
        path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        load_snapshot(provider.catalog)


@pytest.mark.parametrize("lines,expected", [
    (["挑战成功", "挑战失败"], "settlement_unconfirmed"),
    (["挑战成功", "通关目标", "获得30000分", "积分26360", "节点一10000", "节点二16360"], "settlement_unconfirmed"),
    (["挑战成功"], "confirmed_win"), (["挑战失败"], "confirmed_loss"),
    (["返回虚构叙事"], "settlement_unconfirmed"), (None, "execution_error"),
])
def test_pf_settlement(lines, expected):
    from tasks.challenge.settlement import parse
    assert parse(lines, mode=Mode.PF).state == expected


@pytest.mark.parametrize("complete", [False, True])
@pytest.mark.parametrize("result,total", [
    ("挑战成功", 26360),
    ("挑战失败", 30000),
    ("挑战失败", 34000),
])
def test_pf_score_conflict(result, total, complete):
    from tasks.challenge.settlement import Settlement, parse

    lines = [result, "通关目标", "获得30000分", f"积分{total}", "节点一10000"]
    if complete:
        lines.append(f"节点二{total - 10000}")
    assert parse(lines, mode=Mode.PF) == Settlement("settlement_unconfirmed")


@pytest.mark.parametrize("lines,node,failed_node", [
    (["挑战失败"], 2, None),
    (["挑战失败", "积分26360", "节点一10000"], 2, None),
    (["挑战失败", "积分26360", "节点一10000", "节点二16360"], 2, 1),
    (["战斗失败"], 1, 1),
])
def test_pf_defeat_node_attribution(lines, node, failed_node):
    from tasks.challenge.settlement import Settlement, parse

    assert parse(lines, mode=Mode.PF, node=node) == Settlement("confirmed_loss", failed_node)


def test_pf_retry_without_confirmed_failed_node(snapshot, monkeypatch):
    from module.team_builder import Element
    from tasks.challenge import settlement, weakness
    from tasks.challenge.auto_team import AutoTeam

    state = AutoTeam.create("purefiction")
    camera = Mock(take_screenshot=Mock(return_value=(object(),)))
    monkeypatch.setattr(weakness, "detect", lambda *_: (frozenset({Element.Fire}), frozenset({Element.Ice})))
    monkeypatch.setattr(settlement, "capture", lambda _, mode, node, failed: settlement.parse(
        ["挑战失败"], mode=mode, node=node, failed=failed))
    first = state.prepare(camera, first=True)
    assert first is not None
    state.node = 2
    assert not state.settle(camera)
    plan = Mock(wraps=state.provider.plan)
    monkeypatch.setattr(state.provider, "plan", plan)

    retry = state.prepare(camera, first=False)

    assert retry is not None
    assert tuple({member[0] for member in team} for team in retry) != tuple(
        {member[0] for member in team} for team in first)
    assert len({member[0] for team in retry for member in team}) == 8
    assert plan.called
    assert all(not encounter.locked_ids for call in plan.call_args_list for encounter in call.args[0].encounters)


@pytest.fixture
def regular(monkeypatch, request):
    import tasks.challenge as challenge
    from tasks.challenge import basechallenge

    mode = request.param
    prefix = MODES[mode]
    config = Mock()
    config.get_value.side_effect = {f"{prefix}_team_source": "auto"}.get
    config.notify_template = {"LevelClearedWithIssue": "issue {name} {level}"}
    monkeypatch.setattr(challenge, "cfg", config)
    manager = challenge.ChallengeManager()
    game = manager.game_modes[mode]
    module = sys.modules[type(game).__module__]
    camera = Mock()
    camera.take_screenshot.return_value = (object(),)
    monkeypatch.setattr(module, "auto", camera)
    monkeypatch.setattr(basechallenge, "auto", camera)
    monkeypatch.setattr(module, "time", Mock())
    monkeypatch.setattr(module, "cfg", config)
    monkeypatch.setattr(module, "screen", Mock())
    game.prepare = Mock(return_value=True)
    game.stellar.ensure_mode = Mock()
    game._open_regular_teams = Mock(return_value=True)
    game.select_characters = Mock(return_value=True)
    game.select_buff = Mock(return_value=True)
    game.start_level = Mock(return_value=True)
    game.return_to_stage_list = Mock()
    game.save_timestamp_into_config = Mock()
    game.use_technique_and_attack_monster = Mock()
    game.click_message_box = Mock()
    return mode, manager, game, camera


@pytest.mark.parametrize("regular", MODES, indirect=True)
@pytest.mark.parametrize("state,count", [
    ("confirmed_loss", 2), ("settlement_unconfirmed", 1), ("execution_error", 1), ("confirmed_win", 1),
])
def test_attempt_budget(regular, snapshot, monkeypatch, state, count):
    from module.team_builder import Element
    from tasks.challenge import settlement, weakness

    mode, manager, game, camera = regular
    weaknesses = (frozenset([Element.Fire]), frozenset([Element.Ice]))
    monkeypatch.setattr(weakness, "detect", lambda frame, mode: weaknesses)
    monkeypatch.setattr(settlement, "capture", lambda *args: settlement.Settlement(
        state, 1 if state == "confirmed_loss" else None))
    attempts = []
    requests = []
    manual = game.team1, game.team2

    def fight(*args, **kwargs):
        if game.auto_team.node == 1:
            attempts.append((game.team1, game.team2))
            requests.append(game.auto_team.request)
            return True
        return game.auto_team.settle(camera)

    game.check_fight = fight
    game.start_challenges = lambda: game.start_challenge(3)
    game.collect_rewards = Mock()
    assert manager.run(mode) is (state == "confirmed_win")
    assert len(attempts) == game.start_level.call_count == count
    assert game.select_characters.call_count == count * 2
    assert tuple(c.weaknesses for c in requests[0].encounters) == weaknesses
    assert game.auto_team is None and (game.team1, game.team2) == manual
    assert game.max_level == (3 if state == "confirmed_win" else 0)
    if count == 2:
        assert attempts[0][1] == attempts[1][1]
        assert {m[0] for m in attempts[0][0]} != {m[0] for m in attempts[1][0]}
        assert len({m[0] for team in attempts[1] for m in team}) == 8


@pytest.mark.parametrize("regular", MODES, indirect=True)
def test_no_manual_fallback(regular, snapshot):
    mode, manager, game, camera = regular
    path, _, _ = snapshot
    path.unlink()
    game.start_challenges = lambda: game.start_challenge(2)
    assert manager.run(mode) is False
    game.select_characters.assert_not_called()
    game.start_level.assert_not_called()


@pytest.mark.parametrize("regular", MODES, indirect=True)
def test_manual_reward_issue(regular, monkeypatch):
    mode, manager, game, camera = regular
    module = sys.modules[type(game).__module__]
    notify = Mock()
    monkeypatch.setattr(module.Base, "send_notification_with_screenshot", notify)
    camera.click_element.return_value = False
    game.max_level = 3
    game.collect_rewards()
    notify.assert_called_once_with(f"issue {game.name} 3", module.NotificationLevel.ERROR)


def test_export_roundtrip(snapshot, monkeypatch):
    from module.accounts import layers
    from module.team_builder.snapshots import load_snapshot
    from tasks import character_export

    path, data, provider = snapshot
    monkeypatch.setattr(layers, "current_owner", lambda: ("123", "cn"))
    monkeypatch.setattr(character_export, "screen", Mock())
    job = character_export.CharacterExport(reader=Mock(), output=path, partial=path.with_suffix(".partial"))
    job.characters = [dict(row, warnings=[]) for row in data["characters"]]
    job._walk_with_restarts = Mock(return_value=True)
    assert job.run()
    assert len(load_snapshot(provider.catalog)[1]) == len(job.characters)
    monkeypatch.setattr(layers, "current_owner", Mock(side_effect=[("123", "cn"), ("456", "cn")]))
    assert job.run()
    with pytest.raises(ValueError):
        load_snapshot(provider.catalog)


@pytest.mark.parametrize("mode", list(Mode))
def test_element_rows(mode):
    from PIL import Image
    from tasks.challenge.weakness import detect
    from module.team_builder import Element

    frame = Image.new("RGB", (1920, 1080))
    assert not any(detect(frame, mode))
    rows = [(Element.Fire, Element.Ice), (Element.Wind, Element.Lightning)]
    size, spacing, left, tops = (16, 20, 870, (410, 693)) if mode == Mode.AS else (32, 38, 950, (600, 820))
    for top, row in zip(tops, rows):
        for i, element in enumerate(row):
            path = paths.resource_dir() / f"assets/images/share/character_panel/element_{element.lower()}.png"
            with Image.open(path) as icon:
                frame.paste(icon.convert("RGB").resize((size, size)), (left + spacing * i, top))
    assert detect(frame, mode) == tuple(map(frozenset, rows))


@pytest.mark.parametrize("regular", ["purefiction"], indirect=True)
def test_pf_conflict_despite_failure_template(regular, snapshot, monkeypatch):
    from itertools import count
    from PIL import Image
    from module.ocr import ocr
    from module.team_builder import Element
    from tasks.challenge import weakness

    mode, manager, game, camera = regular
    module = sys.modules[type(game).__module__]
    module.time.monotonic.side_effect = count()
    frame = Image.new("RGB", (1920, 1080))
    camera.take_screenshot.return_value = (frame,)
    game.is_battle_active = Mock(return_value=False)
    monkeypatch.setattr(weakness, "detect", lambda *_: (frozenset({Element.Fire}), frozenset({Element.Ice})))
    lines = ["挑战成功", "挑战失败", "总积分34,000", "节点一12000", "节点二22000", "获得30000分"]
    monkeypatch.setattr(ocr, "recognize_multi_lines", Mock(return_value=[(None, (line, .99)) for line in lines]))
    outcomes = []

    def challenge():
        result = game.start_challenge(3)
        outcomes.append(game.auto_team.outcome.state)
        return result

    game.start_challenges = challenge
    assert manager.run(mode) is False
    assert outcomes == ["settlement_unconfirmed"]
    game.start_level.assert_called_once()
    game.return_to_stage_list.assert_called_once()


def test_shorter_freshness_window(snapshot):
    from module.team_builder.snapshots import load_snapshot

    path, data, provider = snapshot
    data["exported_at"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_snapshot(provider.catalog)[1]
    with pytest.raises(ValueError):
        load_snapshot(provider.catalog, max_age=timedelta(hours=1))


@pytest.mark.parametrize("regular", ["memoryofchaos"], indirect=True)
def test_owner_changes_during_selection(regular, snapshot, monkeypatch):
    from module.team_builder import snapshots, Element
    from tasks.challenge import weakness

    mode, manager, game, camera = regular
    monkeypatch.setattr(weakness, "detect", lambda *_: (frozenset({Element.Fire}), frozenset({Element.Ice})))
    game.start_challenges = lambda: game.start_challenge(3)

    def switch(*args):
        monkeypatch.setattr(snapshots, "current_owner", lambda: ("456", "cn"))
        return True

    game.select_characters.side_effect = switch
    assert manager.run(mode) is False
    game.start_level.assert_not_called()

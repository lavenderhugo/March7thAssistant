from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tasks.challenge import basechallenge, memoryofchaos, settlement, stellar
from tasks.base import task_steps


@pytest.mark.parametrize("engages", [True, False])
@pytest.mark.parametrize("hud", ["prepare_fight.png", "查看详情"])
def test_moc12_second_room_false_controls(monkeypatch, engages, hud):
    camera = Mock()
    game = memoryofchaos.MemoryOfChaos([], [["BlackSwan", 0], ["Kafka", -1], ["Sparkle", 0], ["Pearl", 0]])
    game.refresh_teams = game.check_team_owner = Mock()
    game.floor, game.attempt = 12, 2
    game.return_to_stage_list = Mock()
    game.begin_room(2)

    def find(target, *args, **kwargs):
        if engages and camera.press_mouse.called:
            return target.endswith("back.png")
        return target.endswith((hud, "battle_pause.png", "battle_speed.png", "s2_auto_button.png"))

    camera.find_element.side_effect = find
    monkeypatch.setattr(memoryofchaos, "auto", camera)
    monkeypatch.setattr(basechallenge, "time", Mock())
    monkeypatch.setattr(memoryofchaos, "time", SimpleNamespace(sleep=Mock(), monotonic=Mock(side_effect=range(60))))
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(settlement, "capture", lambda *_: (True, None))
    assert game.check_fight(30) is engages
    assert camera.press_mouse.call_count == (1 if engages else 2)
    assert all(call.args[0] == "w" for call in camera.press_key.call_args_list)
    assert camera.press_key.call_count == camera.press_mouse.call_count
    assert not game.ever_lit and not game.auto_clear
    if not engages:
        assert game.outcome == "execution_error" and not game.settled
        assert "补攻" in game.failure_signal


@pytest.mark.parametrize("mode,lines,scores,expected", [
    ("MOC", ["没有角色无法战斗"], None, "unknown"),
    ("MOC", ["阵亡角色数：1", "轮次耗尽"], None, "character_death"),
    ("MOC", ["剩余轮：0"], None, "cycle_timeout"),
    ("PF", [], (16960, 800), "pf_wave1_stall"),
    ("AS", [], (3525, 505), "as_boss_unbroken"),
    ("AS", ["行动值耗尽"], (2200, 2100), "cycle_timeout"),
])
def test_attribution(mode, lines, scores, expected):
    game = SimpleNamespace(mode=mode, node_scores=scores, outcome="confirmed_loss")
    settlement.diagnostics(game, lines + ["已用轮次：12", "获得星数：2"])
    assert settlement.classify(game) == expected
    assert (game.cycles, game.stars) == (12, 2)
    for game.outcome in ("execution_error", "settlement_unconfirmed"):
        assert settlement.classify(game) == game.outcome


@pytest.mark.parametrize("node,confirmed_signal,expected_outcome,expected_signal", [
    (1, None, "confirmed_loss", "星启节点失败"),
    (2, None, "confirmed_loss", "星启节点失败"),
    (3, "识别到失败结算", "confirmed_loss", "识别到失败结算"),
    (3, None, "execution_error", "星启最终结算未成功"),
])
def test_stellar_preserves_confirmed_node_failure(monkeypatch, node, confirmed_signal,
                                                 expected_outcome, expected_signal):
    game = memoryofchaos.MemoryOfChaos([], [])
    game.refresh_teams = game.check_team_owner = Mock()
    game.reset_battle()
    game.floor, game.attempt = 12, 1
    game.begin_room(node)
    game.return_to_stage_list = Mock()
    camera = Mock()
    camera.find_element.side_effect = lambda target, *a, **kw: target == "失败"
    monkeypatch.setattr(stellar, "auto", camera)
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())

    def check_fight(timeout, *, final):
        if confirmed_signal:
            game.battle_failure(confirmed_signal, settled=True)
        return False

    game.check_fight = check_fight
    assert game.stellar._wait_node_end(node) is False
    game.return_to_stage_list.assert_called_once()
    assert game.outcome == expected_outcome
    assert game.failure_signal == expected_signal
    assert game.settled is bool(confirmed_signal)


def test_changed_room_is_never_attacked(monkeypatch):
    game = memoryofchaos.MemoryOfChaos([], [])
    game.refresh_teams = game.check_team_owner = Mock()
    game.begin_room(1)
    game.attack_roster = [object()]
    game._same_roster = Mock(return_value=False)
    camera = Mock()
    camera.find_element.side_effect = lambda target, *a, **kw: target.endswith("prepare_fight.png")
    monkeypatch.setattr(memoryofchaos, "auto", camera)
    monkeypatch.setattr(memoryofchaos, "time", Mock(monotonic=Mock(side_effect=range(10))))
    assert game.check_fight(5, first_room=True)
    camera.press_mouse.assert_not_called()
    camera.press_key.assert_not_called()


def test_false_entry_before_polling_shares_budget(monkeypatch):
    game = memoryofchaos.MemoryOfChaos([], [])
    game.refresh_teams = game.check_team_owner = Mock()
    game.floor, game.attempt = 12, 2
    game.begin_room(2)
    camera = Mock()
    camera.find_element.side_effect = lambda key, *a, **kw: key.endswith(("prepare_fight.png", "battle_speed.png"))
    monkeypatch.setattr(basechallenge, "auto", camera)
    monkeypatch.setattr(memoryofchaos, "auto", camera)
    monkeypatch.setattr(basechallenge, "time", Mock())
    monkeypatch.setattr(basechallenge, "monotonic", Mock(side_effect=range(100)))
    monkeypatch.setattr(memoryofchaos, "time", Mock(monotonic=Mock(side_effect=range(30))))
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(game, "_ready_to_attack", lambda _: True)
    game._recover_attack([object()])
    assert game.reengagements == 2
    assert not game.check_fight(20)
    assert game.outcome == "execution_error"
    assert camera.press_key.call_count == 2

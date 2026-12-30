from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tasks.challenge import apocalyptic, basechallenge, memoryofchaos, settlement, stellar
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


@pytest.fixture
def entry(monkeypatch):
    camera = Mock()
    camera.screenshot_age = None
    clock = SimpleNamespace(now=0.0, paused=0.0)

    def sleep(seconds):
        clock.now += seconds
        assert clock.now - clock.paused <= 40.01

    for module in (basechallenge, apocalyptic):
        monkeypatch.setattr(module, "auto", camera)
        monkeypatch.setattr(module, "time", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(basechallenge, "monotonic", lambda: clock.now)
    monkeypatch.setattr(basechallenge, "pause_ctl", Mock())
    yield camera, clock
    camera.press_key.assert_not_called()
    assert all(c.kwargs.get("max_retries") == 1 for c in camera.find_element.call_args_list)


@pytest.mark.parametrize("mode,prompt", [
    (memoryofchaos.MemoryOfChaos, "空白"),
    (apocalyptic.Apocalyptic, "处关闭"),
    (apocalyptic.Apocalyptic, "空白"),
])
def test_entry_closes_prompt_and_rechecks(entry, mode, prompt):
    camera, clock = entry
    pos = ((890, 790), (970, 820))
    checks = []

    def find(target, *args, **kwargs):
        if target == prompt:
            checks.append(clock.now)
            if not camera.click_element_with_pos.called:
                return pos

    camera.find_element.side_effect = find
    mode([], []).click_message_box()
    camera.click_element_with_pos.assert_called_once_with(pos)
    assert len(checks) == 2 and .8 <= checks[1] <= 1
    assert clock.now < 2


@pytest.mark.parametrize("hud", ["prepare_fight.png", "查看详情"])
def test_entry_requires_two_consecutive_world_frames(entry, hud):
    camera, clock = entry
    game = memoryofchaos.MemoryOfChaos([], [])
    game.attack_roster = object()
    game._same_roster = Mock(side_effect=AssertionError("不能使用上一关头像"))
    frames = Mock(side_effect=[True, False, True, True])
    camera.find_element.side_effect = lambda target, *a, **kw: target.endswith(hud) and frames()
    game.click_message_box()
    assert frames.call_count == 4 and clock.now < 3
    assert basechallenge.pause_ctl.checkpoint.call_count >= 4
    camera.click_element_with_pos.assert_not_called()


def test_entry_cancels_exit_and_waits_for_world(entry):
    camera, clock = entry
    cancel = ((680, 640), (780, 690))

    def find(target, *args, **kwargs):
        assert target != "确认"
        if camera.click_element_with_pos.called:
            return target == "查看详情"
        if target == "是否终止挑战":
            assert kwargs["crop"] == (.25, .3, .5, .4)
            return True
        if target == "取消":
            return cancel

    camera.find_element.side_effect = find
    memoryofchaos.MemoryOfChaos([], []).click_message_box()
    camera.click_element_with_pos.assert_called_once_with(cancel)
    camera.click_element.assert_not_called()
    assert sum(c.args[0] == "查看详情" for c in camera.find_element.call_args_list) == 2
    assert clock.now < 3


@pytest.mark.parametrize("stuck", [False, True])
def test_entry_bounded_wait_and_clicks(entry, stuck):
    camera, clock = entry
    camera.find_element.side_effect = lambda target, *a, **kw: stuck and target == "空白" and ((1, 2), (3, 4))
    memoryofchaos.MemoryOfChaos([], []).click_message_box()
    assert 35 <= clock.now <= 40.01
    assert camera.click_element_with_pos.call_count == (3 if stuck else 0)


def test_entry_retries_missing_frame_but_propagates_interruption(entry):
    camera, _ = entry
    missing = basechallenge.InputInterrupted("窗口暂不可见")
    missing.frame_only = True
    camera.find_element.side_effect = [OSError(), missing, basechallenge.InputInterrupted("停止")]
    with pytest.raises(basechallenge.InputInterrupted, match="停止"):
        memoryofchaos.MemoryOfChaos([], []).click_message_box()


def test_entry_propagates_stop_before_next_probe(entry):
    from utils.pause import RunStopRequested

    camera, _ = entry
    basechallenge.pause_ctl.checkpoint.side_effect = RunStopRequested
    with pytest.raises(RunStopRequested):
        memoryofchaos.MemoryOfChaos([], []).click_message_box()
    camera.find_element.assert_not_called()


def test_entry_resumes_after_long_pause(entry):
    camera, clock = entry
    pos = ((890, 790), (970, 820))

    def checkpoint():
        if not clock.paused:
            clock.paused = 45
            clock.now += clock.paused

    basechallenge.pause_ctl.checkpoint.side_effect = checkpoint
    camera.find_element.side_effect = lambda target, *a, **kw: (
        target == "空白" and not camera.click_element_with_pos.called and pos
    )
    memoryofchaos.MemoryOfChaos([], []).click_message_box()
    camera.click_element_with_pos.assert_called_once_with(pos)
    assert 45.8 <= clock.now < 47


@pytest.mark.parametrize("prompt,crop", [
    ("空白", (12/1920, 731/1080, 1904/1920, 280/1080)),
    ("处关闭", (855/1920, 784/1080, 211/1920, 41/1080)),
    ("取消", (.25, .3, .5, .4)),
])
@pytest.mark.parametrize("changed", [True, False])
def test_entry_rechecks_frame_after_slow_ocr(entry, prompt, crop, changed):
    from PIL import Image
    from module.automation.automation import Automation

    camera, clock = entry
    camera.screenshot = Image.new("RGB", (100, 40), "white")
    camera.screenshot_pos = (0, 0, 100, 40)
    camera.screenshot_scale_factor = 1
    camera._recheck_stale_text_click = Automation._recheck_stale_text_click.__get__(camera)

    def find(target, *args, **kwargs):
        if clock.now >= 16:
            return target == "查看详情"
        if target == prompt:
            clock.now += 16
            camera.screenshot_age = 16
            return ((10, 10), (50, 30))
        return prompt == "取消" and target == "是否终止挑战"

    def fresh_frame(*args):
        camera.screenshot_age = 0
        return Image.new("RGB", (100, 40), "gray" if changed else "white"), camera.screenshot_pos, 1

    camera.find_element.side_effect = find
    camera.take_screenshot.side_effect = fresh_frame
    apocalyptic.Apocalyptic([], []).click_message_box()
    if changed:
        camera.click_element_with_pos.assert_not_called()
    else:
        camera.click_element_with_pos.assert_called_once_with(((10, 10), (50, 30)))
    camera.take_screenshot.assert_called_once_with(crop, None, True)
    assert 16 < clock.now < 18

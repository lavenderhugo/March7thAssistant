from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tasks.challenge import apocalyptic, basechallenge, memoryofchaos, memoryone, purefiction, settlement, stellar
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
    (3, None, "confirmed_loss", "星启节点失败"),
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
    monkeypatch.setattr(basechallenge, "pause_ctl", Mock(paused_seconds=0.))
    yield camera, clock
    camera.press_key.assert_not_called()
    assert all(c.kwargs.get("max_retries") == 1 for c in camera.find_element.call_args_list
               if not c.args[0].endswith("warning.png"))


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
        return target == "查看详情" and clock.now >= 2

    camera.find_element.side_effect = find
    assert mode([], []).click_message_box() is True
    camera.click_element_with_pos.assert_called_once_with(pos)
    assert len(checks) >= 3 and .8 <= checks[1] <= 1
    assert 2.3 <= clock.now < 3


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


@pytest.mark.parametrize("prompt", ["空白", "取消"])
def test_entry_stale_rechecks_preserve_click_budget(entry, prompt):
    camera, _ = entry
    pos = ((680, 640), (780, 690))
    camera.screenshot_age = 60
    camera._recheck_stale_text_click.side_effect = [None, None, None, pos]

    def find(target, *args, **kwargs):
        if camera.click_element_with_pos.called:
            return target == "查看详情"
        if target == prompt:
            return pos
        return prompt == "取消" and target == "是否终止挑战"

    camera.find_element.side_effect = find
    assert memoryofchaos.MemoryOfChaos([], []).click_message_box()
    assert camera._recheck_stale_text_click.call_count == 4
    camera.click_element_with_pos.assert_called_once_with(pos)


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
    assert clock.now == pytest.approx(2.7 if stuck else 40)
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
            clock.paused = basechallenge.pause_ctl.paused_seconds = 45
            clock.now += clock.paused

    basechallenge.pause_ctl.checkpoint.side_effect = checkpoint
    camera.find_element.side_effect = lambda target, *a, **kw: (
        (target == "空白" and not camera.click_element_with_pos.called and pos) or target == "查看详情"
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


@pytest.mark.parametrize("mode", [memoryofchaos.MemoryOfChaos, purefiction.PureFiction,
                                  apocalyptic.Apocalyptic, memoryone.MemoryOne])
def test_no_attack_after_unconfirmed_entry(entry, mode, monkeypatch):
    camera, _ = entry
    camera.find_element.side_effect = lambda target, *a, **kw: target == "空白" and not camera.click_element_with_pos.called
    camera.click_element.side_effect = lambda target, *a, **kw: target != "确认"
    monkeypatch.setitem(mode.start_level.__globals__, "auto", camera)
    game = mode([]) if mode is memoryone.MemoryOne else mode([], [])
    assert game.start_level() is False
    camera.press_mouse.assert_not_called()


@pytest.mark.parametrize("text,full", [("2026/12/31", False), ("12/120", False),
                                       ("13/12", False), ("*12/12", True)])
def test_star_fraction(text, full):
    assert purefiction.PureFiction([], []).check_star_in_ocr_results([(None, (text, 1))]) is full


def test_diagnostic_frame_interruption():
    camera = Mock()
    game = memoryofchaos.MemoryOfChaos([], [])
    game.refresh_teams = game.check_team_owner = Mock()
    game.begin_room(1)
    previous = game.before_failure = object()
    missing = basechallenge.InputInterrupted()
    missing.frame_only = True
    camera.take_screenshot.side_effect = [missing, basechallenge.InputInterrupted(), basechallenge.GameWindowLost()]
    game._remember_battle(camera)
    assert game.before_failure is previous
    for error in (basechallenge.InputInterrupted, basechallenge.GameWindowLost):
        with pytest.raises(error):
            game._remember_battle(camera)


def test_confirmed_final_survives_navigation_failure():
    game = purefiction.PureFiction([], [])
    game.reset_battle()
    game.room, game.last_groups = 2, [(), ()]
    game.outcome = "confirmed_win"
    saved = game.save_battle = Mock()
    game.finish_battle()
    assert game.outcome == "confirmed_win"
    saved.assert_called_once()


def test_entry_input_deadline_and_fresh_retry(entry):
    from module.automation.input_base import _input_wait_limit, input_deadline
    camera, clock = entry
    points = [((1, 2), (3, 4)), ((4, 5), (6, 7))]

    def find(target, *args, **kw):
        if camera.click_element_with_pos.call_count == 2:
            return target.endswith("battle_pause.png")
        if target == "空白":
            if not clock.paused:
                clock.paused = basechallenge.pause_ctl.paused_seconds = 61
                clock.now = 99
            return points[camera.click_element_with_pos.call_count]

    def click(pos):
        assert 0 < _input_wait_limit.get() <= 1
        assert clock.now < input_deadline.get() <= 101
        clock.now += .3
        return pos == points[1]

    camera.find_element.side_effect = find
    camera.click_element_with_pos.side_effect = click
    assert memoryofchaos.MemoryOfChaos([], []).click_message_box() is True
    assert [c.args[0] for c in camera.click_element_with_pos.call_args_list] == points


def test_as_transition_failure_stops_second_team(monkeypatch):
    game = apocalyptic.Apocalyptic([], [])
    game.use_technique_and_attack_monster = Mock()
    game.click_message_box = Mock(return_value=False)
    game.check_fight = Mock(return_value=True)
    monkeypatch.setattr(apocalyptic, "time", Mock())
    assert not game.start_battle()
    game.use_technique_and_attack_monster.assert_called_once()


@pytest.mark.parametrize("module,mode,flags", [
    (memoryofchaos, memoryofchaos.MemoryOfChaos, {"first_room": True}),
    (purefiction, purefiction.PureFiction, {}),
    (memoryone, memoryone.MemoryOne, {}),
])
@pytest.mark.parametrize("engaged", [False, True])
def test_preparation_requires_combat_without_baseline(monkeypatch, module, mode, flags, engaged):
    game = mode([]) if mode is memoryone.MemoryOne else mode([], [])
    game.begin_room(1)
    camera = Mock()
    clock = SimpleNamespace(now=0, sleep=Mock())
    clock.monotonic = lambda: clock.now
    pause = Mock(paused_seconds=7)
    monkeypatch.setattr(basechallenge, "pause_ctl", pause)

    def find(target, *a, **kw):
        if target.endswith("battle_pause.png"):
            clock.now += 1
            if clock.now == 1:
                pause.paused_seconds += 300
                clock.now += 300
                return engaged
        return target.endswith("prepare_fight.png")

    camera.find_element.side_effect = find
    monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(module, "auto", camera)
    assert game.check_fight(6, **flags) is engaged
    game.begin_room(2)
    assert not game.combat_seen


def smart_game(mode, room):
    game = mode([], [])
    game.refresh_teams = game.check_team_owner = Mock()
    game.reset_battle()
    game.attempt, game.floor = 1, 4
    game.remember_result = Mock()
    game.return_to_stage_list = Mock()
    game.begin_room(room)
    return game


def test_missing_frames_return_to_normal_window_wait(monkeypatch):
    from module.automation.automation import _screenshot_retry_timeout
    game = smart_game(memoryofchaos.MemoryOfChaos, 1)
    camera = Mock()
    missing = basechallenge.InputInterrupted("最小化")
    missing.frame_only = True
    camera.find_element.side_effect = missing
    monkeypatch.setattr(basechallenge, "time", Mock())

    def recover():
        assert _screenshot_retry_timeout.get() != 0
        raise basechallenge.InputInterrupted("窗口恢复超时")

    camera.take_screenshot.side_effect = recover
    assert game.guard_engagement(camera) and game.guard_engagement(camera)
    with pytest.raises(basechallenge.InputInterrupted, match="窗口恢复超时"):
        game.guard_engagement(camera)


def test_auto_delivery_and_bounded_recovery(monkeypatch):
    game = smart_game(memoryofchaos.MemoryOfChaos, 1)
    camera = Mock()
    camera.find_element.side_effect = lambda key, *a, **kw: key.endswith("battle_pause.png")
    camera.press_key.side_effect = [False, False, True, True, True]
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    with pytest.raises(RuntimeError, match="自动战斗"):
        for _ in range(12):
            game.observe_auto(camera, Mock(), True)
    assert game.auto_attempts == camera.press_key.call_count == 5
    assert game.auto_presses == 3 and game.outcome == "execution_error"


@pytest.mark.parametrize("node", [1, 2, 3])
def test_stellar_guard_limits_attacks(monkeypatch, node):
    game = apocalyptic.Apocalyptic([], [])
    game.begin_room(node)
    camera = Mock()
    camera.find_element.side_effect = lambda key, *a, **kw: str(key).endswith("prepare_fight.png")
    for module in (stellar, apocalyptic, basechallenge):
        monkeypatch.setattr(module, "auto", camera)
        monkeypatch.setattr(module, "time", Mock(monotonic=Mock(side_effect=range(30))))
    with pytest.raises(RuntimeError, match="未能接敌"):
        game.stellar._wait_node_end(node)
    assert camera.press_mouse.call_count == 2


@pytest.mark.parametrize("mode,module", [(apocalyptic.Apocalyptic, apocalyptic), (purefiction.PureFiction, purefiction)])
def test_conflicting_failure_template_never_penalizes_team(monkeypatch, mode, module):
    from PIL import Image
    game = smart_game(mode, 2)
    camera = Mock()
    camera.take_screenshot.return_value = (Image.new("RGB", (16, 9)),)
    camera.find_element.side_effect = lambda key, *a, **kw: key.endswith(("back.png", "fail.png"))
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(settlement, "_ocr", lambda *a, **kw: ("挑战成功\n挑战失败", ""))
    monkeypatch.setattr(settlement, "time", Mock())
    monkeypatch.setattr(module, "time", Mock(monotonic=Mock(side_effect=range(10))))
    monkeypatch.setattr(module, "auto", camera)
    assert not game.check_fight(5, final=module is purefiction)
    assert game.outcome == "settlement_unconfirmed" and game.joint_retry is None
    game.remember_result.assert_not_called()
    assert camera.take_screenshot.call_count == 3
    if module is apocalyptic:
        back, = [c for c in camera.find_element.call_args_list if c.args[0].endswith("back.png")]
        assert back.kwargs["max_retries"] == 1


def test_as_missing_node_scores_retry_jointly(monkeypatch):
    game = smart_game(apocalyptic.Apocalyptic, 2)
    monkeypatch.setattr(apocalyptic, "auto", Mock())
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    assert not game._failed_node()
    assert game.joint_retry == (None, None)
    game.remember_result.assert_called_once_with(0, False)


@pytest.mark.parametrize("module,mode", [(memoryofchaos, memoryofchaos.MemoryOfChaos),
                                         (purefiction, purefiction.PureFiction),
                                         (apocalyptic, apocalyptic.Apocalyptic)])
@pytest.mark.parametrize("reset", [False, True])
def test_rejected_reset_or_swap_stops_setup(monkeypatch, module, mode, reset):
    game = mode([], [])
    camera = Mock()
    camera.click_element.return_value = False
    monkeypatch.setattr(module, "auto", camera)
    game.select_characters = Mock()
    assert not game.prepare_level(reset)
    game.select_characters.assert_not_called()


def test_template_cache_and_filtered_score_gap(monkeypatch):
    from PIL import Image
    from module.ocr import ocr
    from tasks.challenge import weakness
    frame = Image.new("RGB", (160, 90))
    icons = weakness.templates()
    assert isinstance(icons, tuple)
    size = len(icons)
    weakness.detect(frame, weakness.Mode.AS, 3)
    assert len(weakness.templates()) == size
    lines = ["节点一", "低置信", "3500", "节点二3500", "挑战结束", "击败2个首领", "总积分7000"]
    monkeypatch.setattr(ocr, "recognize_multi_lines", lambda _: [
        (None, (line, .5 if i == 1 else .95)) for i, line in enumerate(lines)])
    text, _ = weakness._ocr(frame, (0, 0, 100, 100), separator="\n")
    assert settlement.parse(text.splitlines())[:3] == (None, 7000, None)


@pytest.mark.parametrize("module,mode", [(memoryofchaos, memoryofchaos.MemoryOfChaos),
                                         (apocalyptic, apocalyptic.Apocalyptic)])
@pytest.mark.parametrize("title,expected", [("", "settlement_unconfirmed"), ("挑战失败", "confirmed_loss"),
                                             ("挑战成功", "confirmed_win")])
def test_stellar_final_requires_explicit_title(monkeypatch, module, mode, title, expected):
    game = smart_game(mode, 3)
    camera = Mock()
    camera.matched_text = title

    def find(key, *args, **kwargs):
        if isinstance(key, list):
            return title in key
        return key in ("返回", "返回忘却之庭", title) or key == "失败" and title == "挑战失败"

    camera.find_element.side_effect = find
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(module, "auto", camera)
    monkeypatch.setattr(module, "time", Mock(monotonic=Mock(side_effect=range(10))))
    assert game.stellar._wait_node_end(3) is (expected == "confirmed_win")
    assert game.outcome == expected
    assert game.max_level == (game.stellar.highest_level if expected == "confirmed_win" else 0)


@pytest.mark.parametrize("width,height", [(1920, 1080), (2560, 1440), (3840, 2160)])
def test_as_node_position_scales(monkeypatch, width, height):
    camera = Mock()
    camera.find_element.return_value = ((325 * width / 1920, 97 * height / 1080), (0, 0))
    monkeypatch.setattr(apocalyptic, "auto", camera)
    monkeypatch.setattr(apocalyptic, "Screenshot", Mock(get_window_region=Mock(return_value=(20, 30, width, height))))
    assert apocalyptic.Apocalyptic([], []).find_node("节点一") == pytest.approx((1080/1920, 300/1080))


@pytest.mark.parametrize("mode", [purefiction.PureFiction, apocalyptic.Apocalyptic])
def test_missing_quick_unlock_stops_without_cached_teleport(monkeypatch, mode):
    camera = Mock(ocr_result=[])
    camera.click_element.side_effect = lambda key, *args, **kw: key != "03"
    for name, obj in (("auto", camera), ("screen", Mock()), ("time", Mock())):
        monkeypatch.setitem(mode.prepare.__globals__, name, obj)
    game = mode([], [], (1, 2))
    assert game.prepare() is False and game.level_range == (1, 2)
    camera.click_element.assert_any_call("传送", "text", max_retries=10)
    camera.click_element_with_pos.assert_not_called()


def test_stale_stellar_node_never_clicked(monkeypatch):
    camera = Mock(screenshot_age=80)
    camera.find_element.return_value = ((800, 350), (880, 390))
    camera._recheck_stale_text_click.return_value = None
    monkeypatch.setattr(stellar, "auto", camera)
    with pytest.raises(RuntimeError, match="位置已变化"):
        purefiction.PureFiction([], []).stellar._click_node_control(1)
    camera.click_element_with_pos.assert_not_called()


def test_smart_win_saved_once_when_return_raises(monkeypatch):
    from PIL import Image
    game = smart_game(purefiction.PureFiction, 2)
    game.last_groups = [(), ()]
    results = []
    game.save_battle = lambda: results.append(game.outcome)
    game.return_to_stage_list.side_effect = RuntimeError("未能返回列表")
    camera = Mock()
    camera.find_element.side_effect = lambda key, *a, **kw: key == "返回虚构叙事"
    camera.take_screenshot.return_value = (Image.new("RGB", (16, 9)),)
    monkeypatch.setattr(purefiction, "auto", camera)
    monkeypatch.setattr(purefiction, "time", Mock(monotonic=Mock(side_effect=range(10))))
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(settlement, "_ocr", lambda *a, **kw: ("挑战成功", ""))
    game._run_challenge = lambda: game.check_fight(5, final=True)
    with pytest.raises(RuntimeError, match="未能返回列表"):
        game.run()
    game.finish_battle()
    assert results == ["confirmed_win"]


def test_stellar_pause_inside_probe_preserves_node_budget(monkeypatch):
    game = purefiction.PureFiction([], [])
    game.stellar._wait_ready = Mock()
    camera, clock = Mock(), Mock()
    pause = Mock(paused_seconds=12)
    clock.monotonic.side_effect = [0, 1, 2002]
    monkeypatch.setattr(basechallenge, "pause_ctl", pause)
    monkeypatch.setattr(basechallenge, "time", Mock())
    monkeypatch.setattr(stellar, "time", clock)
    monkeypatch.setattr(stellar, "auto", camera)

    def find(target, *a, **kw):
        if target == "前往节点二":
            if pause.paused_seconds == 12:
                pause.paused_seconds += 2000
            else:
                return True
        return False

    camera.find_element.side_effect = find
    game.stellar._wait_node_end(1)
    game.stellar._wait_ready.assert_called_once_with(2, "前往节点二")


@pytest.mark.parametrize("mode,module", [(apocalyptic.Apocalyptic, apocalyptic), (purefiction.PureFiction, purefiction)])
def test_gate_transient_failure(monkeypatch, mode, module):
    from PIL import Image
    game = smart_game(mode, 2)
    camera = Mock()
    camera.take_screenshot.return_value = (Image.new("RGB", (16, 9)),)

    def find(key, *args, **kwargs):
        if key.endswith("fail.png"):
            return camera.take_screenshot.call_count < 2
        return key.endswith("back.png")

    camera.find_element.side_effect = find
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    monkeypatch.setattr(settlement, "_ocr", lambda *a, **kw: ("挑战成功", ""))
    monkeypatch.setattr(settlement, "time", Mock())
    monkeypatch.setattr(module, "time", Mock(monotonic=Mock(side_effect=range(10))))
    monkeypatch.setattr(module, "auto", camera)
    assert game.check_fight(5, final=module is purefiction)
    assert game.outcome == "confirmed_win" and camera.take_screenshot.call_count == 2
    assert any(c.args[0].endswith("fail.png") and c.kwargs.get("take_screenshot") is False
               for c in camera.find_element.call_args_list)


@pytest.mark.parametrize("marker", [None, "again.png", "fail.png", "失败"])
def test_gate_memoryone_fast_win(monkeypatch, marker):
    game = memoryone.MemoryOne([])
    game.begin_room(1)
    camera = Mock()
    camera.find_element.side_effect = lambda key, *a, **kw: key.endswith("back.png") or (marker and key.endswith(marker))
    monkeypatch.setattr(memoryone, "auto", camera)
    monkeypatch.setattr(memoryone, "time", Mock(monotonic=Mock(side_effect=range(10))))
    assert game.check_fight(5) is (marker is None)
    assert not game.combat_seen


@pytest.mark.parametrize("updated", [False, True])
def test_as_entry_single_frame(monkeypatch, updated):
    from tasks.challenge import weakness
    camera = Mock(ocr_result=[])
    camera.take_screenshot.return_value = (object(),)
    camera.find_element.side_effect = lambda key, *a, **kw: key == "日幻影"
    monkeypatch.setattr(apocalyptic, "auto", camera)
    monkeypatch.setattr(apocalyptic, "screen", Mock())
    monkeypatch.setattr(apocalyptic, "time", Mock())
    frames = [("末日幻影\n03\n奇珍琳琅", "")]
    if updated:
        frames.insert(0, ("已更新\n前往挑战\n末日幻影\n03", ""))
    monkeypatch.setattr(weakness, "_ocr", Mock(side_effect=frames))
    assert apocalyptic.Apocalyptic([], []).prepare()
    assert camera.take_screenshot.call_count == len(frames)
    assert [c.args[0] for c in camera.click_element.call_args_list].count("前往挑战") == int(updated)
    assert all(c.args[0] != "已更新" for c in camera.find_element.call_args_list)


@pytest.mark.parametrize("image_found", [True, False])
def test_as_loss_returns_before_second_attempt(monkeypatch, image_found):
    from tasks.challenge import weakness
    game = smart_game(apocalyptic.Apocalyptic, 2)
    del game.return_to_stage_list
    camera = Mock()
    camera.click_element.side_effect = lambda key, *a, **kw: image_found or key == "返回末日幻影"
    camera.take_screenshot.return_value = (object(),)
    monkeypatch.setattr(apocalyptic, "auto", camera)
    template = Mock(check_screen=Mock(return_value=False))
    monkeypatch.setattr(apocalyptic, "screen", template)
    monkeypatch.setattr(apocalyptic, "time", Mock())
    monkeypatch.setattr(task_steps, "save_error_screenshot", Mock())
    result = "挑战结束\n积分3987\n节点一\n节点二\n重新挑战\n返回末日幻影"
    frames = [(result, ""), (result, ""), ("末日幻影\n03\n奇珍琳琅", "")]
    monkeypatch.setattr(weakness, "_ocr", Mock(side_effect=frames))
    game._open_regular_teams = game.prepare_level = game.start_level = Mock(return_value=True)

    def fight(status):
        if game.attempt == 2:
            return True
        game.begin_room(2)
        game.node_scores, game.settlement_reason = (482, 3505), "as_boss_undefeated"
        return game._failed_node()

    game.start_battle = fight
    assert game.start_challenge(3) and game.attempt == 2
    template.check_screen.assert_not_called()
    assert [c.args[0] for c in camera.click_element.call_args_list].count("返回末日幻影") == 2
    camera.press_key.assert_not_called()


@pytest.mark.parametrize("mode", [apocalyptic.Apocalyptic, memoryofchaos.MemoryOfChaos, purefiction.PureFiction])
def test_speed_requires_consecutive_hud_and_limits_clicks(mode):
    from PIL import Image
    from tasks.power.battle import SPEED_TEMPLATE
    game = mode([], [])
    game.begin_room(1)
    camera = Mock(screenshot_age=0)
    arrows = Image.open(SPEED_TEMPLATE).convert("RGB")
    pause = Image.open("assets/images/purefiction/battle_pause.png").convert("RGB")

    def poll(speed, hud=True):
        frame = Image.new("RGB", (1920, 1080))
        if hud:
            frame.paste(pause, (1850, 35))
        if speed:
            frame.paste(arrows if speed == 2 else arrows.crop((19, 0, 38, 25)), (1630, 35))
        camera.take_screenshot.return_value = (frame,)
        game.guard_engagement(camera)

    poll(1)
    poll(None)
    poll(1)
    poll(1, False)
    poll(1)
    camera.click_element.assert_not_called()
    poll(1)
    assert camera.click_element.call_count == 1
    for _ in range(6):
        poll(1)
    assert camera.click_element.call_count == 2
    game.begin_room(2)
    poll(1)
    poll(2)
    poll(1)
    assert camera.click_element.call_count == 2


@pytest.mark.parametrize("enabled", [True, False])
def test_smart_speed_resets_on_missing_hud_and_stale_frame(enabled):
    game = smart_game(apocalyptic.Apocalyptic, 1)
    game.auto_battle_detect_enable = enabled
    game._overworld = Mock(return_value=False)
    game._battle_controls = Mock(return_value=True)
    game._speed_state = Mock(return_value=(.85, .05, 0, 0))
    camera = Mock(screenshot_age=0)

    def poll():
        game.guard_engagement(camera)
        if enabled:
            game.observe_auto(camera, Mock(), False, hud_checked=True)

    poll()
    camera.screenshot_age = 60
    poll()
    camera.screenshot_age = 0
    poll()
    if enabled:
        game._battle_controls.return_value = False
        poll()
        game._battle_controls.return_value = True
        poll()
    camera.click_element.assert_not_called()
    poll()
    camera.click_element.assert_called_once()


def test_p3_duration_spans_rooms_and_resets(monkeypatch):
    monkeypatch.setattr(basechallenge, "monotonic", Mock(side_effect=[10., 25., 42.5]))
    pause = Mock(paused_seconds=1.)
    monkeypatch.setattr(basechallenge, "pause_ctl", pause)
    game = smart_game(memoryofchaos.MemoryOfChaos, 1)
    game.last_groups = [(), ()]
    durations = []
    game.save_battle = lambda: durations.append(game.duration_s)
    game.begin_room(2)
    pause.paused_seconds = 4.
    game.outcome = "confirmed_win"
    game.finish_battle()
    assert durations == [29.5]
    game.reset_battle()
    assert game.duration_s is None and game.battle_started is None

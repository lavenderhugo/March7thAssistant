"""用仓库中的头像模拟四列角色列表、惯性偏移和选中遮罩。"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
from PIL import Image

import pytest

from tasks.base import list_drag
from tasks.challenge import character_list


class Roster:
    def __init__(self):
        self.offset = 76
        self.row = {'DanHeng': 0, 'March7th': 4, 'CastoriceGossamerFlutter': 8, 'Himeko': 12}
        self.selected = []
        self.attempts = []
        self.drags = []
        self.interrupt = 0
        self.ignore = 0
        self.thumb = True
        self.origin = 12
        self.captured = 0
        self.templates = {name: np.array(Image.open(f'assets/images/share/character/{name}.png').convert('RGB'))
                          for name in self.row}

    def take_screenshot(self, crop):
        assert crop == character_list.LIST_CROP
        self.captured += 1
        pixels = np.full((766, 560, 3), 35, np.uint8)
        for name, row in self.row.items():
            y = self.origin + row * 158 - self.offset
            avatar = self.templates[name].copy()
            h, w = avatar.shape[:2]
            if name in self.selected:
                avatar[:] = avatar * .68
                avatar[73:101] = 220
            if -h < y < 766:
                pixels[max(y, 0):y+h, 18:18+w] = avatar[max(0, -y):766-y]
        if self.thumb:
            top = self.origin + round(self.offset * 214 / 766)
            pixels[self.origin:765, 545:549] = 58
            pixels[top:top+214, 545:549] = 200
        self.screenshot = Image.fromarray(pixels)
        return self.screenshot, (30, 166, 560, 766), 1

    def find_element(self, path, kind, threshold, *, relative, take_screenshot):
        assert kind == 'image' and relative and not take_screenshot
        avatar = self.templates[Path(path).stem]
        h, w = avatar.shape[:2]
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(
            np.asarray(self.screenshot), avatar, cv2.TM_CCOEFF_NORMED))
        if score >= threshold:
            return (x, y), (x+w, y+h)

    def drag_mouse(self, start, end, duration, end_pause):
        assert start[0] == end[0] == 430 / 1920
        assert all(166 < point[1] * 1080 < 932 for point in (start, end))
        assert end_pause > 0
        distance = round((start[1] - end[1]) * 1080)
        self.drags.append(distance)
        # 模拟真实手势会将当前截图替换为全屏，拖动后必须重新捕获列表。
        self.screenshot = Image.new('RGB', (1920, 1080))
        # 往回拖和正向拖的实际距离不同。
        self.offset = min(1930, max(0, self.offset + distance + 23))
        return len(self.drags) != self.interrupt

    def click_element(self, path, kind, threshold, crop):
        self.take_screenshot(crop)
        assert self.find_element(path, kind, threshold, relative=True, take_screenshot=False)
        name = Path(path).stem
        self.attempts.append(name)
        if self.ignore:
            self.ignore -= 1
        else:
            self.selected.append(name)
        return True


@pytest.fixture
def roster(monkeypatch):
    clock = SimpleNamespace(sleep=Mock())
    monkeypatch.setattr(character_list, 'time', clock)
    monkeypatch.setattr(list_drag, 'time', clock)
    return Roster()


@pytest.mark.parametrize('origin', [12, 24])
def test_index_teams_once_and_scroll_back_to_clipped_first_row(roster, origin):
    roster.origin = origin
    picker = character_list.CharacterList(roster)
    first = [['CastoriceGossamerFlutter', 1], ['DanHeng', -1]]
    second = [['Himeko', 1], ['March7th', -1]]
    picker.begin(first, second)
    picker._scan = Mock(wraps=picker._scan)
    assert picker.select(first)
    assert roster.drags[0] < 0 and set(picker.positions) == set(roster.row)
    assert picker.select(second)
    assert roster.selected == [c for c, _ in first + second]
    assert picker._scan.call_count == 1
    assert roster.offset > 0  # 不强制回顶
    roster.selected.clear()
    picker.begin(first, second)
    assert picker.select(first)
    assert picker._scan.call_count == 1


def test_keep_slot_order_and_share_scroll_landing(roster, monkeypatch):
    roster.offset = 0
    roster.row.update(March7th=3, CastoriceGossamerFlutter=6, Himeko=9)
    team = [["March7th", 1], ["CastoriceGossamerFlutter", 2], ["Himeko", 0], ["DanHeng", -1]]
    joined = Mock(wraps=character_list._joined)
    monkeypatch.setattr(character_list, "_joined", joined)
    picker = character_list.CharacterList(roster)
    assert picker.select(team)
    assert roster.selected == [name for name, _ in team]
    assert joined.call_count == 4 and all(c.args[0] is not c.args[1] for c in joined.call_args_list)
    # 原来每次居中，需 9 次拖动。
    assert len(roster.drags) <= 7


def test_scan_from_bottom_keeps_first_slot_visible(roster):
    roster.offset = 1930
    roster.row.update(CastoriceGossamerFlutter=14, Himeko=15)
    picker = character_list.CharacterList(roster)
    assert picker.select([["Himeko", 1], ["CastoriceGossamerFlutter", -1]])
    assert roster.selected == ["Himeko", "CastoriceGossamerFlutter"]
    assert not roster.drags


def test_reverse_scan_only_moves_toward_first_slot(roster):
    roster.offset = 1930
    picker = character_list.CharacterList(roster)
    assert picker.select([["DanHeng", 1], ["March7th", -1]])
    assert roster.selected == ["DanHeng", "March7th"]
    assert roster.drags and all(distance < 0 for distance in roster.drags)


def test_list_reordered_between_teams_recovers_without_clicking_old_position(roster):
    picker = character_list.CharacterList(roster)
    first, second = [['DanHeng', -1]], [['Himeko', -1]]
    picker.begin(first, second)
    assert picker.select(first)
    roster.row['Himeko'], roster.row['March7th'] = 4, 12
    assert picker.select(second)
    assert roster.selected == ['DanHeng', 'Himeko']


@pytest.mark.parametrize('interrupt', [1, 2, 3])
def test_interrupted_drag_never_starts_clicking(roster, interrupt):
    roster.interrupt = interrupt
    picker = character_list.CharacterList(roster)
    assert not picker.select([['DanHeng', 0], ['Himeko', -1]])
    assert len(roster.drags) == interrupt
    assert not roster.attempts


def test_single_missing_character_stops_before_any_click(roster):
    del roster.row['Himeko']
    picker = character_list.CharacterList(roster)
    assert not picker.select([['DanHeng', 0], ['Himeko', 1]])
    assert len(roster.drags) <= 4 * character_list.MAX_DRAGS
    assert not roster.attempts


@pytest.mark.parametrize('ignored', [1, 2])
def test_retry_only_unchanged_unselected_avatar(roster, ignored):
    roster.ignore = ignored
    picker = character_list.CharacterList(roster)
    assert picker.select([['DanHeng', 0]]) is (ignored == 1)
    assert roster.attempts == ['DanHeng', 'DanHeng']


def test_missing_thumb_uses_stationary_list_and_full_avatars(roster):
    roster.thumb = False
    picker = character_list.CharacterList(roster)
    assert picker.select([['March7th', 1], ['DanHeng', 0]])
    assert roster.selected == ['March7th', 'DanHeng']


def test_stellar_third_team_recovers_clipped_yaoguang_from_index(roster):
    roster.origin = 24
    roster.row['YaoGuang'] = roster.row.pop('DanHeng')
    roster.templates['YaoGuang'] = np.array(Image.open('assets/images/share/character/YaoGuang.png').convert('RGB'))
    picker = character_list.CharacterList(roster)
    teams = [[['March7th', -1]], [['CastoriceGossamerFlutter', -1]], [['Himeko', -1], ['YaoGuang', 1]]]
    picker.begin(*teams)
    picker._scan = Mock(wraps=picker._scan)
    assert picker.select(teams[0])
    assert picker.select(teams[1])

    # 模拟选完第三队首人后列表回滚不足，爻光只露出下半张脸。
    locate = picker._locate

    def locate_next(name, next_name=None):
        if name == 'YaoGuang':
            assert roster.selected[-1] == 'Himeko'
            roster.offset = 85
            assert picker._match(name, picker._capture()) is None
        return locate(name, next_name)

    picker._locate = locate_next
    assert picker.select(teams[2])
    assert roster.selected == ['March7th', 'CastoriceGossamerFlutter', 'Himeko', 'YaoGuang']
    assert picker._scan.call_count == 1
    assert roster.drags[-1] < 0 and roster.offset == 0


@pytest.mark.parametrize('origin, shift', [(12, 8), (24, 12)])
def test_join_uses_click_frame_when_list_moves_after_locating(roster, origin, shift):
    roster.origin = origin
    roster.offset = 0
    click = roster.click_element

    def click_after_scroll(*args, **kwargs):
        # 定位后列表又移动了一小段，点击重新截图时头像仍完整可见。
        roster.offset += shift
        return click(*args, **kwargs)

    roster.click_element = click_after_scroll
    assert character_list.CharacterList(roster).select([['DanHeng', 0]])
    assert roster.attempts == ['DanHeng']
    assert roster.selected == ['DanHeng']


@pytest.mark.parametrize('status', ['not_found', 'dispatch_failed'])
def test_missing_avatar_in_click_frame_retries_only_if_no_input_sent(roster, status):
    click = roster.click_element

    def lose_target(*args, **kwargs):
        # 点击时首行已被裁切，只有明确未发送点击才允许重新定位。
        roster.offset = 85
        roster.take_screenshot(character_list.LIST_CROP)
        roster.last_click_status = status
        roster.click_element = click
        return False

    roster.click_element = lose_target
    assert character_list.CharacterList(roster).select([['DanHeng', 0]]) is (status == 'not_found')
    assert roster.attempts == (['DanHeng'] if status == 'not_found' else [])


def test_input_failure_after_click_does_not_toggle_joined_character(roster):
    click = roster.click_element

    def interrupted(*args, **kwargs):
        click(*args, **kwargs)
        return False

    roster.click_element = interrupted
    assert character_list.CharacterList(roster).select([['DanHeng', 0]])
    assert roster.attempts == ['DanHeng']


def test_movement_without_team_badge_stops_instead_of_clicking_again(roster):
    def shift(*args, **kwargs):
        roster.attempts.append('shift')
        roster.offset += 25
        return True

    roster.click_element = shift
    assert not character_list.CharacterList(roster).select([['DanHeng', 0], ['March7th', 1]])
    assert roster.attempts == ['shift']


def test_missing_pair_scans_down_once_without_rewinding(roster, monkeypatch):
    roster.offset = 0
    del roster.row['Himeko'], roster.row['March7th']
    error = Mock()
    monkeypatch.setattr(character_list.log, 'error', error)
    picker = character_list.CharacterList(roster)
    picker.begin([['Himeko', 1]], [['March7th', 1]])
    assert not picker.select([['Himeko', 1]])
    assert roster.drags and all(distance > 0 for distance in roster.drags)
    assert len(roster.drags) <= character_list.MAX_DRAGS
    assert not roster.attempts
    message = error.call_args.args[0]
    assert '姬子' in message and '三月七' in message and '配置' in message


def test_transient_match_miss_rechecks_without_rewind(roster, monkeypatch):
    roster.offset = 0
    match = roster.find_element
    missed = False

    def intermittent(*args, **kwargs):
        nonlocal missed
        if not missed:
            missed = True
            return None
        return match(*args, **kwargs)

    monkeypatch.setattr(roster, 'find_element', intermittent)
    assert character_list.CharacterList(roster).select([['DanHeng', 1]])
    assert not roster.drags


def test_stale_hint_does_not_reverse_drag_after_overshoot(roster, monkeypatch):
    picker = character_list.CharacterList(roster)
    picker.positions['Himeko'] = character_list.Position(400, 50, 383)
    roster.offset = 0
    move = picker._move
    monkeypatch.setattr(picker, '_move', lambda distance: move(460 if distance > 0 else -460))
    assert not picker._locate('Himeko')
    assert roster.drags == [460]


def test_auto_trailblazer_matches_other_portrait_on_same_path(roster):
    roster.offset = 0
    for key in ('StelleRemembrance', 'CaelumRemembrance'):
        roster.templates[key] = np.array(Image.open(f'assets/images/share/character/{key}.png').convert('RGB'))
    roster.row = {'CaelumRemembrance': 0}
    picker = character_list.CharacterList(roster)
    picker.auto_trailblazer = True
    assert picker.select([['StelleRemembrance', -1]])
    assert roster.selected == ['CaelumRemembrance']


@pytest.mark.parametrize("automatic", [False, True])
def test_two_costumes_across_pages_and_recheck(roster, automatic, monkeypatch):
    monkeypatch.setattr(character_list.edition, "SMART_TEAM", True)
    roster.row = {"FireflySpringMissive": 0, "RuanMeiPlumblossomLetter": 12}
    for key in (*roster.row, "Firefly", "RuanMei"):
        roster.templates[key] = np.array(Image.open(f"assets/images/share/character/{key}.png").convert("RGB"))
    picker = character_list.CharacterList(roster)
    picker.auto_trailblazer = automatic
    team = [["Firefly", -1], ["RuanMei", 0]]
    picker.begin(team)
    assert picker.select(team)
    assert roster.selected == list(roster.row)


def test_inertia_skips_row_corrected_once(roster):
    roster.row["March7th"] = 5
    roster.offset = 0
    original = roster.drag_mouse

    def jump(*args, **kwargs):
        ok = original(*args, **kwargs)
        if len(roster.drags) == 1:
            roster.offset += 350
        return ok

    roster.drag_mouse = jump
    picker = character_list.CharacterList(roster)
    assert picker.select([["March7th", -1]])
    assert roster.drags[0] > 0 and roster.drags[1] < 0
    assert roster.selected == ["March7th"]

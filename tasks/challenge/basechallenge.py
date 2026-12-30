from functools import partial
from typing import Optional
from PIL import Image, ImageChops, ImageStat
from module.automation import auto
from module.automation.input_base import GameWindowLost, InputInterrupted
from module.automation.automation import _STALE_CLICK_SCREENSHOT_AGE, screenshot_retry_timeout
from module.game.adb_transport import AdbError
from module.logger import log
from .character_list import CharacterList
import time
from time import monotonic
from utils.pause import pause_ctl


class _FrameUnavailable(Exception):
    """结束短时探测，由 check_fight 按正常时限等待窗口恢复。"""


def _probe(camera, target=None, *args, deadline=None, **kwargs):
    # 补攻前只取即时帧，战斗控件的多次截图共用同一截止时间。
    remaining = 0 if deadline is None else deadline - monotonic()
    if deadline is not None and remaining <= 0:
        return False
    # 后台正超时会标记窗口等待已耗尽，导致后续正常截图无法等待恢复。
    if getattr(getattr(camera, "input_handler", None), "is_background", False) is True:
        remaining = 0
    try:
        with screenshot_retry_timeout(remaining):
            if target is None:
                return camera.take_screenshot(**kwargs)
            return camera.find_element(target, *args, **kwargs)
    except AdbError as exc:
        if exc.code not in ("frame_timeout", "frame_clock_unavailable"):
            raise
        raise _FrameUnavailable from exc
    except GameWindowLost as exc:
        # 后台窗口重建和进程退出共用异常类型，只接受窗口暂时缺失。
        if not str(exc).startswith("未找到游戏窗口"):
            raise
        raise _FrameUnavailable from exc
    except (InputInterrupted, OSError) as exc:
        raise _FrameUnavailable from exc
    except RuntimeError as exc:
        if type(exc) is not RuntimeError:
            raise
        raise _FrameUnavailable from exc


def _roster_strip(camera):
    # 仅取右侧头像列，避开移动时变化较大的场景和血条。
    result = _probe(camera, crop=(1780/1920, 300/1080, 80/1920, 400/1080))
    if not isinstance(result, (tuple, list)) or not result or not isinstance(result[0], Image.Image):
        return None
    strip = result[0].convert("RGB").resize((40, 200))
    slots = [strip.crop((0, y, 40, y + 50)) for y in range(0, 200, 50)]
    if any(max(ImageStat.Stat(slot).stddev) < 12 for slot in slots):
        return None
    return slots


class BaseChallenge:
    def __init__(self, name: str, total_star: Optional[int], hotkey_technique: str, auto_battle_detect_enable: bool) -> None:
        self.name = name
        self.total_star = total_star
        self.hotkey_technique = hotkey_technique
        self.auto_battle_detect_enable = auto_battle_detect_enable
        self.max_level = 0
        self.max_star = 3
        self.character_list = CharacterList(auto)

    def run(self):
        try:
            return self._run_challenge()
        finally:
            self.finish_battle()

    def _run_challenge(self):
        """三个逐光捡金模式共用。满星跳过返回 None，明确失败必须传到任务入口。"""
        self.stellar.validate_teams()
        log.hr(f"准备{self.name}", 0)
        ready = self.prepare()
        if ready is None:
            return None
        if not ready:
            log.error(f"{self.name}准备失败，未开始挑战")
            return False
        if self.stellar.enabled:
            result = self.stellar.run_selected_levels()
        else:
            self.stellar.ensure_mode(False)
            result = self.start_challenges()
            if not getattr(self, "practice", False):
                self.collect_rewards()
        if result is not False:
            log.hr("完成", 2)
        return result

    def reset_battle(self):
        self.room = self.outcome = self.failure_reason = None
        self.node_scores = self.joint_retry = self.settlement_reason = None
        self.failure_signal = self.cycles = self.stars = None
        self.downed = self.exhausted = self.settled = False
        self.battle_complete = False
        self.save_battle = None

    def finish_battle(self):
        save = getattr(self, "save_battle", None)
        if not save:
            return
        from .settlement import classify
        self.save_battle = None
        if not self.outcome or (self.outcome == "confirmed_win" and not self.battle_complete):
            self.outcome = "execution_error"
        self.failure_reason = classify(self)
        save()

    def attempts(self, level):
        """手动队沿用交换，自动队只在已返回关卡时尝试一次不同的阵容。"""
        if not getattr(self, "refresh_teams", None):
            yield True
            yield False
            return
        self.floor = level
        self.floor_encounters = None
        self.retry_room = self.retry_cause = self.settlement_target = None
        for self.attempt in (1, 2):
            self.reset_battle()
            yield True
            self.finish_battle()
            self.retry_cause = self.failure_reason
            if (getattr(self, "practice", False) or not self.settled or not self.room
                    or self.outcome in ("execution_error", "settlement_unconfirmed")):
                return
            self.retry_room = self.joint_retry or self.room
            if self.retry_cause in ("character_death", "cycle_timeout") and self.joint_retry and None in self.joint_retry:
                self.retry_room = self.room

    def begin_room(self, room):
        self.attack_roster = None
        self.overworld_frames = self.reengagements = 0
        if getattr(self, "refresh_teams", None):
            self.check_team_owner()
            self.room = room
            self.outcome = None
            self.room_started = monotonic()
            self.auto_presses = 0
            self.manual_frames = 0
            self.before_failure = None
            self.next_capture = 0
            self.auto_highlight = 0
            self.ever_lit = False
            self.auto_clear = 0

    @staticmethod
    def _battle_controls(camera, *, deadline=None):
        find = camera.find_element if deadline is None else partial(_probe, camera, deadline=deadline)
        return find("./assets/images/purefiction/battle_pause.png", "image", 0.9,
                    crop=(.95, 0, .05, .08), scale_range=(.65, 1.05)) or find(
            "./assets/images/purefiction/battle_speed.png", "image", .9,
            crop=(.83, 0, .07, .08), scale_range=(.65, 1.05))

    @staticmethod
    def _prepare_hud(camera, *, deadline=None):
        match = _probe(camera, "./assets/images/purefiction/prepare_fight.png", "image", 200000,
                       crop=(0, 0, 300 / 1920, 300 / 1080), max_retries=1, deadline=deadline)
        return match is True or isinstance(match, tuple)

    def _overworld(self, camera, *, deadline=None):
        if self._prepare_hud(camera, deadline=deadline):
            return True
        # 挑战地图的详情入口在小地图下方。轮次文字在战斗中也可能出现。
        if self.attack_roster and self._same_roster(camera):
            return True
        match = _probe(camera, "查看详情", "text", include=True, crop=(0, .16, .19, .15), deadline=deadline)
        return match is True or isinstance(match, tuple)

    def _same_roster(self, camera):
        return self._matches_roster(camera, self.attack_roster)

    @staticmethod
    def _matches_roster(camera, roster):
        current = _roster_strip(camera)
        return current is not None and all(
            max(ImageStat.Stat(ImageChops.difference(before, after)).mean) <= 8
            for before, after in zip(roster, current)
        )

    def guard_engagement(self, camera, *, transition=False):
        """返回 None 继续原轮询，True 等待下一帧，False 停止本间。"""
        if not getattr(self, "room", None):
            return None
        try:
            if not self._overworld(camera):
                self.overworld_frames = 0
                return None
            self.manual_frames = self.auto_clear = self.auto_highlight = 0
            # 两间共用地图图标，只有开怪前的头像仍吻合才能在第一间补攻。
            if transition and (not self.attack_roster or not self._same_roster(camera)):
                return None
            self.overworld_frames += 1
            if self.overworld_frames >= 2:
                if self.reengagements >= 2:
                    self.battle_failure("补攻后仍在挑战地图，未能进入战斗")
                    return False
                pause_ctl.checkpoint()
                self.check_team_owner()
                self.reengagements += 1
                self.overworld_frames = 0
                log.warning(f"仍在挑战地图，第 {self.reengagements}/2 次前进补攻")
                camera.press_key("w", .8)
                pause_ctl.checkpoint()
                self.check_team_owner()
                if self._overworld(camera) and (not transition or self._same_roster(camera)):
                    camera.press_mouse()
        except _FrameUnavailable:
            self.overworld_frames = 0
        time.sleep(1)
        return True

    def observe_auto(self, camera, cfg, disabled, *, hud_checked=False):
        smart = getattr(self, "room", None)
        if not smart:
            if disabled:
                log.info("尝试开启自动战斗")
                camera.press_key(cfg.get_game_hotkey("hotkey_auto_battle", "v"))
            return
        try:
            active = (hud_checked or not self._overworld(camera)) and self._battle_controls(camera)
        except _FrameUnavailable:
            active = False
        if not active:
            self.manual_frames = 0
            self.auto_highlight = 0
            if self.auto_clear < 2:
                self.auto_clear = 0
            return
        if monotonic() >= self.next_capture:
            self._remember_battle(camera)
        lit = camera.find_element("./assets/images/screen/currency_wars/s2_auto_button.png",
                                  "image", .9, crop=(.89, 0, .06, .09), scale_range=(.8, 1.1))
        if disabled and lit:
            # 两次截图之间可能刚好发生切换，矛盾时不能再按切换键。
            self.manual_frames = self.auto_clear = self.auto_highlight = 0
            return
        if disabled:
            self.auto_clear = self.auto_highlight = 0
            self.manual_frames += 1
            if self.manual_frames >= 2 and self.auto_presses < 2:
                self.check_team_owner()
                self.manual_frames = 0
                self.auto_presses += 1
                log.info("连续两次确认手动标志，尝试开启自动战斗")
                camera.press_key(cfg.get_game_hotkey("hotkey_auto_battle", "v"))
            return
        self.manual_frames = 0
        if self.auto_clear < 2:
            self.auto_clear += 1
            if self.auto_clear == 2:
                log.info("连续两次看到战斗界面且未见手动标志，推测已自动战斗")
        if not lit:
            self.auto_highlight = 0
        elif self.auto_highlight < 2:
            self.auto_highlight += 1
            if self.auto_highlight == 2 and not self.ever_lit:
                self.ever_lit = True
                log.info("连续两次识别到自动按钮高亮")

    def _remember_battle(self, camera):
        # 每间只留最近一张战斗全帧在内存中。正常结束直接释放。
        from PIL import Image
        from module.automation.automation import screenshot_retry_timeout
        self.next_capture = monotonic() + 6
        self.check_team_owner()
        try:
            with screenshot_retry_timeout(0):
                result = camera.take_screenshot()
            frame = result[0] if isinstance(result, tuple) and result else None
            if isinstance(frame, Image.Image) and frame.width * frame.height <= 8_294_400:
                self.before_failure = frame.copy()
        except (OSError, RuntimeError) as exc:
            if isinstance(exc, RuntimeError) and type(exc) is not RuntimeError:
                raise
            log.debug(f"战斗诊断帧不可用：{exc}")

    def _room_summary(self):
        state = "按钮高亮" if self.auto_highlight >= 2 else "曾确认高亮" if self.ever_lit else "疑似开启" if self.auto_clear >= 2 else "未确认"
        return (f"{self.name} 第{self.floor}层 第{self.attempt}次 第{self.room}间，"
                f"含秘技耗时 {monotonic() - self.room_started:.1f} 秒，自动键 {self.auto_presses} 次，"
                f"自动状态{state}")

    def room_completed(self):
        if getattr(self, "room", None):
            self.check_team_owner()
            self.before_failure = None
            self.outcome = "confirmed_win"
            if getattr(self, "remember_result", None):
                if not getattr(self, "joint_score", False):
                    self.remember_result(self.room, True)
                elif self.room == 2:
                    self.remember_result(0, True)
                    self.remember_result(1, True)
            if self.room == len(getattr(self, "last_groups", ())):
                self.battle_complete = True
                self.finish_battle()
            log.info(self._room_summary() + "，分间流程完成")

    def battle_failure(self, signal, *, settled=False):
        if not getattr(self, "room", None):
            return
        self.check_team_owner()
        self.settled = settled
        self.failure_signal = signal
        confirmed = signal in ("识别到失败结算", "出现再来一次", "积分不足", "星启节点失败")
        self.outcome = "confirmed_loss" if confirmed else "execution_error"
        from .settlement import classify
        self.failure_reason = classify(self)
        from tasks.base.task_steps import save_error_screenshot
        reason = self._room_summary() + f"，{signal}，原因={self.failure_reason}"
        log.warning(reason)
        if self.before_failure is not None:
            save_error_screenshot(log, error=self._room_summary() + "，结算前战斗画面", kind="challenge",
                                  frame=self.before_failure)
            self.before_failure = None
        self.check_team_owner()
        save_error_screenshot(log, error=reason, kind="step")
        if settled and self.outcome == "confirmed_loss" and getattr(self, "remember_result", None):
            if getattr(self, "joint_retry", None):
                # 总分不足只能确认该组合失败，不能据此判定任一队单独失败。
                self.remember_result(0, False)
            else:
                self.remember_result(self.room, False)
        self.finish_battle()

    def prepare(self):
        '''切换场景并判断是否刷新'''
        raise NotImplementedError

    def start_challenges(self):
        '''查找关卡并判断星数'''
        raise NotImplementedError

    def start_challenge(self):
        '''开始挑战'''
        raise NotImplementedError

    def prepare_level(self):
        '''配置队伍'''
        raise NotImplementedError

    def start_level(self):
        '''开始关卡'''
        raise NotImplementedError

    def start_battle(self):
        '''开始战斗'''
        raise NotImplementedError

    def check_fight(self):
        '''检查战斗是否结束'''
        raise NotImplementedError

    @staticmethod
    def claim_available(camera, sleep):
        claimed = 0
        for _ in range(12):
            if not camera.click_element("./assets/images/forgottenhall/receive.png", "image", 0.9,
                                        crop=(1081/1920, 171/1080, 500/1920, 736/1080)):
                break
            if not camera.click_element("./assets/images/zh_CN/base/click_close.png", "image", 0.9, max_retries=10):
                log.warning("已点击领取，奖励弹窗未确认")
                break
            claimed += 1
            sleep(1)
        log.info(f"确认奖励弹窗 {claimed} 次")

    def collect_rewards(self):
        '''领取奖励'''
        raise NotImplementedError

    def check_star_in_ocr_results(self, ocr_results):
        '''根据星数判断是否刷新'''
        target_format = f"/{self.total_star}"
        for box in ocr_results:
            text = box[1][0]
            if target_format in text:
                text = text.replace("*", "")
                log.info(f"星数：{text}")
                current_star, _ = text.split('/')
                if current_star == str(self.total_star):
                    log.info(f"{self.name}未刷新")
                    return True
                else:
                    return False
        return False

    def select_characters(self, team_config, team_image_path, *, switch_team=True):
        '''选择角色'''
        if check := getattr(self, "check_team_owner", None):
            check()
        # 切换队伍
        if not switch_team or auto.click_element(team_image_path, "image", 0.8, max_retries=10, crop=(592.0 / 1920, 556.0 / 1080, 256.0 / 1920, 424.0 / 1080)):
            time.sleep(1)
            if not self.character_list.select(team_config):
                return False
            if check:
                check()
            time.sleep(0.5)
            # 尝试关闭命途切换窗口
            if auto.click_element("切换命途", "text", offset=(0, -68), crop=(804 / 1920, 8 / 1080, 154 / 1920, 294 / 1080)):
                time.sleep(0.5)
            return True
        return False

    def choose_buff(self, camera, index, *, crop=(0, 0, 1, 1)):
        titles = getattr(self, "selected_buffs", ())
        if index < len(titles) and titles[index]:
            return camera.click_element(titles[index], "text", include=False, max_retries=5, crop=crop)
        return camera.click_element("./assets/images/purefiction/choose.png", "image", 0.8,
                                    max_retries=10, crop=crop)

    def select_buff_effect(self, index=0):
        '''等待增益弹窗，选择效果并确认已装配'''
        confirm = "./assets/images/purefiction/confirm.png"
        button_crop = (1546 / 1920, 900 / 1080, 343 / 1920, 170 / 1080)
        # 以“装配效果”按钮确认弹窗已展开，避免点击编队背景中的相似箭头。
        if not auto.find_element(confirm, "image", 0.8, max_retries=10, crop=button_crop):
            log.error("未等到增益效果选择弹窗")
            return False
        for _ in range(3):
            if not self.choose_buff(auto, index, crop=(0.25, 0.1, 0.25, 0.6)):
                log.error("未找到增益选项")
                return False
            time.sleep(0.5)
            if not auto.click_element(confirm, "image", 0.8, max_retries=5, crop=button_crop):
                return False
            for _ in range(5):
                time.sleep(0.5)
                if not auto.find_element(confirm, "image", 0.8, crop=button_crop):
                    return True
            log.warning("装配效果后弹窗未关闭，重新选择增益")
        log.error("增益效果装配失败")
        return False

    def buff_equipped(self, crop):
        """弹窗关闭后复查原节点，空槽加号仍在说明装配未生效。"""
        if auto.find_element("./assets/images/purefiction/plus.png", "image", 0.8, crop=crop):
            log.warning("增益槽仍为空，停止本次挑战")
            return False
        return True

    def click_message_box(self):
        self._wait_entry_dialog(auto)

    def _wait_entry_dialog(self, camera, close_crop=None):
        deadline = monotonic() + 40
        world_frames = close_attempts = cancel_attempts = 0
        close_clicked = False
        dialog = (.25, .3, .5, .4)
        find = partial(_probe, camera, max_retries=1, include=True)

        def checkpoint():
            nonlocal deadline
            paused_at = monotonic()
            pause_ctl.checkpoint()
            deadline += monotonic() - paused_at

        def can_click(pos, crop, paused_before):
            checkpoint()
            if monotonic() >= deadline:
                return False
            age = getattr(camera, "screenshot_age", None)
            paused_after = pause_ctl.paused_seconds
            if paused_after != paused_before or (isinstance(age, (int, float)) and age >= _STALE_CLICK_SCREENSHOT_AGE):
                # 与 Automation.click_element 一致，慢 OCR 后只复核画面，不重复识别。
                if camera._recheck_stale_text_click(pos, crop, False, None, True) is None:
                    return False
                return pause_ctl.paused_seconds == paused_after and monotonic() < deadline
            return True

        while monotonic() < deadline:
            checkpoint()
            delay = .3
            try:
                paused_before = pause_ctl.paused_seconds
                crop = close_crop
                pos = crop and find("处关闭", "text", crop=crop)
                if not pos:
                    crop = (12/1920, 731/1080, 1904/1920, 280/1080)
                    pos = find("空白", "text", crop=crop)
                if pos:
                    world_frames = 0
                    if close_attempts < 3 and can_click(pos, crop, paused_before):
                        close_attempts += 1
                        log.info("发现进关弹窗，点击关闭")
                        close_clicked = camera.click_element_with_pos(pos) is not False
                        delay = .9
                elif find("是否终止挑战", "text", crop=dialog):
                    world_frames = 0
                    close_clicked = False
                    if cancel_attempts < 3:
                        cancel = find("取消", "text", crop=dialog, include=False)
                        if cancel and can_click(cancel, dialog, paused_before):
                            cancel_attempts += 1
                            log.info("发现终止挑战提示，点击取消")
                            camera.click_element_with_pos(cancel)
                            delay = .9
                elif close_clicked:
                    return
                elif self._prepare_hud(camera) or find("查看详情", "text", crop=(0, .16, .19, .15)):
                    world_frames += 1
                    if world_frames >= 2:
                        log.info("已进入副本大世界，结束弹窗等待")
                        return
                else:
                    world_frames = 0
            except _FrameUnavailable as exc:
                # 后台零秒取帧会将暂时不可见标为 frame_only，真正的输入中断必须上抛。
                cause = exc.__cause__
                if isinstance(cause, InputInterrupted) and not getattr(cause, "frame_only", False):
                    raise cause
                world_frames = 0
            time.sleep(max(0, min(delay, deadline - monotonic())))
        log.warning("等待进关弹窗超时")

    def use_technique_and_attack_monster(self, team):
        '''使用秘技并攻击怪物'''
        # 靠近怪物
        auto.press_key("w", 4)

        # 使用秘技
        last_index = None
        for index, (_, count) in enumerate(team, 1):
            if count > 0:
                auto.press_key(str(index))
                time.sleep(1)
                for _ in range(count):
                    auto.press_key(self.hotkey_technique)
                    time.sleep(1)
            elif count == -1:
                last_index = index

        # 切换到开怪角色
        if last_index is not None:
            auto.press_key(str(last_index))
            time.sleep(1)

        # 两间共用准备图标，开怪前留存当前队伍，不能用补攻时的画面补建基线。
        try:
            roster = _roster_strip(auto)
        except _FrameUnavailable:
            roster = None

        self.attack_roster = roster
        # 开怪
        auto.press_key(self.hotkey_technique)
        for _ in range(3):
            auto.press_mouse()
            time.sleep(1)

        try:
            if roster is not None:
                self._recover_attack(roster)
        except _FrameUnavailable:
            return

    def _recover_attack(self, roster):
        # 智能队预检和长轮询共享补攻预算。
        smart = getattr(self, "room", None)
        for attempt in range(4):
            if attempt:
                if smart and self.reengagements >= 2:
                    return
                if roster is None or not self._ready_to_attack(roster):
                    return
                if smart:
                    self.reengagements += 1
                log.warning(f"{self.name}未检测到战斗界面，第 {attempt}/{2 if smart else 3} 次前进补攻")
                auto.press_key("w", 1.5)
                if not self._ready_to_attack(roster):
                    return
                auto.press_mouse()
                time.sleep(.6)
                if not self._ready_to_attack(roster):
                    return
                auto.press_mouse()
            if self._wait_for_combat():
                return

        from tasks.base.task_steps import save_error_screenshot
        reason = f"{self.name}补攻 3 次仍未确认进入战斗，保存诊断画面，继续检查结算"
        log.warning(reason)
        save_error_screenshot(log, error=reason, kind="challenge")

    def _ready_to_attack(self, roster):
        pause_ctl.checkpoint()
        if check := getattr(self, "check_team_owner", None):
            check()
        return self._prepare_hud(auto) and self._matches_roster(auto, roster)

    def _wait_for_combat(self):
        deadline = monotonic() + 4
        while True:
            pause_ctl.checkpoint()
            controls = self._battle_controls(auto, deadline=deadline) or _probe(
                auto, "./assets/images/share/base/not_auto.png", "image", .9,
                crop=(0, 903/1080, 144/1920, 120/1080), deadline=deadline)
            if controls and (not getattr(self, "room", None) or
                             (not self._overworld(auto, deadline=deadline) and monotonic() < deadline)):
                return True
            remaining = deadline - monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(.25, remaining))

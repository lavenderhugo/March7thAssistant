import re
import time
from tasks.base.base import Base
from module.notification.notification import NotificationLevel
from .basechallenge import BaseChallenge
from .stellar import StellarChallenge
from module.automation.automation import _STALE_CLICK_SCREENSHOT_AGE
from module.automation.screenshot import Screenshot
from module.screen import screen
from module.automation import auto
from module.config import cfg
from module.logger import log
from tasks.base.task_steps import optional_reward
from utils.pause import pause_ctl


_LEVEL_BAR_CROP = (384 / 1920, 939 / 1080, 1152 / 1920, 65 / 1080)
_LEGACY_LEVEL_CROP = (330 / 1920, 90 / 1080, 1562 / 1920, 990 / 1080)


class Apocalyptic(BaseChallenge):
    def __init__(self, team1, team2, level_range=(1, 4), hotkey_technique="e", auto_battle_detect_enable=True, *, team3=None, stellar_enable=False) -> None:
        super().__init__("末日幻影", 12, hotkey_technique, auto_battle_detect_enable)
        self.team1 = team1
        self.team2 = team2
        self.level_range = level_range
        self.stellar = StellarChallenge(self, 4, team3, stellar_enable)

    def prepare(self):
        '''切换场景并判断是否刷新'''
        screen.change_to('guide4')

        if not auto.click_element("日幻影", "text", max_retries=10, crop=(274.0 / 1920, 419.0 / 1080, (670.0) / 1920, (419.0 + 322.0) / 1080), include=True):
            return False
        time.sleep(1)

        if not auto.find_element("日幻影", "text", max_retries=10, crop=(689.0 / 1920, 285.0 / 1080, 970.0 / 1920, 474.0 / 1080), include=True):
            return False
        if not getattr(self, "practice", False) and self.check_star_in_ocr_results(auto.ocr_result):
            self.save_timestamp_into_config()
            return None
        time.sleep(1)
        if not auto.click_element("传送", "text", max_retries=10):
            return False
        updated = False
        for _ in range(10):
            cues, _ = self._stage_frame()
            if self._settlement_markers(cues):
                log.warning("末日幻影传送后仍在结算页，停止进关")
                return False
            if any("已更新" in t for t in cues):
                if not updated:
                    if not auto.click_element("前往挑战", "text", max_retries=3, include=True):
                        return False
                    updated = True
            elif any("选择最高解锁关卡" in t for t in cues):
                break
            elif self._stage_cues(cues) or "常规模式" in cues:
                break
            time.sleep(.5)

        if not self.quick_unlock(auto, time.sleep):
            return False
        if not auto.click_element("日幻影", "text", max_retries=20, include=True, action="move", crop=(0.0 / 1920, 1.0 / 1080, 552.0 / 1920, 212.0 / 1080)):
            return False
        return True

    def save_timestamp_into_config(self):
        cfg.save_timestamp("apocalyptic_timestamp")

    def start_challenges(self):
        '''查找关卡并判断星数'''
        for level in range(self.level_range[0], self.level_range[1] + 1):
            # 查找关卡
            # log.info(f"查找level:{level}")
            top_left = self.find_level(level)
            if not top_left:
                log.error(f"查找第{level}层失败")
                return False
            # log.info(f"level:{level} | top_left:{top_left}")
            # 判断星数
            stars = self.judge_stars(top_left)
            log.info(f"第{level}层星数{stars}")
            if stars == self.max_star and not getattr(self, "practice", False):
                self._click_level(level, max_retries=20)
                time.sleep(0.5)
                continue

            self.ensure_auto_team(level)
            if not self.start_challenge(level):
                log.error(f"第{level}层挑战失败")
                return False
            time.sleep(3)
            if auto.find_element("3星通关所有", 'text', include=True):
                auto.click_element("确认", 'text', max_retries=10, include=True)
                auto.press_key("esc")
            time.sleep(2)

            # 常规结算的首次点击可能只展开详细积分；需要再次点击返回并确认主页。
            self.return_to_stage_list()
            if getattr(self, "refresh_teams", None):
                point = self.find_level(level)
                after = self.judge_stars(point) if point else None
                log.info(f"第{level}层历史最佳星数 {stars} → {after if after is not None else '未确认'}")
        return True

    def find_level(self, level, max_retries=4):
        '''返回关卡编号在游戏窗口内的左上角，用于定位同一标签的星星。'''
        return self._find_level_position(level, max_retries) or False

    def _find_level_position(self, level, max_retries, *, for_click=False):
        label = f"{level:02}"
        # OCR 可能把编号与状态或不补零的积分合为一框，如 034030。
        joined = re.compile(rf"{label}\s*(?:尚未挑战|未解锁|0|[1-9][0-9]{{0,4}})")
        for attempt in range(max_retries):
            for crop in (_LEVEL_BAR_CROP, _LEGACY_LEVEL_CROP):
                if not for_click:
                    window = Screenshot.get_window(cfg.game_title_name)
                    _, _, width, height = Screenshot.get_window_region(window)
                paused_before = pause_ctl.paused_seconds
                if not auto.take_screenshot(crop):
                    continue
                auto.perform_ocr()
                box = next((box for box, (text, _) in auto.ocr_result
                            if text.strip().rstrip(".,。·、:：") == label), None)
                if box is None:
                    box = next((box for box, (text, _) in auto.ocr_result
                                if joined.fullmatch(text.strip().rstrip(".,。·、:："))), None)
                if box is None:
                    continue
                if not for_click:
                    # OCR 坐标相对裁剪区域，补回裁剪偏移即可定位窗口内的星星。
                    (x, y), _ = auto.calculate_text_position(box, relative=True)
                    return x + int(width * crop[0]), y + int(height * crop[1])

                coordinates = auto.calculate_text_position(box, relative=False)
                pause_ctl.checkpoint()
                paused_after = pause_ctl.paused_seconds
                age = auto.screenshot_age
                if paused_after != paused_before or (age is not None and age >= _STALE_CLICK_SCREENSHOT_AGE):
                    if (auto._recheck_stale_text_click(coordinates, crop, False, None, True) is None
                            or pause_ctl.paused_seconds != paused_after):
                        continue
                return coordinates
            if attempt + 1 < max_retries:
                time.sleep(1)

    def _click_level(self, level, max_retries):
        box = self._find_level_position(level, max_retries, for_click=True)
        if not box:
            return False
        (left, top), (right, bottom) = box
        # 合并框只点左侧编号，避免把积分或状态当作点击中心。
        point = (left + min(right - left, bottom - top) // 2, (top + bottom) // 2)
        return auto.click_element_with_pos((point, point))

    def find_node(self, string, max_retries=4):
        '''查找结点'''
        crop = (755.0 / 1920, 203.0 / 1080, 1014.0 / 1920, 544.0 / 1080)
        window = Screenshot.get_window(cfg.game_title_name)
        _, _, width, height = Screenshot.get_window_region(window)

        for _ in range(max_retries):
            result = auto.find_element(f"{string}", "text", max_retries=4, crop=crop, relative=True, include=True)
            if result:
                return (result[0][0] / width + crop[0], result[0][1] / height + crop[1])

        return False

    def judge_stars(self, top_left):
        '''判断星数'''
        window = Screenshot.get_window(cfg.game_title_name)
        _, _, width, height = Screenshot.get_window_region(window)
        crop = (top_left[0] / width, top_left[1] / height, 278.0 / 1920, 123.0 / 1080)
        count = auto.find_element("./assets/images/purefiction/star.png", "image_count", 0.5, crop=crop, pixel_bgr=[95, 198, 255])
        # log.info(f"star count:{count}")
        return count if count is not None and 0 <= count <= 3 else None

    def start_challenge(self, level):
        from utils.runs import DETAIL_TEXT, publish_detail
        publish_detail(DETAIL_TEXT["challenge"], level=level)
        '''开始挑战'''
        for status in self.attempts(level):
            log.info(f"开始挑战第{level:02}层")
            self.boss_hints = {}
            if not self._open_regular_teams(level):
                return False

            # 准备关卡
            if not self.prepare_level(status):
                log.error("配置队伍失败")
                return False

            if check := getattr(self, "check_team_owner", None):
                check()
            if not self.start_level():
                log.error("开始关卡失败")
                return False

            # 开始战斗
            if self.start_battle(status):
                self.max_level = level
                log.info("战斗完成")
                return True
            else:
                log.error("战斗失败")

        return False

    def _open_regular_teams(self, level):
        '''选中普通关卡后，从主页或节点详情进入两队编队'''
        if not self._click_level(level, max_retries=5):
            log.error("点击关卡失败")
            return False
        time.sleep(1)
        for _ in range(10):
            if auto.find_element("角色列表", "text", crop=(0, 0.10, 0.30, 0.15), include=False):
                return True
            # 未挑战关卡的“前往挑战”位于主页下方中央。
            opened = auto.click_element("前往挑战", "text",
                                        crop=(0.35, 0.72, 0.30, 0.12), include=False)
            if not opened:
                # 已挑战关卡可能从右侧“更换编队”进入，或需先打开节点详情。
                opened = auto.click_element("更换编队", "text",
                                            crop=(0.80, 0.64, 0.20, 0.20), include=False)
                if not opened:
                    if auto.click_element(["节点一", "节点—", "节点二"], "text",
                                          crop=(0.20, 0.74, 0.60, 0.08), include=False):
                        time.sleep(1)
                        continue
                    opened = auto.click_element("前往挑战", "text",
                                                crop=(0.80, 0.64, 0.20, 0.30), include=False)
            if opened:
                return self._wait_for_regular_teams()
            time.sleep(1)
        log.error("未进入末日幻影普通关两队编队界面")
        return False

    def _wait_for_regular_teams(self):
        # 普通关可能先显示首领说明，也可能直接进入编队。
        for _ in range(20):
            if auto.take_screenshot():
                button = auto.find_element(["下一步", "前往编队"], "text",
                                           take_screenshot=False, include=False)
                if button:
                    if getattr(self, "refresh_teams", None):
                        from .weakness import boss_brief
                        self.check_team_owner()
                        brief = boss_brief(auto.screenshot)
                        if brief:
                            self.boss_hints[brief[0]] = brief[1]
                    auto.click_element(["下一步", "前往编队"], "text", include=False)
                elif (auto.find_element("角色列表", "text", need_ocr=False, include=False)
                      or (auto.find_element(["角色编队", "编队"], "text", need_ocr=False, include=False)
                          and auto.find_element(["节点一", "节点—"], "text", need_ocr=False, include=True)
                          and auto.find_element("节点二", "text", need_ocr=False, include=True))):
                    return True
            time.sleep(1)
        log.error("未进入末日幻影普通关两队编队界面")
        return False

    def prepare_level(self, status):
        '''配置队伍'''
        # if auto.find_element("./assets/images/forgottenhall/team1.png", "image", 0.8, max_retries=10, crop=(592.0 / 1920, 556.0 / 1080, 256.0 / 1920, 424.0 / 1080)):
        if auto.find_element("节点一", "text", max_retries=20, crop=(963.0 / 1920, 209.0 / 1080, 798.0 / 1920, 252.0 / 1080), include=True):
            if status:
                if refresh := getattr(self, "refresh_teams", None):
                    refresh(self, auto, 2)
                if not auto.click_element("./assets/images/forgottenhall/reset.png", "image", 0.8, max_retries=10, crop=(1280.0 / 1920, 115.0 / 1080, 215.0 / 1920, 59.0 / 1080)):
                    return False
                time.sleep(0.5)
                self.character_list.begin(self.team1, self.team2)
                if not self.select_characters(self.team1, "team1"):
                    return False
                if not self.select_characters(self.team2, "team2"):
                    return False
                if not self.select_buff():
                    self.outcome = "execution_error"
                    log.error("选择buff失败")
                    return False
                return True
            else:
                if not auto.click_element("./assets/images/forgottenhall/switch.png", "image", 0.8, max_retries=10, crop=(617.0 / 1920, 432.0 / 1080, 1294.0 / 1920, 510.0 / 1080)):
                    return False
                time.sleep(0.5)
                return True
        return False

    def select_characters(self, team_config, team_name):
        '''选择角色'''
        # 切换队伍
        if "team1" in team_name:
            top_left = self.find_node("节点一")
        else:
            top_left = self.find_node("节点二")
        if not top_left:
            log.error(f"没有找到{team_name}对应的节点")
            return False
        # log.info(top_left)
        time.sleep(0.5)
        if auto.click_element('./assets/images/apocalyptic/team.png', "image", 0.5, max_retries=20, crop=(*top_left, 792.0 / 1920, 254.0 / 1080)):
            # 列表已打开，复用局部识别、刷新截图和列表内滚动，避免定位到敌人等级。
            if not BaseChallenge.select_characters(self, team_config, None, switch_team=False):
                return False
            auto.click_element("节点一", "text", max_retries=20, crop=(963.0 / 1920, 209.0 / 1080, 798.0 / 1920, 252.0 / 1080), include=True)
            return True
        return False

    def select_buff(self):
        '''选择增益效果'''
        for index, label in enumerate(("节点一", "节点二")):
            top_left = self.find_node(label)
            if not top_left:
                return False
            crop = (*top_left, 792 / 1920, 254 / 1080)
            if not auto.click_element("./assets/images/purefiction/plus.png", "image", 0.8,
                                      max_retries=10, crop=crop):
                return False
            if not self.choose_buff(auto, index):
                return False
            confirm = "./assets/images/purefiction/confirm.png"
            if not auto.click_element(confirm, "image", 0.8, max_retries=10):
                return False
            for _ in range(5):
                time.sleep(.5)
                if not auto.find_element(confirm, "image", 0.8):
                    break
            else:
                return False
            if not self.find_node(label) or not self.buff_equipped(crop):
                return False
        return True

    def start_level(self):
        '''开始关卡'''
        # 新版编队先确认，再回到节点详情点击前往挑战；旧版可直接前往挑战。
        if auto.click_element("确认", "text", crop=(0.77, 0.87, 0.22, 0.08), include=False):
            time.sleep(1)
        # if auto.click_element("./assets/images/purefiction/start.png", "image", 0.8, max_retries=10, crop=(1546 / 1920, 962 / 1080, 343 / 1920, 62 / 1080)):
        if auto.click_element(f"前往挑战", "text", max_retries=20, crop=(0, 0, 1, 1), include=True):
            if auto.find_element("./assets/images/apocalyptic/warning.png", "image", max_retries=10, threshold=0.9):
                auto.click_element(f"确认", "text", max_retries=20, crop=(0, 0, 1, 1), include=True)
            log.info(f"开始挑战")
            return self.click_message_box()
        return False

    def start_battle(self, status=True):
        '''开始战斗'''
        for i in [1, 2]:
            self.begin_room(i)
            log.info(f"进入第{i}间")
            self.use_technique_and_attack_monster(getattr(self, f"team{i if status else 3 - i}"))

            if self.check_fight(30 * 60):
                self.room_completed()
                time.sleep(0.5)
                if i == 1 and not self.click_message_box():
                    return False
                continue
            else:
                return False

        return True

    def _failed_node(self):
        self.battle_failure("识别到失败结算")
        if not getattr(self, "room", None):
            auto.click_element("./assets/images/apocalyptic/back.png", "image", 0.8, 10)
            return False
        # 首次点击可能只展开积分详情，图片未命中时仍可用文字返回。
        auto.click_element("./assets/images/apocalyptic/back.png", "image", 0.8)
        self.return_to_stage_list()
        self.settled = True
        failed_room = self.room
        if self.room == 2 and self.node_scores and self.settlement_reason in (
            "as_boss_undefeated", "low_score", "failure"
        ):
            from .auto_team import _weak_node
            from module.team_builder import Mode
            self.joint_retry = self.node_scores
            weak = _weak_node(self.node_scores, Mode.AS)
            failed_room = 0 if weak is None else weak + 1
        elif self.room == 2 and not self.downed:
            self.joint_retry = (None, None)
            failed_room = 0
        if self.outcome == "confirmed_loss" and getattr(self, "remember_result", None):
            self.remember_result(failed_room, False)
        return False

    def check_fight(self, timeout, *, final=False):
        '''检查战斗是否结束'''
        if final:
            return self.check_stellar_settlement(timeout)
        time.sleep(5)
        start_time = self.active_time(time.monotonic)
        while self.active_time(time.monotonic) - start_time < timeout:
            # 一节点完成
            if auto.find_element("./assets/images/apocalyptic/next_node.png", "image", 0.9):
                # 挑战失败
                if auto.find_element("./assets/images/purefiction/fail.png", "image", 0.9):
                    return self._failed_node()
                # 前往下一节点
                else:
                    if getattr(self, "room", None) and self.room != 1:
                        self.outcome = "settlement_unconfirmed"
                        log.warning("第二间仍显示下一节点，未确认最终结算")
                        return False
                    return bool(auto.click_element("./assets/images/apocalyptic/next_node.png", "image", 0.9))
            elif auto.find_element("./assets/images/apocalyptic/back.png", "image", 0.8, max_retries=1):
                failed = bool(auto.find_element("./assets/images/purefiction/fail.png", "image", 0.9))
                outcome = False if failed else None
                if getattr(self, "room", None):
                    from .settlement import resolve

                    def failed_check():
                        return bool(auto.find_element("./assets/images/purefiction/fail.png", "image", 0.9,
                                                      take_screenshot=False))

                    outcome, _ = resolve(self, auto, failed, failed_check=failed_check)
                if outcome is False:
                    return self._failed_node()
                else:
                    expanded = auto.click_element("挑战结束", "text", max_retries=10, crop=(0, 0, 1, 1), include=True)
                    time.sleep(2)
                    if getattr(self, "room", None) and expanded and outcome is None and self.settlement_reason != "conflict":
                        outcome, _ = resolve(self, auto, False, failed_check=failed_check)
                        if outcome is False:
                            return self._failed_node()
                    if auto.click_element("./assets/images/apocalyptic/back.png", "image", 0.8, 10):
                        if getattr(self, "room", None) and (self.room != 2 or outcome is None):
                            self.return_to_stage_list()
                            if self.room != 2:
                                self.outcome = "settlement_unconfirmed"
                            log.warning("末日幻影未确认最终胜利，不记为通关")
                            return False
                        return True
                    else:
                        return False
            guard = self.guard_engagement(auto)
            if guard is False:
                return False
            if guard:
                continue
            if self.auto_battle_detect_enable:
                self.observe_auto(auto, cfg, auto.find_element("./assets/images/share/base/not_auto.png", "image", 0.8, crop=(0.0 / 1920, 903.0 / 1080, 144.0 / 1920, 120.0 / 1080)), hud_checked=True)

            time.sleep(2)

        self.battle_failure("等待战斗结算超时")
        log.error("战斗超时")
        return False

    def check_stellar_settlement(self, timeout):
        '''星启最后一个节点：按结算标题判定结果，返回主页由星启流程统一处理'''
        time.sleep(5)
        title_crop = (0.3, 0.15, 0.4, 0.3)
        start_time = self.active_time(time.monotonic)
        while self.active_time(time.monotonic) - start_time < timeout:
            failed = auto.find_element("失败", "text", crop=title_crop, include=True)
            title = auto.find_element(["挑战结束", "挑战成功", "挑战失败"], "text", crop=title_crop, include=False)
            if failed or title or auto.find_element("返回", "text", crop=(.2, .75, .6, .25), include=True):
                if title and auto.matched_text == "挑战成功":
                    return None if failed else True
                if failed or (title and auto.matched_text == "挑战失败"):
                    return False
                return None
            guard = self.guard_engagement(auto, stellar=True)
            if guard is False:
                raise RuntimeError("末日幻影星启最终节点未能接敌")
            if guard:
                continue
            if self.auto_battle_detect_enable:
                self.observe_auto(auto, cfg, auto.find_element("./assets/images/share/base/not_auto.png", "image", 0.8, crop=(0.0 / 1920, 903.0 / 1080, 144.0 / 1920, 120.0 / 1080)))

            time.sleep(2)

        self.battle_failure("等待战斗结算超时")
        log.error("战斗超时")
        raise RuntimeError("等待末日幻影星启最终结算超时")

    def click_message_box(self) -> bool:
        return self._wait_entry_dialog(auto, close_crop=(855/1920, 784/1080, 211/1920, 41/1080))

    @staticmethod
    def _stage_frame():
        shot = auto.take_screenshot()
        if not isinstance(shot, tuple) or not shot:
            return set(), None
        from .weakness import _ocr
        # 关卡编号和结算返回按钮都在原先 930px 的下边界之外。
        text, summary = _ocr(shot[0], (0, 0, 1920, 1020), separator="\n")
        return set(text.splitlines()), summary

    @staticmethod
    def _settlement_markers(cues):
        return [key for key in ("挑战结束", "返回末日幻影", "重新挑战") if any(key in t for t in cues)]

    @staticmethod
    def _stage_cues(cues):
        return "末日幻影" in cues and (
            bool(cues & {"01", "02", "03", "04", "奇珍琳琅", "更换编队"})
            or any(t.startswith(("当期信息", "当前信息")) for t in cues)
        )

    @staticmethod
    def _on_stage_list():
        cues, summary = Apocalyptic._stage_frame()
        markers = Apocalyptic._settlement_markers(cues)
        markers.extend(key for key in ("选择最高解锁关卡", "已更新") if any(key in t for t in cues))
        if not markers:
            if Apocalyptic._stage_cues(cues):
                log.info(f"末日幻影关卡列表已由标题及关卡信息确认 {summary}")
                return True
            if screen.check_screen("apocalyptic", take_screenshot=summary is None):
                return True
        log.info(f"末日幻影返回落点未确认，标记={','.join(markers) or '未知'} {summary or 'reason=no_frame'}")
        return False

    def return_to_stage_list(self):
        '''点击结算返回按钮，回到末日幻影主页'''
        for _ in range(5):
            if self._on_stage_list():
                return
            if not auto.click_element("返回末日幻影", "text", crop=(0.5, 0.78, 0.34, 0.20), include=False):
                # 失败结算的按钮位置可能不同，沿用星启失败时的“返回”识别范围。
                if not auto.click_element("返回", "text", crop=(0.2, 0.75, 0.6, 0.25), include=True):
                    log.debug("末日幻影未找到可点击的返回按钮，等待下一帧")
            time.sleep(2)
        if not self._on_stage_list():
            raise RuntimeError("结算后返回末日幻影失败")

    @optional_reward("末日幻影奖励")
    def collect_rewards(self):
        '''领取奖励'''
        # 星启结束后也可领取之前获得的奖励，零分结算不能记为本次通关。
        if self.max_level <= 0 and not (self.stellar.enabled and self.stellar.result is not None):
            return
        if self.max_level > 0:
            self.save_timestamp_into_config()
        time.sleep(2)
        screen.wait_for_screen_change('apocalyptic')
        # 领取星琼
        if auto.click_element("./assets/images/share/base/RedExclamationMark.png", "image", 0.9, max_retries=5, crop=(24.0 / 1920, 769.0 / 1080, 221.0 / 1920, 138.0 / 1080)):
            time.sleep(1)

            self.claim_available(auto, time.sleep)

            if self.max_level > 0:
                Base.send_notification_with_screenshot(cfg.notify_template['LevelCleared'].format(name=self.name, level=self.max_level), NotificationLevel.ALL)
            else:
                log.info("末日幻影奖励检查完成")

            auto.press_key("esc")
            time.sleep(1)
        elif self.stellar.enabled:
            log.info("末日幻影没有发现可领取的奖励")
        else:
            log.info("未检测到可领奖标记，领取状态未知")

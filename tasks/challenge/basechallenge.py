from typing import Optional
from module.automation import auto
from module.logger import log
from .character_list import CharacterList
import time
from time import monotonic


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

    def attempts(self, level):
        """手动队沿用交换，自动队只在已返回关卡时尝试一次不同的阵容。"""
        if not getattr(self, "refresh_teams", None):
            yield True
            yield False
            return
        self.floor = level
        self.retry_room = None
        for self.attempt in (1, 2):
            self.room = None
            self.settled = False
            yield True
            if getattr(self, "practice", False) or not self.settled or not self.room:
                return
            self.retry_room = self.room

    def begin_room(self, room):
        if getattr(self, "refresh_teams", None):
            self.check_team_owner()
            self.room = room
            self.room_started = monotonic()
            self.auto_presses = 0
            self.auto_clear = 0

    def observe_auto(self, camera, cfg, disabled):
        smart = getattr(self, "room", None)
        if disabled:
            if smart:
                self.auto_clear = 0
                if self.auto_presses >= 2:
                    return
                self.check_team_owner()
                self.auto_presses += 1
            log.info("尝试开启自动战斗")
            camera.press_key(cfg.get_game_hotkey("hotkey_auto_battle", "v"))
        elif smart and self.auto_presses and self.auto_clear < 2:
            active = camera.find_element("./assets/images/purefiction/battle_pause.png", "image", 0.9,
                                         crop=(0.95, 0, 0.05, 0.08), scale_range=(0.65, 1.05))
            self.auto_clear = self.auto_clear + 1 if active else 0
            if self.auto_clear == 2:
                log.info("连续两次看到战斗界面且未见手动标志，推测已自动战斗")

    def _room_summary(self):
        return (f"{self.name} 第{self.floor}层 第{self.attempt}次 第{self.room}间，"
                f"含秘技耗时 {monotonic() - self.room_started:.1f} 秒，自动键 {self.auto_presses} 次，"
                f"自动状态{'疑似开启' if self.auto_clear >= 2 else '未确认'}")

    def room_completed(self):
        if getattr(self, "room", None):
            self.check_team_owner()
            log.info(self._room_summary() + "，分间流程完成")

    def battle_failure(self, signal, *, settled=False):
        if not getattr(self, "room", None):
            return
        self.check_team_owner()
        self.settled = settled
        from tasks.base.task_steps import save_error_screenshot
        reason = self._room_summary() + f"，{signal}，具体原因待核对"
        log.warning(reason)
        save_error_screenshot(log, error=reason, kind="step")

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

    def select_buff_effect(self):
        '''等待增益弹窗，选择效果并确认已装配'''
        confirm = "./assets/images/purefiction/confirm.png"
        button_crop = (1546 / 1920, 900 / 1080, 343 / 1920, 170 / 1080)
        # 以“装配效果”按钮确认弹窗已展开，避免点击编队背景中的相似箭头。
        if not auto.find_element(confirm, "image", 0.8, max_retries=10, crop=button_crop):
            log.error("未等到增益效果选择弹窗")
            return False
        for _ in range(3):
            if not auto.click_element("./assets/images/purefiction/choose.png", "image", 0.8,
                                      max_retries=10, crop=(0.25, 0.1, 0.25, 0.6)):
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

    def click_message_box(self):
        '''等待游戏加载并点击弹窗'''
        if auto.find_element("空白", "text", max_retries=120, crop=(12.0 / 1920, 731.0 / 1080, 1904.0 / 1920, 280.0 / 1080), include=True):
            time.sleep(1)
            # 关闭弹窗
            auto.press_key("esc")
            time.sleep(1)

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

        # 开怪
        auto.press_key(self.hotkey_technique)
        for _ in range(3):
            auto.press_mouse()
            time.sleep(1)

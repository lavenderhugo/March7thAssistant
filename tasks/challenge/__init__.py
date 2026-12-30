from functools import partial

from utils.game_options import game_option_enabled
from .memoryofchaos import MemoryOfChaos
from .memoryone import MemoryOne
from .purefiction import PureFiction
from .apocalyptic import Apocalyptic
from typing import Literal
from module.config import cfg
from utils import edition

_EXAMPLE_TEAMS = (
    [["Asta", -1], ["JingYuan", 1], ["Tingyun", 2], ["Huohuo", 1]],
    [["FuXuan", 1], ["Bronya", 1], ["Pela", -1], ["Qingque", 1]],
)


class ChallengeManager:
    def __init__(self):
        technique_key = cfg.get_game_hotkey("hotkey_technique", "e")
        self.game_modes = {
            "memoryofchaos": MemoryOfChaos(cfg.forgottenhall_team1, cfg.forgottenhall_team2, cfg.forgottenhall_level, technique_key, game_option_enabled(cfg, "auto_battle_detect_enable"),
                                          team3=cfg.get_value("forgottenhall_team3", [["DanHeng", -1]]) or [["DanHeng", -1]],
                                          stellar_enable=bool(cfg.get_value("forgottenhall_stellar_enable", False))),
            "purefiction": PureFiction(cfg.purefiction_team1, cfg.purefiction_team2, cfg.purefiction_level, technique_key, game_option_enabled(cfg, "auto_battle_detect_enable"),
                                      team3=cfg.get_value("purefiction_team3", [["DanHeng", -1]]) or [["DanHeng", -1]],
                                      stellar_enable=bool(cfg.get_value("purefiction_stellar_enable", False))),
            "memoryone": MemoryOne(cfg.daily_memory_one_team, technique_key, game_option_enabled(cfg, "auto_battle_detect_enable")),
            "apocalyptic": Apocalyptic(cfg.apocalyptic_team1, cfg.apocalyptic_team2, cfg.apocalyptic_level, technique_key, game_option_enabled(cfg, "auto_battle_detect_enable"),
                                      team3=cfg.get_value("apocalyptic_team3", [["DanHeng", -1]]) or [["DanHeng", -1]],
                                      stellar_enable=bool(cfg.get_value("apocalyptic_stellar_enable", False))),
        }

    def run(self, mode: Literal["memoryofchaos", "purefiction", "memoryone", "apocalyptic"], count=1):
        game_mode = self.game_modes.get(mode)
        if mode == "memoryone":
            return game_mode.run(count)
        if edition.SMART_TEAM:
            from module.logger import log
            prefix = "forgottenhall" if mode == "memoryofchaos" else mode
            source = cfg.get_value(f"{prefix}_team_source", "auto")
            example = (game_mode.team1, game_mode.team2) == _EXAMPLE_TEAMS
            if source == "manual" and example:
                raise RuntimeError("固定配队仍为示例，请设置自己的队伍或切换为自动配队。")
            automatic = source != "manual"
            label = "自动配队" if automatic else "固定队伍"
            log.info(f"SmartTeam {edition.BUILD} {game_mode.name} 配队来源：{label}，设置={source}")
            if automatic:
                from .auto_team import prepare
                # 星启混跑会临时缩短常规关范围，扫描仍需覆盖原计划的三队。
                game_mode.prepare_auto_team = partial(prepare, game_mode, mode, cfg, levels=game_mode.level_range)
        return game_mode.run()


def start(mode: Literal["memoryofchaos", "purefiction", "memoryone", "apocalyptic"], count=1):
    challenge_manager = ChallengeManager()
    return challenge_manager.run(mode, count)


def start_memory_one(count=1):
    if cfg.daily_memory_one_enable:
        challenge_manager = ChallengeManager()
        return challenge_manager.run("memoryone", count)


def practice(floor, token, mode="memoryofchaos"):
    """独立单次实战，不改变常规任务的关卡、队伍或时间戳。"""
    limit = {"memoryofchaos": 11, "purefiction": 4, "apocalyptic": 4}.get(mode, 0)
    if not edition.SMART_TEAM or type(floor) is not int or not 1 <= floor <= limit or not token:
        raise ValueError("仅支持智能配队版混沌回忆第 1–11 层、虚构叙事和末日幻影第 1–4 层验证")
    from .auto_team import prepare
    game = ChallengeManager().game_modes[mode]
    game.practice = True
    game.level_range = (floor, floor)
    game.stellar.enabled = False
    prepare(game, mode, cfg, practice_token=token)
    return game.run()

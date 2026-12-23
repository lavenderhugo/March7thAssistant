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
        if edition.SMART_TEAM and (game_mode.team1, game_mode.team2) == _EXAMPLE_TEAMS:
            from .auto_team import prepare
            prepare(game_mode, mode, cfg)
        return game_mode.run()


def start(mode: Literal["memoryofchaos", "purefiction", "memoryone", "apocalyptic"], count=1):
    challenge_manager = ChallengeManager()
    return challenge_manager.run(mode, count)


def start_memory_one(count=1):
    if cfg.daily_memory_one_enable:
        challenge_manager = ChallengeManager()
        return challenge_manager.run("memoryone", count)


def practice(floor, token):
    """独立单次实战，不改变常规任务的关卡、队伍或时间戳。"""
    if not edition.SMART_TEAM or type(floor) is not int or not 1 <= floor <= 11 or not token:
        raise ValueError("仅支持智能配队版混沌回忆第 1–11 层验证")
    from .auto_team import prepare
    game = ChallengeManager().game_modes["memoryofchaos"]
    game.practice = True
    game.level_range = (floor, floor)
    game.stellar.enabled = False
    prepare(game, "memoryofchaos", cfg, practice_token=token)
    return game.run()

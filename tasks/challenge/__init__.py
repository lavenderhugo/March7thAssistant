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
_MODE_NAMES = {
    "memoryofchaos": "混沌回忆",
    "purefiction": "虚构叙事",
    "apocalyptic": "末日幻影",
}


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
        if (
            edition.SMART_TEAM
            and mode in _MODE_NAMES
            and getattr(game_mode, "team1", None) == _EXAMPLE_TEAMS[0]
            and getattr(game_mode, "team2", None) == _EXAMPLE_TEAMS[1]
        ):
            raise ValueError(
                f"{_MODE_NAMES[mode]}当前仍为默认示例配队（含景元、符玄），"
                "SmartTeam 独立测试包使用隔离配置目录，不会自动继承主线配队。"
                "请在「挑战配置 → 智能配队」导出当前账号角色，生成推荐后点「填入配置」并保存，或手动修改队伍并保存。"
            )
        return game_mode.run()


def start(mode: Literal["memoryofchaos", "purefiction", "memoryone", "apocalyptic"], count=1):
    challenge_manager = ChallengeManager()
    return challenge_manager.run(mode, count)


def start_memory_one(count=1):
    if cfg.daily_memory_one_enable:
        challenge_manager = ChallengeManager()
        return challenge_manager.run("memoryone", count)

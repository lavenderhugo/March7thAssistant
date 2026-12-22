import os
import sys
from utils import edition, paths
from module.config.config import Config


VERSION_PATH = "./assets/config/version.txt"
EXAMPLE_PATH = "./assets/config/config.example.yaml"
CONFIG_PATH = paths.config_path()

# 环境变量优先级说明：
# 以下配置项支持通过环境变量覆盖（在 Config 类的 get_value/__getattr__ 中处理）：
# - MARCH7TH_CLOUD_GAME_ENABLE -> cloud_game_enable
# - MARCH7TH_BROWSER_HEADLESS_ENABLE -> browser_headless_enable
# - MARCH7TH_BROWSER_HEADLESS_RESTART_ON_NOT_LOGGED_IN -> browser_headless_restart_on_not_logged_in
# Docker 环境和非 Windows 系统可通过设置这些环境变量来强制配置

# 非 Windows 系统强制启用云游戏（通过设置环境变量实现）
if sys.platform != 'win32':
    os.environ.setdefault("MARCH7TH_CLOUD_GAME_ENABLE", "true")
    
cfg = Config(VERSION_PATH, EXAMPLE_PATH, CONFIG_PATH)

cfg.env = os.environ.copy()
cfg.env['PATH'] = os.path.dirname(cfg.python_exe_path) + ';' + cfg.env['PATH']
cfg.useragent = {"User-Agent": f"March7thAssistant/{cfg.version}"}

if sys.platform == 'win32':
    from pylnk3 import Lnk
    import hashlib

    # 保留原有首次确认和资源完整性检查，两个版本分别保存确认记录。
    if not os.path.exists(edition.windows_disclaimer_path()):
        cfg.set_value("auto_update", False)
    try:
        with open("./assets/app/images/sponsor.jpg", "rb") as image:
            digest = hashlib.file_digest(image, "md5").hexdigest()
    except Exception:
        sys.exit(0)
    if digest != "34681acdeb55ebe4c8b3b247aa7384f3":
        sys.exit(0)

    from functools import partial
    from utils import game_search

    detect_game_path = partial(game_search.detect_game_path, cfg)
    detect_launcher_path = partial(game_search.detect_launcher_path, cfg)
    from module.accounts.runtime import defer_path_detection
    if cfg.auto_set_game_path_enable and not defer_path_detection(cfg):
        detect_game_path()
        detect_launcher_path()
"""Windows 独立包由内嵌的 PyInstaller hook 标识，运行时配置不能切换版本。"""
import os
import sys

BUILD = getattr(sys, "_m7a_build", "local")
SMART_TEAM = getattr(sys, "_m7a_smart_team", False)


def app_id():
    return "March7thAssistantSmartTeam" if SMART_TEAM else "March7thAssistant"


def windows_disclaimer_path():
    return os.path.join(os.environ["ProgramData"], app_id(), "disclaimer")

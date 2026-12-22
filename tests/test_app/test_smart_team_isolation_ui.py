from types import SimpleNamespace

from utils import edition


def test_independent_settings(content_window, qtbot, monkeypatch):
    from app import setting_interface
    from app.content.settings import advanced
    from app.tools.check_update import checkUpdate

    monkeypatch.setattr(edition, "SMART_TEAM", True)
    monkeypatch.setattr(advanced, "sys", SimpleNamespace(platform="win32"))
    page = setting_interface.SettingInterface(content_window)
    qtbot.addWidget(page)
    assert page.ensurePage("update") is None
    host = page.ensurePage("advanced").host
    assert hasattr(host, "debugModeEnableCard")
    assert not hasattr(host, "uacFreeCard")
    assert not hasattr(host, "autostartCard")
    about = page.ensurePage("about").host
    assert about.aboutCard.updateButton.isHidden()
    assert about.agentPromptCard.isHidden()
    for options in ({}, {"flag": True}, {"silent": True}):
        assert checkUpdate(object(), **options) is None

"""SmartTeam 与已安装的 Windows 主线并存。禁止接触真实计划任务。"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from utils import agent_skill, autostart, data_migration, edition, install_registry, paths, schedule, uac_free


@pytest.fixture(autouse=True)
def independent(monkeypatch):
    monkeypatch.setattr(edition, "SMART_TEAM", True)


def test_never_touch_mainline_tasks(monkeypatch):
    for module in autostart, uac_free:
        monkeypatch.setattr(module, "IS_WINDOWS", True)
    for name in ("create_task", "create_on_demand_task", "delete_task", "get_task_info", "is_task_exists", "run_task"):
        monkeypatch.setattr(schedule, name, lambda *a, **kw: pytest.fail("访问了系统计划任务"))
    assert not autostart.is_supported()
    assert not autostart.is_legacy_task_enabled()
    assert not autostart.remove_legacy_task()
    with pytest.raises(OSError):
        autostart.remove_legacy_for_setup()
    for module in autostart, uac_free:
        assert not module.is_enabled()
        assert not module.enable()
        assert not module.disable()
    assert uac_free.state() == (uac_free.STATE_OFF, None)
    with pytest.raises(uac_free.LaunchError):
        uac_free.launch([], "test")


@pytest.mark.parametrize("observer", ["0", "1"])
def test_mainline_data_untouched(tmp_path, monkeypatch, observer):
    app = tmp_path / "新版 App"
    main = tmp_path / "主线"
    app.mkdir()
    main.mkdir()
    monkeypatch.chdir(app)
    monkeypatch.setattr(paths, "_layout", None)
    monkeypatch.setattr(data_migration, "result", {})
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("MARCH7TH_CONFIG_READONLY", observer)
    monkeypatch.delenv(paths.RECOVERY_ENV, raising=False)
    monkeypatch.setenv("M7A_DATA_DIR", str(main))
    session = paths.Layout(app, main, "custom").serialize()
    monkeypatch.setenv(paths.SESSION_ENV, session)
    for folder in (app, main, app / "userdata"):
        folder.mkdir(exist_ok=True)
        (folder / "config.yaml").write_bytes(b"check_update: true\n")
    original = {p: p.read_bytes() for p in tmp_path.rglob("config.yaml")}
    assert paths.layout().root == app / "userdata-smartteam"
    assert data_migration.initialize(override=str(main), session=session)["status"] == "unchanged"
    assert Path(paths.config_path()) == app / "userdata-smartteam/config.yaml"
    assert Path(paths.characters_path()).is_relative_to(paths.layout().root)
    assert Path(paths.logs_dir()).is_relative_to(paths.layout().root)
    assert json.loads(paths.child_arguments()[1])[1] == str(paths.layout().root)
    install_registry.register_install("test")
    assert Path(install_registry.registry_path()).parent.name == "March7thAssistantSmartTeam"
    assert not (tmp_path / "March7thAssistant").exists()
    assert original == {p: p.read_bytes() for p in tmp_path.rglob("config.yaml")}


def test_no_mainline_update_or_skill_sync(monkeypatch):
    from module.update import version_check
    from module.content_visibility import Visibility

    assert not version_check.supports_in_app_update("win32")
    assert version_check.check_for_update(require_asset=True, http=object()) is None
    view = Visibility("local", False, True, False, True, False)
    assert not view.page("update")
    for key in ("autostart_open_gui", "uacFreeCard"):
        assert not view.setting(SimpleNamespace(page="advanced", id=key))
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr(agent_skill, "read_version", lambda: pytest.fail("尝试同步主线 Skill"))
    assert agent_skill.sync_installed_skills() == []


def test_reject_redirected_profile(tmp_path):
    old = tmp_path / "userdata"
    old.mkdir()
    try:
        (tmp_path / "userdata-smartteam").symlink_to(old, target_is_directory=True)
    except OSError:
        pytest.skip("需要创建符号链接的权限")
    with pytest.raises(ValueError, match="SmartTeam"):
        paths.select(tmp_path)


def test_confirmation_and_defaults(tmp_path, monkeypatch):
    from module.config.config import default_config_overrides
    monkeypatch.setenv("ProgramData", str(tmp_path))
    assert not default_config_overrides("win32")["check_update"]
    assert Path(edition.windows_disclaimer_path()) == tmp_path / "March7thAssistantSmartTeam/disclaimer"
    monkeypatch.setattr(edition, "SMART_TEAM", False)
    assert Path(edition.windows_disclaimer_path()) == tmp_path / "March7thAssistant/disclaimer"
    assert default_config_overrides("win32") == {}

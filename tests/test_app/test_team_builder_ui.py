"""在临时角色目录和内存配置上走真实 Qt 控件、信号和求解线程。"""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QWidget

from app import challenge_config_dialog as challenge
from app import team_builder_dialog as builder
from module.accounts.layers import make_shared_state_claim
from utils import edition, paths


class Host(QWidget):
    bindingChanged = Signal()
    taskFinished = Signal(int)
    taskStarted = Signal()
    logAppended = Signal(list)
    launchNotice = Signal(object, str)


@pytest.fixture
def setup(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(edition, "SMART_TEAM", True)
    monkeypatch.setattr(paths, "_layout", paths.select(tmp_path))
    host = Host()
    qtbot.addWidget(host)
    host.resize(952, 635)
    host.accountModel = SimpleNamespace(bindingChanged=host.bindingChanged, binding_blocked=Mock(return_value=False))
    host.runController = SimpleNamespace(taskFinished=host.taskFinished, taskStarted=host.taskStarted,
                                         logAppended=host.logAppended, launchNotice=host.launchNotice,
                                         stop=Mock(), current_task=None, isTaskRunning=Mock(return_value=False))
    state = {}
    config = SimpleNamespace(bound_account="123456789", _readonly=False, writes_suspended=False,
                             get_value=state.get, set_values=Mock(side_effect=state.update))
    monkeypatch.setattr(challenge, "cfg", config)
    monkeypatch.setattr(challenge.InfoBar, "error", Mock())
    monkeypatch.setattr(challenge.InfoBar, "info", Mock())

    def make(prefix="purefiction", stellar=False):
        highest = 12 if prefix == "forgottenhall" else 4
        state.update({prefix + "_level": [1, highest - 1], prefix + "_timestamp": 123,
                      prefix + "_stellar_enable": stellar, prefix + "_team3": [["DanHeng", -1]]})
        dialog = challenge.ChallengeConfigDialog("test", prefix, highest, host)
        qtbot.addWidget(dialog)
        return dialog

    return SimpleNamespace(make=make, host=host, state=state, cfg=config)


def export_file(setup, **overrides):
    from pathlib import Path
    path = Path(paths.characters_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [dict(name=name, level=80) for name in
            "流萤 忘归人 阮·梅 灵砂 乱破 椒丘 杰帕德 加拉赫 白露 艾丝妲 娜塔莎 卡芙卡".split()]
    data = dict(schema_version=1, exported_at="2026-12-22", characters=rows, failed=[], complete=True,
                account_claim=make_shared_state_claim(setup.cfg.bound_account, "cn"))
    data.update(overrides)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def open_builder(qtbot, editor):
    dialog = builder.TeamBuilderDialog(editor)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.preview is not None)
    return dialog


def generate(qtbot, dialog, demo=False):
    (dialog.demoButton if demo else dialog.generateButton).click()
    qtbot.waitUntil(lambda: dialog.preview is not None, timeout=8000)


def save(setup, monkeypatch, editor):
    card = challenge.ChallengeConfigCard(QIcon(), "test", editor.prefix, editor.highest_level, setup.host)
    card.refresh = Mock()
    monkeypatch.setattr(challenge, "ChallengeConfigDialog", Mock(return_value=editor))
    editor.exec = Mock(return_value=True)
    card._edit()
    return card


@pytest.mark.parametrize("prefix", ["forgottenhall", "purefiction", "apocalyptic"])
@pytest.mark.parametrize("nodes", [2, 3])
def test_generate_prefill_save(qtbot, setup, monkeypatch, prefix, nodes):
    export_file(setup)
    editor = setup.make(prefix)
    dialog = open_builder(qtbot, editor)
    dialog.nodes.setCurrentIndex(nodes - 2)
    assert dialog.rows[2].isHidden() == (nodes == 2)
    dialog.weaknesses[0][builder.Element.Fire].setChecked(True)
    generate(qtbot, dialog)
    assert dialog.yesButton.isEnabled(), dialog.notice.text()
    assert dialog.results.count() == nodes
    config = dialog.preview.config
    assert list(config) == [f"{prefix}_team{i+1}" for i in range(nodes)]
    dialog.yesButton.click()
    qtbot.waitUntil(lambda: dialog.closed)
    assert editor.validate_inputs()
    assert all(editor.values()[key] == value for key, value in config.items())
    assert not editor.stellar_enable.isChecked()
    setup.cfg.set_values.assert_not_called()
    if nodes == 3:
        challenge.InfoBar.info.assert_called_once()
    card = save(setup, monkeypatch, editor)
    card.refresh.assert_called_once()
    setup.cfg.set_values.assert_called_once()
    assert setup.state[prefix + "_team_source"] == "manual"
    assert setup.state[prefix + "_timestamp"] == 0 and not setup.state[prefix + "_stellar_enable"]
    assert setup.state[prefix + "_level"] == [1, editor.highest_level - 1]
    if nodes == 2:
        assert setup.state[prefix + "_team3"] == [["DanHeng", -1]]


def test_cancel_and_short_rows(setup):
    editor = setup.make()
    config = {"purefiction_team1": [["Firefly", -1], ["RuanMei", 1]], "purefiction_team2": [["Kafka", 2]]}
    editor.apply_recommended_teams(config, 2)
    config["purefiction_team1"].pop()
    editor.apply_recommended_teams(config, 2)
    assert editor.values()["purefiction_team1"] == [["Firefly", -1]]
    editor.reject()
    setup.cfg.set_values.assert_not_called()


@pytest.mark.parametrize("case", ["unknown", "incomplete", "partial", "skip"])
def test_confirm_before_apply(qtbot, setup, case, monkeypatch):
    from pathlib import Path
    import os
    path = export_file(setup)
    data = json.loads(path.read_bytes())
    if case == "unknown":
        del data["account_claim"]
    elif case == "incomplete":
        data.update(complete=False, failed=["foo"])
    elif case == "skip":
        data["characters"].append({})
    path.write_text(json.dumps(data), encoding="utf-8")
    if case == "partial":
        os.utime(path, (1, 1))
        Path(paths.characters_path(partial=True)).write_text("{}", encoding="utf-8")
    dialog = open_builder(qtbot, setup.make())
    assert dialog.partial.isHidden() == (case != "partial")
    generate(qtbot, dialog)
    confirm = Mock(side_effect=[False, True])
    monkeypatch.setattr(dialog, "_confirm", confirm)
    dialog.accept()
    assert not dialog.closed and not dialog.editor.recommended
    dialog.accept()
    assert dialog.closed and confirm.call_count == 2
    setup.cfg.set_values.assert_not_called()


def test_demo_and_mismatch(qtbot, setup):
    dialog = open_builder(qtbot, setup.make(stellar=True))
    assert dialog.nodes.currentData() == 3 and dialog.preview.report.error
    assert not dialog.yesButton.isEnabled()
    generate(qtbot, dialog, demo=True)
    assert dialog.preview.demo and dialog.preview.config
    assert not dialog.yesButton.isEnabled()
    dialog.accept()
    assert not dialog.closed
    export_file(setup, account_claim=make_shared_state_claim("999999999", "cn"))
    generate(qtbot, dialog)
    assert dialog.preview.config and not dialog.yesButton.isEnabled()
    assert "其他账号" in dialog.notice.text()
    dialog.accept()
    assert not dialog.closed


@pytest.mark.parametrize("action", ["close", "repeat", "switch", "options"])
def test_stale_result_ignored(qtbot, setup, monkeypatch, action):
    export_file(setup)
    dialog = open_builder(qtbot, setup.make())
    pending = []
    monkeypatch.setattr(builder, "QThreadPool", SimpleNamespace(globalInstance=lambda: SimpleNamespace(start=pending.append)))
    dialog.generate()
    stale = pending[0]
    if action == "close":
        dialog.reject()
    elif action == "repeat":
        dialog.generate()
    elif action == "switch":
        setup.host.bindingChanged.emit()
    else:
        dialog.gender.setCurrentIndex(1)
    assert stale.request_id < dialog.request_id
    stale.run()
    qtbot.wait(20)
    assert dialog.preview is None and not dialog.yesButton.isEnabled()
    if action == "repeat":
        pending[-1].run()
        qtbot.waitUntil(dialog.yesButton.isEnabled)


@pytest.mark.parametrize("case", ["suspended", "readonly", "blocked", "running", "switch", "oserror", "runtime"])
def test_write_guard(qtbot, setup, monkeypatch, case):
    export_file(setup)
    editor = setup.make()
    dialog = open_builder(qtbot, editor)
    generate(qtbot, dialog)
    if case == "suspended":
        setup.cfg.writes_suspended = True
    elif case == "readonly":
        setup.cfg._readonly = True
    elif case == "blocked":
        setup.host.accountModel.binding_blocked.return_value = True
    elif case == "running":
        setup.host.runController.isTaskRunning.return_value = True
    elif case == "switch":
        setup.cfg.bound_account = "234567890"
    else:
        setup.cfg.set_values.side_effect = OSError("test") if case == "oserror" else RuntimeError("test")
    dialog.accept()
    if case not in ("oserror", "runtime"):
        assert not dialog.yesButton.isEnabled() and not dialog.closed
    card = save(setup, monkeypatch, editor)
    if case not in ("oserror", "runtime"):
        setup.cfg.set_values.assert_not_called()
    challenge.InfoBar.error.assert_called_once()
    card.refresh.assert_not_called()
    assert "purefiction_team1" not in setup.state


def test_export_refresh_and_file_change(qtbot, setup, monkeypatch):
    from tasks.base import tasks
    dialog = open_builder(qtbot, setup.make())
    monkeypatch.setattr(dialog, "_confirm", Mock(return_value=True))
    monkeypatch.setattr(tasks, "start_task", Mock())
    dialog.exportButton.click()
    tasks.start_task.assert_called_once_with("character_export")
    path = export_file(setup)
    setup.host.taskFinished.emit(0)
    qtbot.waitUntil(lambda: dialog.preview is not None)
    assert len(dialog.preview.report.entries) == 12
    generate(qtbot, dialog)
    path.unlink()
    dialog.accept()
    assert not dialog.closed and not dialog.yesButton.isEnabled()


def test_empty_third_and_legacy_level_preserved(setup, qtbot, monkeypatch):
    export_file(setup)
    setup.state.update(purefiction_team_source="manual", purefiction_team3=[], purefiction_level=[3], purefiction_timestamp=123)
    editor = challenge.ChallengeConfigDialog("test", "purefiction", 4, setup.host)
    qtbot.addWidget(editor)
    dialog = open_builder(qtbot, editor)
    generate(qtbot, dialog)
    dialog.accept()
    save(setup, monkeypatch, editor)
    assert setup.state["purefiction_team3"] == []
    assert setup.state["purefiction_level"] == [3]
    assert setup.state["purefiction_timestamp"] == 123


def test_changed_export_blocks_save(setup, qtbot, monkeypatch):
    path = export_file(setup)
    editor = setup.make()
    dialog = open_builder(qtbot, editor)
    generate(qtbot, dialog)
    dialog.accept()
    path.unlink()
    save(setup, monkeypatch, editor)
    setup.cfg.set_values.assert_not_called()
    challenge.InfoBar.error.assert_called_once()


def test_mainline_has_no_button(setup, monkeypatch):
    monkeypatch.setattr(edition, "SMART_TEAM", False)
    assert not hasattr(setup.make(), "builderButton")


def test_shortage_and_missing_avatar(setup, qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QLabel
    export_file(setup, characters=[dict(name="流萤", level=80)])
    dialog = open_builder(qtbot, setup.make())
    generate(qtbot, dialog)
    assert dialog.preview.message and not dialog.yesButton.isEnabled()
    export_file(setup)
    preview = builder._compute(dialog.mode, (frozenset(),) * 2, None, False)
    monkeypatch.setattr(paths, "resource_dir", lambda: tmp_path)
    dialog._ready(dialog.request_id, preview)
    assert dialog.yesButton.isEnabled()
    assert sum(label.text() == builder.tr("无头像") for label in dialog.findChildren(QLabel)) == 8


def test_modal_entry_and_scroll(setup, qtbot, monkeypatch):
    export_file(setup)
    editor = setup.make()
    setup.host.show()
    editor.show()
    seen = []

    def inspect(dialog):
        dialog.show()
        generate(qtbot, dialog)
        qtbot.wait(350)
        assert dialog.widget.height() <= editor.height()
        assert dialog._scroll.verticalScrollBar().maximum() > 0
        assert dialog._scroll.horizontalScrollBar().maximum() == 0
        assert dialog.yesButton.isVisible()
        seen.append(True)
        dialog.cancelButton.click()
        qtbot.waitUntil(lambda: dialog.closed)

    monkeypatch.setattr(builder.TeamBuilderDialog, "exec", inspect)
    editor.builderButton.click()
    assert seen and not editor.recommended
    setup.cfg.set_values.assert_not_called()


@pytest.mark.parametrize("login", [123456789, 987654321, None, OSError()])
def test_single_account(qtbot, setup, monkeypatch, login):
    from module.accounts import runtime
    from module.config import platform
    export_file(setup)
    setup.cfg.bound_account = None
    setup.state["game_path"] = "StarRail.exe"
    monkeypatch.setattr(platform, "get_control_backend", lambda _: "local")
    probe = Mock(return_value=login, side_effect=login if isinstance(login, OSError) else None)
    monkeypatch.setattr(runtime, "current_login", probe)
    editor = setup.make()
    dialog = open_builder(qtbot, editor)
    confirm = Mock(return_value=True)
    monkeypatch.setattr(dialog, "_confirm", confirm)
    probe.assert_called_with("StarRail.exe", strict=False)
    if login == 987654321:
        assert dialog.results.count() == 0
        assert not dialog.yesButton.isEnabled()
        dialog.accept()
        assert not editor.recommended
        confirm.assert_not_called()
        return
    assert dialog.preview.config and dialog.yesButton.isEnabled()
    dialog.accept()
    assert editor.recommended
    assert confirm.call_count == int(login != 123456789)
    probe.side_effect = None
    probe.return_value = 987654321
    save(setup, monkeypatch, editor)
    setup.cfg.set_values.assert_not_called()


def test_autogenerate_and_refresh(setup, qtbot):
    export_file(setup)
    dialog = open_builder(qtbot, setup.make())
    assert dialog.yesButton.isEnabled() and dialog.results.count() == 2
    dialog.refreshButton.click()
    qtbot.waitUntil(dialog.yesButton.isEnabled)


@pytest.mark.parametrize("outcome", ["success", "failure", "unchanged", "stop", "blocked", "switch"])
def test_scan_lifecycle(setup, qtbot, monkeypatch, outcome):
    from module.overview.run_log import LogEntry
    from tasks.base import tasks

    export_file(setup)
    dialog = open_builder(qtbot, setup.make())
    controller = setup.host.runController

    def start(command):
        if outcome == "blocked":
            controller.launchNotice.emit(None, "blocked")
            return
        controller.taskStarted.emit()
        controller.current_task = command
        controller.isTaskRunning.return_value = True

    monkeypatch.setattr(tasks, "start_task", Mock(side_effect=start))
    monkeypatch.setattr(dialog, "_confirm", Mock(return_value=False))
    dialog.exportButton.click()
    tasks.start_task.assert_not_called()
    dialog._confirm.return_value = True
    dialog.exportButton.click()
    if outcome == "blocked":
        assert dialog.exportButton.isEnabled() and not dialog.yesButton.isEnabled()
        return
    assert not dialog.scanLog.isHidden() and not dialog.stopButton.isHidden()
    controller.logAppended.emit([LogEntry("12:34:56", "info", "selected")])
    assert "selected" in dialog.scanLog.toPlainText()
    dialog.exportButton.click()
    tasks.start_task.assert_called_once_with("character_export")
    assert not dialog.yesButton.isEnabled()
    if outcome == "stop":
        dialog.stopButton.click()
        controller.stop.assert_called_once()
    if outcome == "switch":
        setup.host.bindingChanged.emit()
    if outcome != "unchanged":
        export_file(setup, exported_at="2026-12-23 10:00")
    controller.isTaskRunning.return_value = False
    controller.taskFinished.emit(int(outcome == "failure"))
    if outcome == "success":
        qtbot.waitUntil(dialog.yesButton.isEnabled)
        assert dialog.preview.report.exported_at == "2026-12-23 10:00"
    else:
        assert not dialog.yesButton.isEnabled() and dialog.preview is None
    assert dialog.stopButton.isHidden()
    setup.cfg.set_values.assert_not_called()


def test_first_open_requires_consent(qtbot, setup, monkeypatch):
    from PySide6.QtCore import QTimer
    from tasks.base import tasks

    editor = setup.make()
    setup.host.show()
    editor.show()
    dialog = builder.TeamBuilderDialog(editor)
    qtbot.addWidget(dialog)
    prompt = Mock(return_value=False)
    monkeypatch.setattr(dialog, "_confirm", prompt)
    monkeypatch.setattr(tasks, "start_task", Mock())
    guard = QTimer(dialog)
    guard.setSingleShot(True)
    guard.timeout.connect(dialog.reject)
    guard.start(5000)

    def decline(*_):
        QTimer.singleShot(0, dialog.reject)
        return False

    prompt.side_effect = decline
    dialog.exec()
    assert guard.isActive()
    guard.stop()
    prompt.assert_called_once()
    tasks.start_task.assert_not_called()


@pytest.mark.parametrize("stage", ["before_fill", "before_save", "during_confirmation"])
def test_single_account_identity_loss(setup, qtbot, monkeypatch, stage):
    from module.accounts import runtime
    from module.config import platform
    export_file(setup, complete=stage != "during_confirmation")
    setup.cfg.bound_account = None
    setup.state["game_path"] = "StarRail.exe"
    monkeypatch.setattr(platform, "get_control_backend", lambda _: "local")
    probe = Mock(return_value=123456789)
    monkeypatch.setattr(runtime, "current_login", probe)
    editor = setup.make()
    dialog = open_builder(qtbot, editor)
    assert dialog.yesButton.isEnabled()

    def confirm(*_):
        probe.return_value = None
        return True

    monkeypatch.setattr(dialog, "_confirm", confirm)
    if stage == "before_fill":
        probe.return_value = 999999999
    dialog.accept()
    if stage == "before_save":
        assert editor.recommended
        probe.return_value = None
        save(setup, monkeypatch, editor)
        challenge.InfoBar.error.assert_called_once()
    else:
        assert not editor.recommended
    setup.cfg.set_values.assert_not_called()


def test_verified_import_reuse_export_and_diagnostics(setup, qtbot, tmp_path, monkeypatch):
    from module.accounts import runtime
    from tasks.base import tasks
    from zipfile import ZipFile
    from pathlib import Path
    setup.state["game_path"] = "StarRail.exe"
    monkeypatch.setattr(runtime, "server_for_path", lambda _: "cn")
    manual = export_file(setup, exported_at="2026-01-01T00:00:00+00:00")
    data = json.loads(manual.read_bytes())
    data["characters"][0].update(warnings=["攻击力 数值未识别 private123456789"], path="毁灭")
    manual.write_text(json.dumps(data), encoding="utf-8")
    editor = setup.make()
    store = editor.roster_store()
    manual.rename(store.auto)
    dialog = open_builder(qtbot, editor)
    assert dialog.yesButton.isEnabled() and dialog.preview.report.warning_count == 1
    dest = tmp_path / "导出的角色.json"
    monkeypatch.setattr(builder.QFileDialog, "getSaveFileName", lambda *args: (str(dest), ""))
    dialog.saveButton.click()
    assert json.loads(dest.read_bytes()) == data
    dialog.diagnosticButton.click()
    archive, = (Path(paths.data_dir()) / "diagnostics").glob("*.zip")
    with ZipFile(archive) as bundle:
        assert bundle.namelist() == ["scan.json", "scan.log"]
        raw = bundle.read("scan.json").decode() + bundle.read("scan.log").decode()
        assert "攻击力" in raw and "123456789" not in raw and data["account_claim"] not in raw
    monkeypatch.setattr(builder.QFileDialog, "getOpenFileName", lambda *args: (str(dest), ""))
    monkeypatch.setattr(dialog, "_confirm", lambda *args: True)
    dialog.importButton.click()
    qtbot.waitUntil(lambda: dialog.preview is not None)
    assert json.loads(store.target.read_bytes()) == data
    monkeypatch.setattr(tasks, "start_task", Mock())
    dialog.repairButton.click()
    command = tasks.start_task.call_args.args[0]
    assert command["args"] == "character_export" and command["smart_scan"].startswith("repair-")


@pytest.mark.parametrize("reason", ["uid", "server", "unknown", "partial", "bad", "size", "switch"])
def test_import_rejects_invalid_or_changed_owner(reason, setup, qtbot, monkeypatch):
    from module.accounts import runtime
    setup.state["game_path"] = "StarRail.exe"
    monkeypatch.setattr(runtime, "server_for_path", lambda _: "cn")
    path = export_file(setup, exported_at="2026-01-01T00:00:00+00:00")
    data = json.loads(path.read_bytes())
    if reason == "uid":
        data["account_claim"] = make_shared_state_claim("999999999", "cn")
    elif reason == "server":
        data["account_claim"] = make_shared_state_claim(setup.cfg.bound_account, "global")
    elif reason == "unknown":
        del data["account_claim"]
    elif reason == "partial":
        data["complete"] = False
    elif reason == "bad":
        data["characters"].append({})
    path.write_bytes(b"x" * 8388609 if reason == "size" else json.dumps(data).encode())
    dialog = open_builder(qtbot, setup.make())
    store = dialog.editor.roster_store()
    monkeypatch.setattr(builder.QFileDialog, "getOpenFileName", lambda *args: (str(path), ""))
    def confirm(*args):
        if reason == "switch":
            setup.cfg.bound_account = "999999999"
        return True
    monkeypatch.setattr(dialog, "_confirm", confirm)
    dialog.importButton.click()
    assert not store.target.exists()


def test_switch_while_exporting_writes_nothing(setup, qtbot, monkeypatch, tmp_path):
    from module.accounts import runtime
    setup.state["game_path"] = "StarRail.exe"
    monkeypatch.setattr(runtime, "server_for_path", lambda _: "cn")
    export_file(setup, exported_at="2026-01-01T00:00:00+00:00")
    dialog = open_builder(qtbot, setup.make())
    dest = tmp_path / "cancelled.json"

    def choose(*args):
        setup.host.bindingChanged.emit()
        return str(dest), ""

    monkeypatch.setattr(builder.QFileDialog, "getSaveFileName", choose)
    dialog.saveButton.click()
    assert not dest.exists() and not dialog.yesButton.isEnabled()


def test_scope_change_blocks_saved_recommendation(qtbot, setup, monkeypatch):
    from module.accounts import runtime
    setup.state["game_path"] = "StarRail.exe"
    monkeypatch.setattr(runtime, "server_for_path", lambda _: "cn")
    export_file(setup)
    dialog = open_builder(qtbot, setup.make())
    dialog.accept()
    assert dialog.editor.recommended
    monkeypatch.setattr(runtime, "server_for_path", lambda _: "global")
    assert dialog.editor.save_problem()


def test_export_does_not_overwrite_file_or_use_stale_preview(setup, qtbot, tmp_path, monkeypatch):
    from module.accounts import runtime
    setup.state["game_path"] = "StarRail.exe"
    monkeypatch.setattr(runtime, "server_for_path", lambda _: "cn")
    manual = export_file(setup)
    dialog = open_builder(qtbot, setup.make())
    destination = tmp_path / "existing.json"
    destination.write_bytes(b"original")
    monkeypatch.setattr(builder.QFileDialog, "getSaveFileName", lambda *args: (str(destination), ""))
    dialog.saveButton.click()
    assert destination.read_bytes() == b"original" and "已存在" in dialog.notice.text()
    manual.write_bytes(manual.read_bytes() + b" ")
    dialog.diagnosticButton.click()
    assert "刷新" in dialog.notice.text() and dialog.openFolderButton.isHidden()


@pytest.mark.parametrize("button,prefix", [("exportButton", "scan-"), ("fullButton", "full-")])
def test_scan_modes_are_account_bound(setup, qtbot, monkeypatch, button, prefix):
    from module.accounts import runtime
    from tasks.base import tasks
    setup.state["game_path"] = "StarRail.exe"
    monkeypatch.setattr(runtime, "server_for_path", lambda _: "cn")
    export_file(setup)
    dialog = open_builder(qtbot, setup.make())
    monkeypatch.setattr(dialog, "_confirm", lambda *a: True)
    monkeypatch.setattr(tasks, "start_task", Mock())
    getattr(dialog, button).click()
    assert tasks.start_task.call_args.args[0]["smart_scan"].startswith(prefix)


def test_finished_partial_smart_scan_generates_preview(setup, qtbot, monkeypatch):
    from module.accounts import runtime
    from tasks.base import tasks
    setup.state["game_path"] = "StarRail.exe"
    monkeypatch.setattr(runtime, "server_for_path", lambda _: "cn")
    manual = export_file(setup)
    editor = setup.make()
    dialog = open_builder(qtbot, editor)
    store = editor.roster_store()
    controller = setup.host.runController
    monkeypatch.setattr(dialog, "_confirm", lambda *a: True)
    controller.current_task = "character_export"
    monkeypatch.setattr(tasks, "start_task", lambda _: controller.taskStarted.emit())
    dialog.exportButton.click()
    assert dialog._scanning
    data = json.loads(manual.read_bytes())
    data.update(complete=False, walk_complete=False, scan_mode="smart")
    store.publish(data, store.revision())
    controller.taskFinished.emit(0)
    qtbot.waitUntil(lambda: "部分可用" in dialog.summary.text(), timeout=2500)
    assert dialog.results.count() == 2 and dialog.yesButton.isEnabled()


@pytest.mark.parametrize("confirm", [True, False])
@pytest.mark.parametrize("prefix", ["forgottenhall", "purefiction", "apocalyptic"])
def test_single_floor_requires_confirmation_and_account(setup, qtbot, monkeypatch, confirm, prefix):
    from module.accounts import runtime
    from tasks.base import tasks
    setup.state["game_path"] = "StarRail.exe"
    monkeypatch.setattr(runtime, "server_for_path", lambda _: "cn")
    export_file(setup)
    dialog = open_builder(qtbot, setup.make(prefix))
    assert dialog.floorBox.count() == (11 if prefix == "forgottenhall" else 4)
    assert dialog.floorBox.currentData() == (10 if prefix == "forgottenhall" else 1)
    dialog.floorBox.setCurrentIndex(2)
    monkeypatch.setattr(dialog, "_confirm", lambda *a: confirm)
    monkeypatch.setattr(tasks, "start_task", Mock())
    dialog.practiceButton.click()
    if not confirm:
        tasks.start_task.assert_not_called()
        return
    command = tasks.start_task.call_args.args[0]
    assert command["args"] == prefix
    floor, token = command["smart_practice"]
    assert floor == "3" and token.startswith("scan-")


@pytest.mark.parametrize("prefix", ["forgottenhall", "purefiction", "apocalyptic"])
def test_auto_source_saved_without_replacing_manual_teams(setup, monkeypatch, prefix):
    setup.state[prefix + "_team_source"] = "manual"
    setup.state[prefix + "_team1"] = [["Firefly", -1]]
    editor = setup.make(prefix)
    assert not editor.source.isChecked()
    editor.source.setChecked(True)
    assert editor.validate_inputs()
    save(setup, monkeypatch, editor)
    values = setup.cfg.set_values.call_args.args[0]
    assert values[prefix + "_team_source"] == "auto" and values[prefix + "_timestamp"] == 0
    assert not any(prefix + "_team" + str(i) in values for i in (1, 2, 3))
    assert setup.state[prefix + "_team1"] == [["Firefly", -1]]


def test_two_digit_levels_fit_with_builder(setup, qtbot):
    setup.host.show()
    editor = setup.make("forgottenhall")
    editor.show()
    qtbot.waitUntil(editor.isVisible)
    for box in (editor.first_level, editor.last_level):
        box.setValue(12)
        field = box.lineEdit()
        assert field.text() == "12"
        assert field.width() >= field.fontMetrics().horizontalAdvance("12") + 8
        assert box.geometry().bottom() < editor.builderButton.geometry().top()


@pytest.mark.parametrize("button", ["exportButton", "fullButton", "practiceButton"])
def test_bound_server_uses_account_client(setup, monkeypatch, qtbot, button):
    from tasks.base import tasks
    from module.accounts import layers, runtime
    from module.team_builder.rosters import scan_token, RosterStore
    setup.state["game_path"] = "shared-cn"
    uid = setup.cfg.bound_account
    row = dict(uid=uid, game_path="global-old", server="global", plan="shared", refresh_hour=None)
    state = dict(detected_game_path=dict(base="global-old", path="global-new"))
    store = SimpleNamespace(read=lambda uid, name: state if name == "state.yaml" else {})
    resolve = lambda p: "global" if p == "global-new" else "cn"
    monkeypatch.setattr(runtime, "server_for_path", resolve)
    monkeypatch.setattr(layers, "server_for_path", resolve)
    setup.cfg._account_layer = layers.AccountLayer(store, row, False, {})
    editor = setup.make()
    gui = editor.roster_store()
    task = layers.AccountLayer(store, row, True, {})
    task.rebuild(setup.state)
    expected = RosterStore(uid, resolve(task.values["game_path"]))
    assert gui.server == expected.server == "global"
    for server, owner in (("global", "matched"), ("cn", "mismatch")):
        assert editor.ownership(SimpleNamespace(account_claim=layers.make_shared_state_claim(uid, server))) == owner
    export_file(setup, account_claim=layers.make_shared_state_claim(uid, "global"))
    dialog = open_builder(qtbot, editor)
    assert dialog.preview.config
    monkeypatch.setattr(dialog, "_confirm", lambda *a: True)
    monkeypatch.setattr(tasks, "start_task", Mock())
    getattr(dialog, button).click()
    command = tasks.start_task.call_args.args[0]
    token = command["smart_practice"][1] if button == "practiceButton" else command["smart_scan"]
    assert token == scan_token(expected, expected.revision(), False, full=button == "fullButton")

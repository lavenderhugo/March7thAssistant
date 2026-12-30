"""Exercise real preview workers and editors without a game or account."""
import json
from threading import Event, get_ident
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QWidget

from app import challenge_config_dialog as challenge
from app import team_builder_dialog as ui
from module.localization import get_character_names, tr
from module.team_builder import Element, Mode, load_catalog

KEYS = "Blade Asta Pela Gallagher Himeko Herta Tingyun Bailu Firefly Fugue RuanMei Lingsha".split()


@pytest.fixture
def export(tmp_path, monkeypatch):
    path = tmp_path / "characters.json"
    catalog = load_catalog()
    rows = [dict(name=catalog.characters[key].name, level=80, relics=[],
                 skills=[dict(level=9, max_level=10)], light_cone={"name": "测试光锥"})
            for key in KEYS]
    path.write_text(json.dumps(dict(schema_version=1, characters=rows)), encoding="utf-8")
    monkeypatch.setattr(ui.paths, "characters_path", lambda: path)
    return path


@pytest.fixture
def preview(qtbot, export):
    def open_dialog(prefix="purefiction", count=2):
        dialog = ui.TeamBuilderDialog(prefix, level=4, team_count=count)
        qtbot.addWidget(dialog)
        dialog.show()
        return dialog

    return open_dialog


@pytest.mark.parametrize("prefix,count,mode", [("memoryofchaos", 2, Mode.MOC), ("purefiction", 3, Mode.PF),
                                               ("apocalyptic", 2, Mode.AS)])
def test_localized_preview(preview, qtbot, prefix, count, mode):
    dialog = preview(prefix, count)
    assert dialog.mode == mode and len(dialog.weaknesses) == count
    qtbot.waitUntil(dialog.apply_button.isEnabled)
    output = dialog.output.toPlainText()
    names = get_character_names()
    plan, export = dialog._future.result()
    assert len(export.entries) == len(KEYS) and not export.skipped
    assert export.complete is True and export.failed_count == 0
    assert len(plan.teams) == count
    for team in plan.teams:
        assert len(team.members) == 4
        assert " · ".join(names[m.id] for m in team.members) in output
        sp, = (r for r in team.reasons if r.code == "sp")
        assert tr("战技点净变化 {delta}，评分 {value}/100").format(
            delta=sp.params["delta"], value=f"{sp.value:g}") in output
        member = team.members[0]
        assert tr("{character}的练度").format(character=names[member.id]) in output
    assert not dialog.teams
    dialog.apply_button.click()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.teams == tuple(tuple(m.id for m in t.members) for t in plan.teams)


@pytest.fixture
def blocked_worker(monkeypatch):
    started, release = Event(), Event()
    calls = []
    original = ui._plan

    def run(path, encounters, existing_avatar_ids):
        calls.append((get_ident(), encounters[0].weaknesses))
        started.set()
        if not release.wait(5):
            raise TimeoutError("worker was never released")
        return original(path, encounters, existing_avatar_ids)

    monkeypatch.setattr(ui, "_plan", run)
    try:
        yield started, release, calls
    finally:
        release.set()


def test_only_latest_weaknesses_apply(preview, qtbot, blocked_worker, export):
    started, release, calls = blocked_worker
    dialog = preview()
    qtbot.waitUntil(started.is_set)
    first = dialog._future
    row = dialog.weaknesses[0]
    row[Element.Fire].click()
    intermediate = dialog._future
    row[Element.Wind].click()
    row[Element.Fire].click()
    assert intermediate.cancelled() and not dialog.apply_button.isEnabled()
    release.set()
    qtbot.waitUntil(dialog.apply_button.isEnabled)
    assert first.done() and all(thread != get_ident() for thread, _ in calls)
    assert [weak for _, weak in calls] == [set(), {Element.Wind}]
    latest = dialog._future.result()[0]
    assert dialog._preview == tuple(tuple(m.id for m in t.members) for t in latest.teams)
    # A queued poll for the previous file must not restore a now-invalid preview.
    previous = dialog._request_id
    export.unlink()
    dialog.weaknesses[1][Element.Ice].click()
    dialog._poll(previous)
    assert dialog.output.toPlainText() == tr("未找到角色文件，请选择已导出的 JSON 文件。")
    assert not dialog._preview and not dialog.apply_button.isEnabled()


def test_close_cancels_queue_and_ignores_late_result(preview, qtbot, blocked_worker):
    started, release, calls = blocked_worker
    dialog = preview()
    qtbot.waitUntil(started.is_set)
    running = dialog._future
    previous = dialog._request_id
    dialog.weaknesses[0][Element.Fire].click()
    pending = dialog._future
    dialog.close()
    assert pending.cancelled() and not dialog.isVisible()
    release.set()
    qtbot.waitUntil(running.done)
    assert running.result()[0].teams and len(calls) == 1
    dialog._poll(previous)
    assert not dialog.teams and not dialog._preview and not dialog.apply_button.isEnabled()


@pytest.mark.parametrize("content,message", [
    (None, "未找到角色文件，请选择已导出的 JSON 文件。"),
    ("{", "读取失败，请选择有效的角色导出文件（最大 8 MiB）。"),
    ("", "读取失败，请选择有效的角色导出文件（最大 8 MiB）。"),
    ('{"schema_version":1,"characters":[]}', "无法组成完整队伍，请检查角色数量、输出位和生存位。"),
])
def test_invalid_input(preview, export, qtbot, content, message):
    if content is None:
        export.unlink()
    else:
        export.write_text(content, encoding="utf-8")
    dialog = preview()
    qtbot.waitUntil(lambda: tr(message) in dialog.output.toPlainText())
    assert not dialog.apply_button.isEnabled() and not dialog.teams and not dialog._preview


@pytest.mark.parametrize("status,failed_count", [
    ({"complete": False}, 0),
    ({"complete": True, "failed": [{"name": "开拓者", "path": "同谐"}]}, 1),
])
def test_incomplete_export_warning(preview, export, qtbot, status, failed_count):
    data = json.loads(export.read_text(encoding="utf-8"))
    export.write_text(json.dumps(data | status), encoding="utf-8")
    dialog = preview()
    qtbot.waitUntil(dialog.apply_button.isEnabled)
    warning = tr("角色导出不完整（读取失败 {failed_count} 条）。可重新导出，或继续使用当前角色。")
    assert warning.format(failed_count=failed_count) in dialog.output.toPlainText()


def test_unresolved_trailblazer_warning(preview, export, qtbot):
    data = json.loads(export.read_text(encoding="utf-8"))
    data["characters"].append(dict(name="自定义昵称", level=80, path="同谐", is_trailblazer=True))
    export.write_text(json.dumps(data), encoding="utf-8")
    dialog = preview()
    qtbot.waitUntil(dialog.apply_button.isEnabled)
    assert tr("无法确定开拓者性别，已跳过该角色。请先在当前配置中选择对应的开拓者头像。") in dialog.output.toPlainText()


@pytest.fixture
def editor(qtbot, monkeypatch, export):
    data = {"purefiction_level": [3, 4], "purefiction_stellar_enable": False}
    for index in range(3):
        data[f"purefiction_team{index + 1}"] = [
            [key, technique] for key, technique in zip(KEYS[index * 4:index * 4 + 4], (-1, 2, 0, 1))]
    config = Mock()
    config.get_value.side_effect = data.get
    monkeypatch.setattr(challenge, "cfg", config)
    parent = QWidget()
    parent.resize(952, 635)
    qtbot.addWidget(parent)
    dialog = challenge.ChallengeConfigDialog("test", "purefiction", 4, parent)
    qtbot.addWidget(dialog)
    return parent, dialog, config


def apply_preview(dialog, accept):
    selected = []

    # Drive the actual modal event loop. Always reject on timeout, even on CI.
    def respond():
        child = dialog.findChild(ui.TeamBuilderDialog)
        if child is not None and child.apply_button.isEnabled():
            selected.extend(child._preview)
            timer.stop()
            if accept:
                child.apply_button.click()
            else:
                child.reject()

    timer = QTimer(dialog)
    timer.timeout.connect(respond)
    timer.start(20)
    timeout = QTimer(dialog)
    timeout.setSingleShot(True)
    timeout.timeout.connect(lambda: dialog.findChild(ui.TeamBuilderDialog).reject())
    timeout.start(5000)
    try:
        dialog.builder_button.click()
    finally:
        timer.stop()
        timeout.stop()
    return selected


@pytest.mark.parametrize("accept,count", [(False, 2), (True, 2), (True, 3)])
def test_manual_editor_round_trip(editor, accept, count):
    parent, dialog, config = editor
    dialog.stellar_enable.setChecked(count == 3)
    before = dialog.values()
    selected = apply_preview(dialog, accept)
    assert len(selected) == count
    expected = before.copy()
    if accept:
        for index, team in enumerate(selected, 1):
            key = f"purefiction_team{index}"
            expected[key] = [[member, slot[1]] for member, slot in zip(team, before[key], strict=True)]
        assert expected != before
        assert dialog.validate_inputs()
    assert dialog.values() == expected
    config.set_values.assert_not_called()


@pytest.mark.parametrize("skin_in_export", [True, False])
def test_fill_preserves_trailblazer_and_skin(editor, export, skin_in_export):
    _, dialog, config = editor
    names = get_character_names()
    dialog.team_rows[0][1][0].setCurrentText(names["CaelumImaginary"])
    if not skin_in_export:
        dialog.team_rows[2][0][0].setCurrentText(names["FireflySpringMissive"])
    data = json.loads(export.read_text(encoding="utf-8"))
    rows = data["characters"][:8]
    rows[0]["name"] = "流萤「春日手信」" if skin_in_export else "流萤"
    rows[1].update(name="自定义昵称", path="同谐", is_trailblazer=True)
    export.write_text(json.dumps(data | {"characters": rows}), encoding="utf-8")

    assert len(apply_preview(dialog, True)) == 2
    values = dialog.values()
    filled = {key for team in ("purefiction_team1", "purefiction_team2") for key, _ in values[team]}
    assert {"CaelumImaginary", "FireflySpringMissive"} <= filled
    assert filled.isdisjoint({"StelleImaginary", "Firefly"})
    config.set_values.assert_not_called()


def test_preset_mode_disables_preview(editor):
    parent, dialog, config = editor
    assert dialog.builder_button.isEnabled()
    dialog.team_mode.setCurrentIndex(dialog.team_mode.findData(True))
    assert dialog.is_preset_mode() and not dialog.builder_button.isEnabled()
    dialog.team_mode.setCurrentIndex(dialog.team_mode.findData(False))
    assert dialog.builder_button.isEnabled()


def test_auto_preserves_manual_drafts(editor, qtbot):
    parent, dialog, config = editor
    assert not dialog.auto_team.isChecked()
    before = dialog.values()
    for rows in dialog.team_rows:
        for character, _ in rows:
            character.setCurrentText("")
    dialog.auto_team.setChecked(True)
    assert not dialog.builder_button.isEnabled()
    with qtbot.waitSignal(dialog.accepted, timeout=2000):
        dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    changes = dialog.values()
    assert changes["purefiction_team_source"] == "auto"
    for i in range(1, 4):
        key = f"purefiction_team{i}"
        assert key not in changes and before[key]

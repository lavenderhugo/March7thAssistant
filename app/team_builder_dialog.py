"""逐光捡金离线配队预览。仅返回角色 ID，不写配置。"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QDialog, QFileDialog, QGridLayout, QHBoxLayout, QVBoxLayout
from qfluentwidgets import BodyLabel, CheckBox, PrimaryPushButton, PushButton, TextEdit

from module.localization import get_character_names, tr
from module.team_builder import (
    Element, EncounterConfig, Mode, Reason, TeamBuilderService, TeamRequest,
)
from module.team_builder.adapter import load_roster_export
from utils import paths


def _plan(path, encounters, existing_avatar_ids):
    service = TeamBuilderService()
    export = load_roster_export(path, service.catalog, existing_avatar_ids=existing_avatar_ids)
    plan = service.plan(TeamRequest(export.entries, encounters))
    return plan, export


def _reason_templates():
    return {
        "sp": tr("战技点净变化 {delta}，评分 {value}/100"),
        "investment": tr("{character}的练度"),
        "weakness": tr("{character}的弱点匹配度"),
        "wave_clear": tr("{character}擅长清理群怪"),
        "turns": tr("{character}有行动优势"),
        "toughness": tr("{character}擅长削韧"),
        "empty_cone": tr("{character}未装备光锥"),
        "fragile": tr("{character}生存能力偏低"),
        "wrong_path": tr("{character}的光锥命途不符"),
        "mechanic": tr("{character}适合应对「{keyword}」"),
        "partners": tr("{character}有合适的队友"),
        "other_path_count": tr("{character}的命途队友需求（{actual}/{required}）"),
        "tag_count": tr("{character}的队伍特性需求（{actual}/{required}）"),
        "synergy": tr("队员能力互补"),
        "passive": tr("{character}的光锥效果适配队伍"),
        "weakness_implant": tr("可植入弱点"),
        "dual_dps": tr("缺少多输出位辅助"),
        "no_sustain": tr("缺少生存位"),
    }


def _reason_text(reason: Reason, names, templates):
    params = dict(reason.params)
    if "character" in params:
        params["character"] = names[params["character"]]
    text = templates[reason.code].format(**params, value=f"{reason.value:g}")
    return text if reason.code == "sp" else f"{text} ({reason.value:+.2f})"


class TeamBuilderDialog(QDialog):
    def __init__(self, prefix, parent=None, *, level=0, team_count=2, existing_avatar_ids=()):
        super().__init__(parent)
        self.mode = {
            "forgottenhall": Mode.MOC, "memoryofchaos": Mode.MOC,
            "purefiction": Mode.PF, "apocalyptic": Mode.AS,
        }[prefix]
        self.level = level
        self._existing_avatar_ids = tuple(existing_avatar_ids)
        self.teams = ()
        self._preview = ()
        self._request_id = 0
        self._pool = ThreadPoolExecutor(max_workers=1)
        self._future = None
        self.finished.connect(self._stop)

        title = {Mode.MOC: tr("混沌回忆"), Mode.PF: tr("虚构叙事"), Mode.AS: tr("末日幻影")}
        self.setWindowTitle(f"{tr('智能配队')} · {title[self.mode]}")
        layout = QVBoxLayout(self)
        files = QHBoxLayout()
        pick = PushButton(tr("选择角色文件"), self)
        pick.clicked.connect(self._pick)
        files.addWidget(pick)
        self.file_label = BodyLabel(self)
        self.file_label.setTextFormat(Qt.TextFormat.PlainText)
        self.file_label.setMinimumWidth(0)
        files.addWidget(self.file_label, 1)
        layout.addLayout(files)

        layout.addWidget(BodyLabel(tr("敌方弱点（可多选，未知可留空）"), self))
        grid = QGridLayout()
        self.weaknesses = []
        elements = {
            Element.Physical: tr("物理"), Element.Fire: tr("火"), Element.Ice: tr("冰"),
            Element.Lightning: tr("雷"), Element.Wind: tr("风"),
            Element.Quantum: tr("量子"), Element.Imaginary: tr("虚数"),
        }
        for index in range(team_count):
            grid.addWidget(BodyLabel(tr("队伍{index}").format(index=index + 1), self), index, 0)
            row = {}
            for column, (element, label) in enumerate(elements.items(), 1):
                box = CheckBox(label, self)
                box.toggled.connect(self._refresh)
                row[element] = box
                grid.addWidget(box, index, column)
            self.weaknesses.append(row)
        layout.addLayout(grid)
        self.output = TextEdit(self)
        self.output.setReadOnly(True)
        layout.addWidget(self.output, 1)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = PushButton(tr("取消"), self)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.apply_button = PrimaryPushButton(tr("填入当前配置"), self)
        self.apply_button.clicked.connect(self._apply)
        buttons.addWidget(self.apply_button)
        layout.addLayout(buttons)
        self.resize(720, 510)
        self.path = Path(paths.characters_path())
        self._refresh()

    def _pick(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("选择角色文件"), str(self.path.parent), "JSON (*.json)")
        if path:
            self.path = Path(path)
            self._refresh()

    def _refresh(self):
        self._request_id += 1
        self._preview = ()
        self.apply_button.setEnabled(False)
        if self._future:
            self._future.cancel()
        self.file_label.setText(self.file_label.fontMetrics().elidedText(
            self.path.name, Qt.TextElideMode.ElideMiddle, 420))
        self.file_label.setToolTip(str(self.path))
        if not self.path.is_file():
            self.output.setPlainText(tr("未找到角色文件，请选择已导出的 JSON 文件。"))
            return
        encounters = tuple(
            EncounterConfig(self.mode, frozenset(e for e, box in row.items() if box.isChecked()), level=self.level)
            for row in self.weaknesses
        )
        self.output.setPlainText(tr("正在计算推荐队伍…"))
        self._future = self._pool.submit(_plan, self.path, encounters, self._existing_avatar_ids)
        self._poll(self._request_id)

    def _poll(self, request_id):
        if request_id != self._request_id:
            return
        if not self._future.done():
            QTimer.singleShot(50, self, lambda: self._poll(request_id))
            return
        try:
            plan, export = self._future.result()
        except (OSError, ValueError, RecursionError):
            self.output.setPlainText(tr("读取失败，请选择有效的角色导出文件（最大 8 MiB）。"))
            return
        except Exception:
            self.output.setPlainText(tr("配队计算失败，请检查角色文件后重试。"))
            return

        lines = [tr("可用角色 {count}，跳过无效、重复或不支持的记录 {skipped} 条。").format(
            count=len(export.entries), skipped=len(export.skipped))]
        if not export.complete or export.failed_count:
            lines.append(tr("角色导出不完整（读取失败 {failed_count} 条）。可重新导出，或继续使用当前角色。").format(
                failed_count=export.failed_count))
        if export.unresolved_trailblazer:
            lines.append(tr("无法确定开拓者性别，已跳过该角色。请先在当前配置中选择对应的开拓者头像。"))
        if plan.error:
            lines.append(tr("无法组成完整队伍，请检查角色数量、输出位和生存位。"))
        else:
            names = get_character_names()
            templates = _reason_templates()
            details = []
            for index, team in enumerate(plan.teams, 1):
                label = tr("队伍{index}").format(index=index)
                members = " · ".join(names[m.avatar_id or m.id] for m in team.members)
                lines.append(f"{label}   {team.score:g}/100   {members}")
                details.append(f"\n{label}")
                details.extend("  • " + _reason_text(r, names, templates)
                               for r in team.reasons if r.value or r.code == "sp")
            lines.extend(details)
            self._preview = tuple(tuple(m.avatar_id or m.id for m in team.members) for team in plan.teams)
        self.output.setPlainText("\n".join(lines))
        self.apply_button.setEnabled(bool(self._preview))

    def _apply(self):
        if self._preview:
            self.teams = self._preview
            self.accept()

    def _stop(self):
        self._request_id += 1
        self._pool.shutdown(wait=False, cancel_futures=True)

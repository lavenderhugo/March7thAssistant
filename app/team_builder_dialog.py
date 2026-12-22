"""SmartTeam 的挑战配队预览。只有原挑战窗口可以保存配置。"""
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (BodyLabel, CaptionLabel, CardWidget, CheckBox, ComboBox, MessageBox,
                            PrimaryPushButton, PushButton, StrongBodyLabel, TransparentPushButton)

from app.common.scroll_dialog import SplitFadeDialogMixin, available_host_size, build_scroll_area
from module.localization import tr
from module.search.setting_text import technique_labels
from module.team_builder import (DisjointTeamSolver, Element, EncounterConfig, Mode, MultiNodeRecommendation,
                                 RosterEntry, RosterReport, challenge_config, load_catalog, load_roster_report)
from module.team_builder.adapter import PREFIX
from utils import paths


def roster_revision():
    stamps = []
    for partial in (False, True):
        path = Path(paths.characters_path(partial=partial))
        try:
            stat = path.stat()
            stamps.append((path, stat.st_ino, stat.st_size, stat.st_mtime_ns))
        except FileNotFoundError:
            stamps.append(None)
        except OSError:
            return None
    return tuple(stamps)


@dataclass
class Preview:
    report: RosterReport
    revision: tuple | None
    demo: bool = False
    result: MultiNodeRecommendation | None = None
    config: dict | None = None
    message: str = ""


def _compute(mode, weaknesses, gender, demo):
    revision = roster_revision()
    catalog = load_catalog(require_portraits=False)
    if not catalog:
        return Preview(RosterReport(error=tr("角色资料加载失败，请检查安装文件。")), revision)
    report = load_roster_report(paths.characters_path(), catalog, gender=gender,
                                partial_path=paths.characters_path(partial=True))
    preview = Preview(report, revision, demo)
    if not weaknesses or (not demo and report.error):
        return preview
    entries = [RosterEntry(spec) for spec in catalog.specs.values()] if demo else report.entries
    solver = DisjointTeamSolver()
    results = solver.solve_nodes(entries, [EncounterConfig(mode, row) for row in weaknesses])
    if not results:
        preview.message = tr(solver.diagnostic)
    else:
        preview.result = results[0]
        preview.config = challenge_config(results[0], mode, catalog)
        if not preview.config:
            preview.message = tr("推荐结果校验失败，请刷新后重试。")
    return preview


class _Signals(QObject):
    ready = Signal(int, object)


class _Work(QRunnable):
    def __init__(self, request_id, mode, weaknesses, gender, demo):
        super().__init__()
        self.request_id = request_id
        self.args = mode, weaknesses, gender, demo
        self.signals = _Signals()

    def run(self):
        try:
            preview = _compute(*self.args)
        except Exception:
            preview = Preview(RosterReport(error=tr("配队计算失败，请检查角色文件后重试。")), None)
        self.signals.ready.emit(self.request_id, preview)


def _label(text, parent, kind=BodyLabel):
    label = kind(parent)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setText(text)
    return label


class TeamBuilderDialog(SplitFadeDialogMixin, MessageBox):
    def __init__(self, editor):
        self.mode = next(mode for mode in Mode if PREFIX[mode] == editor.prefix)
        names = {Mode.MOC: tr("混沌回忆"), Mode.PF: tr("虚构叙事"), Mode.AS: tr("末日幻影")}
        super().__init__(tr("智能配队 · {mode}").format(mode=names[self.mode]), "", editor)
        self.editor = editor
        self.request_id = 0
        self.preview = None
        self.closed = False
        self.yesButton.setText(tr("填入配置"))
        self.cancelButton.setText(tr("取消"))
        self.contentLabel.hide()
        self.textLayout.removeWidget(self.contentLabel)

        body = QWidget(self)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(10)
        header = QHBoxLayout()
        self.summary = _label("", body)
        header.addWidget(self.summary, 1)
        self.exportButton = PushButton(tr("导出角色"), body)
        self.refreshButton = PushButton(tr("刷新"), body)
        header.addWidget(self.exportButton)
        header.addWidget(self.refreshButton)
        layout.addLayout(header)
        self.partial = _label(tr("上次导出中断，当前仍展示旧导出，建议重新导出"), body)
        self.partial.hide()
        layout.addWidget(self.partial)

        options = QHBoxLayout()
        self.nodes = ComboBox(body)
        self.nodes.addItem(tr("2 队（常规）"), userData=2)
        self.nodes.addItem(tr("3 队（星启）"), userData=3)
        self.nodes.setCurrentIndex(int(editor.stellar_enable.isChecked()))
        self.gender = ComboBox(body)
        self.gender.addItem(tr("自动（按导出昵称）"), userData=None)
        self.gender.addItem(tr("星（Stelle）"), userData="Stelle")
        self.gender.addItem(tr("穹（Caelum）"), userData="Caelum")
        options.addWidget(self.nodes)
        options.addStretch()
        options.addWidget(BodyLabel(tr("开拓者"), body))
        options.addWidget(self.gender)
        layout.addLayout(options)
        layout.addWidget(StrongBodyLabel(tr("敌人弱点（可选，留空不限）"), body))
        self.rows = []
        self.weaknesses = []
        for index in range(3):
            row = QWidget(body)
            chips = QHBoxLayout(row)
            chips.setContentsMargins(0, 0, 0, 0)
            chips.addWidget(BodyLabel(tr("第 {n} 队").format(n=index + 1), row))
            checks = {}
            for element, name in zip(Element, (tr("物理"), tr("火"), tr("冰"), tr("雷"), tr("风"), tr("量子"), tr("虚数"))):
                check = CheckBox(name, row)
                check.toggled.connect(self._options_changed)
                chips.addWidget(check)
                checks[element] = check
            layout.addWidget(row)
            self.weaknesses.append(checks)
            self.rows.append(row)
        self.rows[2].setVisible(self.nodes.currentData() == 3)
        actions = QHBoxLayout()
        self.generateButton = PrimaryPushButton(tr("生成推荐"), body)
        self.demoButton = TransparentPushButton(tr("试用演示卡池（仅预览）"), body)
        actions.addWidget(self.generateButton)
        actions.addWidget(self.demoButton)
        actions.addStretch()
        layout.addLayout(actions)
        self.results = QVBoxLayout()
        layout.addLayout(self.results)
        layout.addStretch()
        width, height = available_host_size(editor)
        self._scroll = build_scroll_area(body, width, height, chrome_height=250)
        self._scroll.setMinimumSize(min(max(630, self._scroll.minimumWidth()), width - 100),
                                    max(140, min(530, height - 270)))
        self.textLayout.addWidget(self._scroll)
        self.notice = _label("", self.widget)
        self.textLayout.addWidget(self.notice)
        self.textLayout.addWidget(_label(tr("评分基于等级、行迹、星魂、协同与弱点，未模拟遗器词条与具体光锥效果；开拓者与三月七仅包含导出时游戏内当前命途。"), self.widget, CaptionLabel))
        self.widget.setFixedWidth(self._scroll.minimumWidth() + 48)
        self.widget.setFixedHeight(min(height - 12, self._scroll.minimumHeight() + 270))

        self.generateButton.clicked.connect(self.generate)
        self.demoButton.clicked.connect(self._demo)
        self.refreshButton.clicked.connect(self.refresh)
        self.exportButton.clicked.connect(self.export)
        self.nodes.currentIndexChanged.connect(self._options_changed)
        self.gender.currentIndexChanged.connect(self._options_changed)
        host = editor.host
        controller = getattr(host, "runController", None)
        model = getattr(host, "accountModel", None)
        for source, name, callback in ((controller, "taskFinished", self.refresh),
                                       (controller, "taskStarted", self._task_started),
                                       (model, "bindingChanged", self._binding_changed)):
            signal = getattr(source, name, None)
            if signal is not None:
                signal.connect(callback)
        self.refresh()

    def done(self, code):
        self.closed = True
        self.request_id += 1
        super().done(code)

    def _invalidate(self, message):
        self.request_id += 1
        self.preview = None
        self.yesButton.setEnabled(False)
        self.notice.setText(message)
        while self.results.count():
            widget = self.results.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()

    def _options_changed(self):
        self.rows[2].setVisible(self.nodes.currentData() == 3)
        self._invalidate(tr("选项已变化，请重新生成推荐。"))

    def _task_started(self):
        if not self.closed:
            self._invalidate(tr("任务运行中，结束后将刷新角色。可取消返回日志页查看进度。"))

    def _binding_changed(self):
        if not self.closed:
            self._invalidate(tr("账号已切换，请重新打开挑战配置。"))
            self.summary.clear()
            self.partial.hide()

    def refresh(self):
        self._request(False, False)

    def generate(self):
        self._request(True, False)

    def _demo(self):
        self._request(True, True)

    def _request(self, solve, demo):
        if self.closed:
            return
        self._invalidate(tr("正在计算推荐…") if solve else tr("正在读取角色…"))
        rows = self.weaknesses[:self.nodes.currentData()] if solve else []
        weaknesses = tuple(frozenset(key for key, box in row.items() if box.isChecked()) for row in rows)
        work = _Work(self.request_id, self.mode, weaknesses, self.gender.currentData(), demo)
        work.signals.ready.connect(self._ready, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(work)

    @Slot(int, object)
    def _ready(self, request_id, preview):
        if self.closed or request_id != self.request_id:
            return
        self.preview = preview
        report = preview.report
        self.summary.setText(tr(report.error) if report.error else tr(
            "{time} · {account}\n有效 {count} 人 · 警告 {warnings} · 失败 {failed} · 跳过 {skipped}"
        ).format(time=report.exported_at or tr("导出时间未知"), account=report.account_uid_masked or tr("账号未知"),
                 count=len(report.entries), warnings=report.warning_count, failed=len(report.failed),
                 skipped=report.skipped_count))
        self.partial.setVisible(report.has_newer_partial)
        reason = self._blocked()
        self.notice.setText(reason or tr("填入后请核对队伍，点击原窗口的「保存」才会生效。"))
        self.yesButton.setEnabled(not reason)
        if preview.config:
            for i, team in enumerate(preview.result.teams, 1):
                self._add_team(i, team, preview.config[f"{self.editor.prefix}_team{i}"])

    def _add_team(self, index, team, members):
        card = CardWidget(self._scroll.widget())
        grid = QGridLayout(card)
        grid.addWidget(StrongBodyLabel(tr("第 {n} 队 · {score} 分 · {sp}").format(
            n=index, score=f"{team.score:.2f}", sp=team.sp_rating), card), 0, 0, 1, 4)
        labels = technique_labels()
        for col, ((avatar, count), member) in enumerate(zip(members, team.members)):
            icon = QLabel(card)
            icon.setFixedSize(42, 42)
            image = QPixmap(str(paths.resource_dir() / "assets/images/share/character" / f"{avatar}.png"))
            if image.isNull():
                icon.setText(tr("无头像"))
            else:
                icon.setPixmap(image.scaled(42, 42, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            grid.addWidget(icon, 1, col, Qt.AlignCenter)
            grid.setColumnStretch(col, 1)
            for row, text in ((2, tr("{n}号位 · {name}").format(n=col + 1, name=member.spec.name_zh)),
                              (3, labels[count])):
                label = _label(text, card, CaptionLabel if row == 3 else BodyLabel)
                label.setAlignment(Qt.AlignCenter)
                grid.addWidget(label, row, col)
        grid.addWidget(_label(tr("，").join(map(tr, team.reasons)) or tr("无额外协同"), card), 4, 0, 1, 4)
        self.results.addWidget(card)

    def _blocked(self):
        preview = self.preview
        if not preview:
            return tr("请先生成推荐。")
        if preview.demo:
            return preview.message or tr("演示卡池仅供预览，不能填入配置。")
        if reason := self.editor.write_problem():
            return reason
        if preview.message or preview.report.error:
            return preview.message or tr(preview.report.error)
        if self.editor.ownership(preview.report) == "mismatch":
            return tr("当前角色文件属于其他账号，请切回对应账号或重新导出")
        if not preview.config:
            return tr("请先生成推荐。") if preview.report.entries else tr("没有有效角色，请重新导出。")
        if preview.revision is None or roster_revision() != preview.revision:
            return tr("角色文件已变化或无法核对，请刷新后重新生成。")
        return ""

    def _confirm(self, title, text, action):
        dialog = MessageBox(title, text, self)
        dialog.contentLabel.setTextFormat(Qt.PlainText)
        dialog.yesButton.setText(action)
        dialog.cancelButton.setText(tr("取消"))
        return dialog.exec()

    def export(self):
        if not self._confirm(tr("导出角色"), tr("请先登录简体中文游戏客户端。导出期间请勿操作游戏，也不要与主线小助手同时运行任务。"), tr("开始导出")):
            return
        if reason := self.editor.write_problem():
            self.notice.setText(reason)
            return
        self._invalidate(tr("已请求导出，请等待任务结束或点击刷新。"))
        try:
            from tasks.base.tasks import start_task
            start_task("character_export")
        except Exception:
            self.notice.setText(tr("未能启动导出，请检查任务状态后重试。"))

    def accept(self):
        if self.closed:
            return
        if reason := self._blocked():
            self.notice.setText(reason)
            self.yesButton.setEnabled(False)
            return
        preview = self.preview
        report = preview.report
        questions = []
        if self.editor.ownership(report) == "unknown":
            questions.append(tr("无法核对账号。导出时间 {time}，有效角色 {count} 人，请确认属于当前账号。").format(
                time=report.exported_at or tr("未知"), count=len(report.entries)))
        if not report.complete or report.failed or report.skipped_count:
            questions.append(tr("导出不完整或有异常记录。读取失败 {failed} 人，跳过 {skipped} 条，仍要使用吗？").format(
                failed=len(report.failed), skipped=report.skipped_count))
        if report.has_newer_partial:
            questions.append(tr("上次导出中断，仍要使用旧导出吗？"))
        if questions and not self._confirm(tr("请核对角色数据"), "\n".join(questions), tr("仍然填入")):
            return
        if self.closed or self.preview is not preview:
            return
        if reason := self._blocked():
            self.notice.setText(reason)
            self.yesButton.setEnabled(False)
            return
        try:
            self.editor.apply_recommended_teams(preview.config, len(preview.result.teams))
        except (KeyError, TypeError, ValueError, RuntimeError):
            self.notice.setText(tr("无法填入该推荐，请刷新角色并重试。"))
            return
        self.editor.recommended = preview
        super().accept()

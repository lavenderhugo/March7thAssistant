"""SmartTeam 的挑战配队预览。只有原挑战窗口可以保存配置。"""
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (BodyLabel, CaptionLabel, CardWidget, CheckBox, ComboBox, MessageBox,
                            PrimaryPushButton, PushButton, StrongBodyLabel, TransparentPushButton)

from app.common.scroll_dialog import SplitFadeDialogMixin, available_host_size, build_scroll_area
from app.run.log_view import LogView
from module.localization import tr
from module.search.setting_text import technique_labels
from module.team_builder import (DisjointTeamSolver, Element, EncounterConfig, Mode, MultiNodeRecommendation,
                                 RosterEntry, RosterReport, challenge_config, load_catalog)
from module.team_builder.solver import prefer_ready
from module.team_builder.adapter import PREFIX
from module.team_builder.rosters import RosterStore, export_file, scan_token
from module.team_builder.catalog import INPUT_ERRORS
from utils import paths


def roster_revision(store=None):
    try:
        return (store or RosterStore()).revision()
    except OSError:
        return None


@dataclass
class Preview:
    report: RosterReport
    revision: tuple | None
    demo: bool = False
    result: MultiNodeRecommendation | None = None
    config: dict | None = None
    message: str = ""
    unknown_confirmed: bool = False


def _compute(mode, weaknesses, gender, demo, store=None):
    store = store or RosterStore()
    revision = roster_revision(store)
    catalog = load_catalog(require_portraits=False)
    if not catalog:
        return Preview(RosterReport(error=tr("角色资料加载失败，请检查安装文件。")), revision)
    _, report = store.select(catalog, gender)
    preview = Preview(report, revision, demo)
    if not weaknesses or (not demo and report.error):
        return preview
    entries = [RosterEntry(spec) for spec in catalog.specs.values()] if demo else report.entries
    solver = DisjointTeamSolver()
    encounters = [EncounterConfig(mode, row) for row in weaknesses]
    results = prefer_ready(entries, encounters, lambda pool: solver.solve_nodes(pool, encounters))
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
    def __init__(self, request_id, mode, weaknesses, gender, demo, store):
        super().__init__()
        self.request_id = request_id
        self.args = mode, weaknesses, gender, demo, store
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
        self.mode_name = names[self.mode]
        self.editor = editor
        self.request_id = 0
        self.preview = None
        self.closed = False
        self._portraits = {}
        self._scanning = False
        self._scan_started = False
        self._stopping = False
        self._switched = False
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
        self.exportButton = PushButton(tr("智能扫描"), body)
        self.refreshButton = PushButton(tr("刷新文件"), body)
        header.addWidget(self.exportButton)
        self.fullButton = PushButton(tr("完整扫描"), body)
        self.fullButton.clicked.connect(lambda: self.export(full=True))
        header.addWidget(self.fullButton)
        header.addWidget(self.refreshButton)
        layout.addLayout(header)
        files = QHBoxLayout()
        self.importButton = PushButton(tr("导入角色"), body)
        self.saveButton = PushButton(tr("导出角色"), body)
        self.repairButton = PushButton(tr("补扫异常角色"), body)
        self.diagnosticButton = PushButton(tr("导出诊断包"), body)
        for button in (self.importButton, self.saveButton, self.repairButton, self.diagnosticButton):
            files.addWidget(button)
        layout.addLayout(files)
        self.importButton.clicked.connect(lambda: self._file_action("import"))
        self.saveButton.clicked.connect(lambda: self._file_action("export"))
        self.diagnosticButton.clicked.connect(lambda: self._file_action("diagnostic"))
        self.repairButton.clicked.connect(lambda: self.export(repair=True))
        layout.addWidget(_label(tr("智能扫描复用近期未变化的角色。星魂、行迹变化或需要遗器详情时，请用完整扫描。"), body, CaptionLabel))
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
        self.floorBox = ComboBox(body)
        for level in range(1, 12 if self.mode == Mode.MOC else 5):
            self.floorBox.addItem(tr("第 {n} 层").format(n=level), userData=level)
        self.floorBox.setCurrentIndex(9 if self.mode == Mode.MOC else 0)
        self.practiceButton = PushButton(tr("单层实战验证"), body)
        self.practiceButton.clicked.connect(self._practice)
        options.addWidget(self.floorBox)
        options.addWidget(self.practiceButton)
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
        self.scanLog = LogView(self.widget)
        self.scanLog.hide()
        self.textLayout.addWidget(self.scanLog, 1)
        self.stopButton = PushButton(tr("停止扫描"), self.widget)
        self.stopButton.hide()
        self.stopButton.clicked.connect(self._stop_scan)
        self.textLayout.addWidget(self.stopButton)
        self.notice = _label("", self.widget)
        status = QHBoxLayout()
        status.addWidget(self.notice, 1)
        self.openFolderButton = TransparentPushButton(tr("打开所在文件夹"), self.widget)
        self.openFolderButton.hide()
        self.openFolderButton.clicked.connect(self._open_folder)
        status.addWidget(self.openFolderButton)
        self.textLayout.addLayout(status)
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
        self.controller = controller
        model = getattr(host, "accountModel", None)
        for source, name, callback in ((controller, "taskFinished", self._task_finished),
                                       (controller, "logAppended", self._append_log),
                                       (controller, "launchNotice", self._launch_notice),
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

    def _open_folder(self):
        if not self._switched and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._saved.parent))):
            self.notice.setText(tr("无法打开文件夹，悬停可查看完整路径。"))

    def _invalidate(self, message):
        self.openFolderButton.hide()
        self.notice.setToolTip("")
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
        if self.closed or self._switched:
            return
        if self._scanning and not self._scan_started:
            self._scan_started = True
            return
        self._set_scanning(False)
        self._invalidate(tr("任务运行中，结束后将刷新角色。可取消返回日志页查看进度。"))

    def _set_scanning(self, active):
        self._scanning = active
        self._scan_started = False
        self._stopping = False
        self.scanLog.setVisible(active)
        self.stopButton.setVisible(active)
        self.stopButton.setEnabled(active)
        self._scroll.setVisible(not active)
        self._scroll.setEnabled(not active)
        if active:
            self.scanLog.setEntries([])

    def _append_log(self, entries):
        if self._scanning and not self.closed:
            self.scanLog.append(entries)

    def _stop_scan(self):
        if (self._scanning and not self._stopping
                and self.controller.current_task == "character_export"):
            self._stopping = True
            self.stopButton.setEnabled(False)
            self.notice.setText(tr("正在停止扫描…"))
            self.controller.stop()

    def _launch_notice(self, level, message):
        if not self.closed and self._scanning:
            self._set_scanning(False)
            self._invalidate(message)

    def _task_finished(self, code):
        if self.closed or self._switched:
            return
        if not self._scanning:
            self._request(False, False)
            return
        # taskFinished 只携带退出码。不能把别的任务、旧文件或仅更新的 partial 当作成功。
        after = roster_revision(self.editor.roster_store())
        updated = after and (after.target if self._scan_target else after.manual)
        changed = updated and updated != self._before_scan
        if self._scan_target and after:
            if after.incomplete and after.incomplete != self._before_incomplete:
                changed = True
            if after.candidates and after.candidates != self._before_candidates:
                changed = True
        success = (self._scan_started and not self._stopping and code == 0
                   and self.controller.current_task == "character_export"
                   and changed and after.scope == self._scan_target)
        self._set_scanning(False)
        if success:
            self.refresh()
        else:
            self.summary.clear()
            self.partial.hide()
            self._invalidate(tr("扫描未完成或没有新文件。请重试，或刷新文件核对已有角色。"))

    def _binding_changed(self):
        if not self.closed:
            self._switched = True
            self._set_scanning(False)
            self._scroll.setEnabled(False)
            self._invalidate(tr("账号已切换，请重新打开挑战配置。"))
            self.summary.clear()
            self.partial.hide()

    def refresh(self):
        self.generate()

    def generate(self):
        self._request(True, False)

    def _demo(self):
        self._request(True, True)

    def _request(self, solve, demo):
        if self.closed or self._scanning or self._switched:
            return
        self._invalidate(tr("正在计算推荐…") if solve else tr("正在读取角色…"))
        rows = self.weaknesses[:self.nodes.currentData()] if solve else []
        weaknesses = tuple(frozenset(key for key, box in row.items() if box.isChecked()) for row in rows)
        work = _Work(self.request_id, self.mode, weaknesses, self.gender.currentData(), demo, self.editor.roster_store())
        work.signals.ready.connect(self._ready, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(work)

    @Slot(int, object)
    def _ready(self, request_id, preview):
        if self.closed or request_id != self.request_id:
            return
        if preview.revision and preview.revision.scope != self.editor.roster_store().target:
            self._binding_changed()
            return
        self.preview = preview
        report = preview.report
        account = report.account_uid_masked or (tr("账号已核对") if preview.revision and preview.revision.scope
                                                and report.account_claim else tr("账号未知"))
        self.summary.setText(tr(report.error) if report.error else tr(
            "{time} · {account}\n有效 {count} 人 · 警告 {warnings} · 失败 {failed} · 跳过 {skipped}"
        ).format(time=report.exported_at or tr("导出时间未知"), account=account,
                 count=len(report.entries), warnings=report.warning_count, failed=len(report.failed),
                 skipped=report.skipped_count))
        if report.candidates:
            self.summary.setText(self.summary.text() + tr("\n当前为精读候选。需要全员数据可点击增量更新。"))
        elif not report.complete and report.entries:
            self.summary.setText(self.summary.text() + tr("\n部分可用，仅使用已确认的角色。"))
        if report.unsupported_count:
            self.summary.setText(self.summary.text() + tr("\n其中 {n} 名角色暂未收录，保留原始数据，不参与推荐。").format(n=report.unsupported_count))
        self.partial.setVisible(report.has_newer_partial)
        missing = preview.revision is not None and not report.entries and bool(report.error)
        self.exportButton.setText(tr("智能扫描") if missing else tr("增量更新"))
        owner = self.editor.ownership(report) if not preview.demo else "unknown"
        reason = self._blocked(owner)
        self.notice.setText(reason or tr("填入后请核对队伍，点击原窗口的「保存」才会生效。"))
        self.yesButton.setEnabled(not reason)
        # 首次进入无卡池时直接展示知情确认，取消后仍可试用演示池。
        if (request_id == 1 and missing and self.isModal() and self.isVisible()
                and not self.editor.write_problem() and not self.editor.recommended):
            self.export()
            return
        if preview.config and owner != "mismatch":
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
            path = paths.resource_dir() / "assets/images/share/character" / f"{avatar}.png"
            if path not in self._portraits:
                image = QPixmap(str(path))
                if not image.isNull():
                    self._portraits[path] = image.scaled(42, 42, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            if path not in self._portraits:
                icon.setText(tr("无头像"))
            else:
                icon.setPixmap(self._portraits[path])
            grid.addWidget(icon, 1, col, Qt.AlignCenter)
            grid.setColumnStretch(col, 1)
            for row, text in ((2, tr("{n}号位 · {name}").format(n=col + 1, name=member.spec.name_zh)),
                              (3, labels[count])):
                label = _label(text, card, CaptionLabel if row == 3 else BodyLabel)
                label.setAlignment(Qt.AlignCenter)
                grid.addWidget(label, row, col)
        grid.addWidget(_label(tr("，").join(map(tr, team.reasons)) or tr("无额外协同"), card), 4, 0, 1, 4)
        self.results.addWidget(card)

    def _blocked(self, owner):
        preview = self.preview
        if not preview:
            return tr("请先生成推荐。")
        if preview.demo:
            return preview.message or tr("演示卡池仅供预览，不能填入配置。")
        if reason := self.editor.write_problem():
            return reason
        if owner == "mismatch":
            return tr("当前角色文件属于其他账号，请切回对应账号或重新导出")
        if preview.message or preview.report.error:
            return preview.message or tr(preview.report.error)
        if not preview.config:
            return tr("请先生成推荐。") if preview.report.entries else tr("没有有效角色，请重新导出。")
        if preview.revision is None or roster_revision(self.editor.roster_store()) != preview.revision:
            return tr("角色文件已变化或无法核对，请刷新后重新生成。")
        return ""

    def _confirm(self, title, text, action):
        dialog = MessageBox(title, text, self)
        dialog.contentLabel.setTextFormat(Qt.PlainText)
        dialog.yesButton.setText(action)
        dialog.cancelButton.setText(tr("取消"))
        try:
            return dialog.exec()
        finally:
            dialog.deleteLater()

    def _file_action(self, action):
        if self.closed or self._scanning or self._switched:
            return
        if reason := self.editor.write_problem():
            self.notice.setText(reason)
            return
        self.openFolderButton.hide()
        self.notice.setToolTip("")
        try:
            store = self.editor.roster_store()
            if self.preview and self.preview.revision and self.preview.revision.scope != store.target:
                self._binding_changed()
                return
            if not store.target:
                raise ValueError("请先确认本地游戏账号和区服。")
            revision = store.revision()
            if action != "import" and self.preview and self.preview.revision != revision:
                raise ValueError("角色数据已变化，请刷新后重试。")
            if action == "import":
                name, _ = QFileDialog.getOpenFileName(self, tr("导入角色"), "", "JSON (*.json)")
                if not name:
                    return
                data = store.check_import(Path(name))
                if not self._confirm(tr("导入角色"), tr("将使用所选文件更新当前账号的角色库，智能配队和自动挑战都会使用它。"), tr("导入")):
                    return
            else:
                data, report = store.select(load_catalog())
                if not data or report.error:
                    raise ValueError("未找到可核对的本账号扫描数据。")
                if action == "export" and (not report.complete or report.failed or report.invalid_count):
                    raise ValueError("请先补扫或重新扫描，未完成的数据可导出诊断包。")
                if action == "diagnostic":
                    from utils.data_files import stamp
                    folder = Path(paths.data_dir()) / "diagnostics"
                    folder.mkdir(parents=True, exist_ok=True)
                    name = str(folder / f"SmartTeam-{stamp()}.zip")
                else:
                    name, _ = QFileDialog.getSaveFileName(
                        self, tr("导出角色"), paths.CHARACTERS_FILENAME, "JSON (*.json)")
                    if not name:
                        return
            if (self.closed or self._switched or self._scanning or self.editor.write_problem()
                    or self.editor.roster_store().target != store.target or store.revision() != revision):
                raise ValueError("账号、任务或角色数据已变化，请刷新重试。")
            if action == "import":
                store.publish(data, revision)
                self.refresh()
            else:
                export_file(Path(name), data, diagnostic=action == "diagnostic")
                self._saved = Path(name)
                self.notice.setToolTip(name)
                self.notice.setText(tr("已保存 {file}").format(file=self.notice.fontMetrics().elidedText(
                    self._saved.name, Qt.ElideMiddle, 300)))
                self.openFolderButton.show()
        except FileExistsError:
            self.notice.setText(tr("文件已存在，请换一个文件名。"))
        except INPUT_ERRORS as exc:
            self.notice.setText(str(exc) if isinstance(exc, ValueError) else tr("文件操作失败，请检查文件格式与目录权限。"))

    def _practice(self):
        if self.closed or self._switched or self._scanning:
            return
        if reason := self.editor.write_problem():
            self.notice.setText(reason)
            return
        store = self.editor.roster_store()
        revision = roster_revision(store)
        if not store.target or not revision:
            self.notice.setText(tr("请先登录本地游戏并确认当前账号。"))
            return
        floor = self.floorBox.currentData()
        if not self._confirm(tr("单层实战验证"), tr(
                "将实战一次{mode}常规第 {n} 层，满星也会进入。按当前账号与实际弱点自动配队，"
                "不使用预览或手动队伍，不改挑战配置、不领奖。请勿操作游戏。").format(mode=self.mode_name, n=floor), tr("开始验证")):
            return
        if (self.closed or self._switched or self._scanning or self.editor.write_problem()
                or roster_revision(self.editor.roster_store()) != revision):
            self._invalidate(tr("账号或角色文件已变化，已取消验证。"))
            return
        if reason := self.editor.client_problem():
            self._invalidate(reason)
            return
        from tasks.base.tasks import start_task
        start_task({"program": "self", "args": self.editor.prefix,
                    "smart_practice": [str(floor), scan_token(store, revision, False)]})

    def export(self, *, repair=False, full=False):
        if self.closed or self._scanning or self._switched:
            return
        if reason := self.editor.write_problem():
            self.notice.setText(reason)
            return
        store = self.editor.roster_store()
        revision = roster_revision(store)
        if revision is None:
            self.notice.setText(tr("无法核对角色文件，请刷新重试。"))
            return
        if store.server and not store.target:
            self.notice.setText(tr("无法确认当前账号，请先登录游戏再扫描。"))
            return
        if repair and (not store.target or not self.preview or self.preview.demo
                       or self.preview.revision != revision or not store.matches(self.preview.report.account_claim)
                       or not (self.preview.report.warning_count or self.preview.report.failed)):
            self.notice.setText(tr("请刷新文件并确认本账号有警告或失败的角色。"))
            return
        title = tr("补扫异常角色") if repair else tr("完整扫描") if full else tr("智能扫描")
        if not self._confirm(title, tr("扫描会自动操作游戏窗口。请先登录简体中文客户端，期间请勿操作游戏或运行主线助手任务。"), tr("开始扫描")):
            return
        if self.closed or self._switched or self._scanning:
            return
        if reason := self.editor.write_problem():
            self.notice.setText(reason)
            return
        if reason := self.editor.client_problem():
            self._invalidate(reason)
            return
        current = self.editor.roster_store()
        if current.target != store.target or roster_revision(current) != revision:
            self._invalidate(tr("角色文件已变化或无法核对，请刷新后重新生成。"))
            return
        self._scan_target = store.target
        self._before_scan = revision.target if store.target else revision.manual
        self._before_incomplete = revision.incomplete
        self._before_candidates = revision.candidates
        self._invalidate(tr("正在扫描游戏，完成后将自动生成推荐。"))
        self._set_scanning(True)
        try:
            from tasks.base.tasks import start_task
            if store.target:
                start_task({"program": "self", "args": "character_export",
                            "smart_scan": scan_token(store, revision, repair, full=full)})
            else:
                start_task("character_export")
        except Exception:
            self._launch_notice(None, tr("未能启动导出，请检查任务状态后重试。"))
            return
        # 主窗口在同一 Qt 线程中同步分发，前置检查也可能直接拒绝任务。
        if self._scanning and not self._scan_started:
            self._launch_notice(None, tr("未能启动导出，请检查任务状态后重试。"))

    def accept(self):
        if self.closed or not self.preview or self._switched:
            return
        preview = self.preview
        report = preview.report
        owner = self.editor.ownership(report)
        if reason := self._blocked(owner):
            self.notice.setText(reason)
            self.yesButton.setEnabled(False)
            return
        questions = []
        if owner == "unknown":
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
        if questions:
            current = self.editor.ownership(report)
            if current == "unknown" and owner != "unknown":
                self.notice.setText(tr("无法再次核对账号，请重新打开智能配队。"))
                return
            preview.unknown_confirmed = owner == "unknown"
            owner = current
        if reason := self._blocked(owner):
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

"""逐光捡金的星启队伍配置。"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QStackedWidget
from qfluentwidgets import (
    MessageBox, BodyLabel, ComboBox, EditableComboBox, Pivot,
    SettingCard, PushButton, CheckBox, InfoBar, InfoBarPosition,
)

from app.card.messagebox_custom import setup_completer, _cleanup_infobars
from app.common.scroll_dialog import SplitFadeDialogMixin, available_host_size, build_scroll_area
from app.components.ascii_spin_box import AsciiSpinBox
from module.config import cfg
from utils import edition
from module.localization import tr, get_character_names
from module.search.setting_text import technique_labels


def _get_level_range(prefix, highest_level):
    """读取关卡范围，兼容单元素旧配置；保存前不改动原配置。"""
    default = [highest_level, highest_level]
    levels = cfg.get_value(f"{prefix}_level", default)
    if (not isinstance(levels, (list, tuple)) or len(levels) not in (1, 2)
            or any(not isinstance(level, int) or isinstance(level, bool) for level in levels)):
        return default
    # 单元素表示仅挑战该关；边界与数字输入框一致，倒序范围仍交由保存校验。
    return [max(1, min(level, highest_level)) for level in (levels[0], levels[-1])]


class ChallengeConfigDialog(SplitFadeDialogMixin, MessageBox):
    def __init__(self, title, prefix, highest_level, parent=None):
        super().__init__(title, "", parent)
        self.prefix = prefix
        self.highest_level = highest_level
        self.opened_account = cfg.bound_account
        self.host = parent.window() if parent else None
        self.recommended = None
        self.template = get_character_names()
        self.techniques = technique_labels()
        self.textLayout.removeWidget(self.contentLabel)
        self.contentLabel.hide()
        self.yesButton.setText(tr("保存"))
        self.cancelButton.setText(tr("取消"))

        content = QWidget(self)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        level_row = QHBoxLayout()
        level_row.addWidget(BodyLabel(tr("关卡范围"), content))
        if edition.SMART_TEAM and prefix in ("purefiction", "forgottenhall", "apocalyptic"):
            self.builderButton = PushButton(tr("智能配队"), content)
            self.builderButton.clicked.connect(self._open_builder)
        level_row.addStretch()
        self.first_level = AsciiSpinBox(content)
        self.last_level = AsciiSpinBox(content)
        levels = _get_level_range(prefix, highest_level)
        for box, value in zip((self.first_level, self.last_level), levels):
            box.setRange(1, highest_level)
            box.setValue(value)
            box.setMinimumWidth(max(132, box.sizeHint().width()))
        level_row.addWidget(self.first_level)
        level_row.addWidget(BodyLabel(tr("至"), content))
        level_row.addWidget(self.last_level)
        layout.addLayout(level_row)

        self.source = None
        if hasattr(self, "builderButton"):
            self.source = CheckBox(tr("智能自动配队"), content)
            self.source.setChecked(cfg.get_value(f"{prefix}_team_source", "auto") != "manual")
            source_row = QHBoxLayout()
            source_row.addWidget(self.source)
            source_row.addStretch()
            source_row.addWidget(self.builderButton)
            layout.addLayout(source_row)
        self.stellar_enable = None
        if prefix in ("purefiction", "forgottenhall", "apocalyptic"):
            self.stellar_enable = CheckBox(tr("启用星启模式"), content)
            self.stellar_enable.setChecked(bool(cfg.get_value(f"{prefix}_stellar_enable", False)))
            layout.addWidget(self.stellar_enable)

        self.tabs = Pivot(content)
        self.pages = QStackedWidget(content)
        self.tabs.currentItemChanged.connect(self._on_team_changed)
        self.team_rows = []
        for index in range(3):
            page = QWidget(content)
            rows = []
            page_layout = QVBoxLayout(page)
            page_layout.setContentsMargins(0, 8, 0, 8)
            if index == 2 and self.stellar_enable is not None:
                page_layout.addWidget(BodyLabel(tr("队伍三仅用于星启模式"), page))
            team = cfg.get_value(f"{prefix}_team{index + 1}", []) or []
            if index == 2 and not team:
                team = [["DanHeng", -1]]
            for slot in range(4):
                row = QHBoxLayout()
                row.addWidget(BodyLabel(tr("{index}号位").format(index=slot + 1), page))
                character = EditableComboBox(page)
                character.setMinimumWidth(180)
                character.addItems([""] + list(self.template.values()))
                raw, count = team[slot] if slot < len(team) else ("", 0)
                character.setCurrentText(self.template.get(raw, raw))
                setup_completer(character, list(self.template.values()))
                technique = ComboBox(page)
                technique.setMinimumWidth(135)
                for value, text in self.techniques.items():
                    technique.addItem(text, userData=value)
                technique.setCurrentIndex(technique.findData(count))
                row.addWidget(character, 1)
                row.addWidget(technique)
                page_layout.addLayout(row)
                rows.append((character, technique))
            self.team_rows.append(rows)
            self.pages.addWidget(page)
            self.tabs.addItem(
                routeKey=f"team{index + 1}", text=tr("队伍{index}").format(index=index + 1),
            )
        layout.addWidget(self.tabs)
        layout.addWidget(self.pages)
        self.swap = ComboBox(content)
        self.swap.addItem(tr("交换队伍"), userData=None)
        for first, second in ((0, 1), (0, 2), (1, 2)):
            self.swap.addItem(
                tr("队伍{first} ↔ 队伍{second}").format(first=first + 1, second=second + 1),
                userData=(first, second),
            )
        self.swap.currentIndexChanged.connect(self._swap_selected)
        layout.addWidget(self.swap, alignment=Qt.AlignmentFlag.AlignLeft)
        notice = BodyLabel(tr("每个队伍只允许一名角色配置为“秘技 / 开怪”"), content)
        notice.setWordWrap(True)
        layout.addWidget(notice)
        self.select_team(0)
        self.opened_values = self.values()

        width, height = available_host_size(parent)
        self._scroll = build_scroll_area(content, width, height, chrome_height=170)
        self.textLayout.addWidget(self._scroll)

    def _open_builder(self):
        from app.team_builder_dialog import TeamBuilderDialog

        dialog = TeamBuilderDialog(self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def write_problem(self):
        if cfg.bound_account != self.opened_account:
            return tr("账号已切换，请重新打开挑战配置。")
        if getattr(cfg, "_readonly", False) is True or getattr(cfg, "writes_suspended", False) is True:
            return tr("配置当前只读或暂停写入，请检查配置后再试。")
        model = getattr(self.host, "accountModel", None)
        controller = getattr(self.host, "runController", None)
        if model and getattr(model, "binding_blocked", lambda: False)():
            return tr("账号配置尚未加载完成，请稍后重试。")
        if controller and getattr(controller, "isTaskRunning", lambda: False)():
            return tr("任务运行中，请等任务结束后再修改队伍。")
        return ""

    def roster_store(self):
        from module.team_builder.rosters import RosterStore, identity
        return RosterStore(*identity(cfg))

    def ownership(self, report):
        from module.accounts.layers import bound_client, parse_shared_state_claim
        from module.team_builder import roster_ownership
        from module.team_builder.rosters import identity

        uid, server = identity(cfg)
        client = bound_client(cfg)
        game_path = client[1] if client else cfg.get_value("game_path", "")
        claim = parse_shared_state_claim(report.account_claim)
        if client and claim and claim[1] != server:
            return "mismatch"
        return roster_ownership(report, uid, game_path=game_path)

    def client_problem(self):
        from module.accounts import runtime
        from module.accounts.layers import bound_client

        client = bound_client(cfg)
        if client and runtime.server_for_path(client[1]) != client[0]:
            return tr("游戏路径与绑定账号的区服不一致，请检查账号设置。")
        return ""

    def save_problem(self):
        if reason := self.write_problem():
            return reason
        if self.recommended:
            from app.team_builder_dialog import roster_revision

            owner = self.ownership(self.recommended.report)
            if owner == "unknown" and not self.recommended.unknown_confirmed:
                return tr("无法再次核对账号，请重新打开智能配队。")
            if owner == "mismatch":
                return tr("当前角色文件属于其他账号，请切回对应账号或重新导出")
            if self.recommended.revision != roster_revision(self.roster_store()):
                return tr("角色文件已变化，请重新生成推荐并核对队伍。")
        return ""

    def apply_recommended_teams(self, config_dict: dict, nodes: int):
        if nodes not in (2, 3):
            raise ValueError(tr("推荐队数无效"))
        # 在更新第一个控件前完成全部校验，避免后面的队伍有错时只填入一半。
        changes = []
        for index, rows in enumerate(self.team_rows[:nodes], 1):
            team = config_dict[f"{self.prefix}_team{index}"]
            if not 1 <= len(team) <= 4:
                raise ValueError(tr("推荐队伍人数无效"))
            for slot, (character, technique) in enumerate(rows):
                key, count = team[slot] if slot < len(team) else ("", 0)
                if (slot < len(team) and key not in self.template) or count not in self.techniques:
                    raise ValueError(tr("角色或秘技配置无效"))
                changes.append((character, technique, self.template.get(key, ""), count))
        for character, technique, name, count in changes:
            character.setCurrentText(name)
            technique.setCurrentIndex(technique.findData(count))
        if self.source is not None and self.source.isChecked():
            self.source.setChecked(False)
        self.select_team(0)
        if nodes == 3 and (not self.stellar_enable.isChecked() or self.last_level.value() != self.highest_level):
            InfoBar.info(title=tr("智能配队"), content=tr("已填入三队；第三队需开启星启模式且关卡包含最高关才会生效"),
                         duration=5000, parent=self)

    def select_team(self, index):
        self.tabs.setCurrentItem(f"team{index + 1}")

    def _on_team_changed(self, route_key):
        self.pages.setCurrentIndex(int(route_key.removeprefix('team')) - 1)

    def _swap_selected(self, index):
        pair = self.swap.itemData(index)
        if pair is None:
            return
        for left, right in zip(self.team_rows[pair[0]], self.team_rows[pair[1]]):
            character, technique = left
            other_character, other_technique = right
            raw, count = character.text(), technique.currentIndex()
            character.setCurrentText(other_character.text())
            technique.setCurrentIndex(other_technique.currentIndex())
            other_character.setCurrentText(raw)
            other_technique.setCurrentIndex(count)
        self.swap.setCurrentIndex(0)

    def values(self):
        reverse = {value: key for key, value in self.template.items()}
        values = {f"{self.prefix}_level": [self.first_level.value(), self.last_level.value()]}
        if self.stellar_enable is not None:
            values[f"{self.prefix}_stellar_enable"] = self.stellar_enable.isChecked()
        if self.source is not None:
            values[f"{self.prefix}_team_source"] = "auto" if self.source.isChecked() else "manual"
        for index, rows in enumerate(self.team_rows, 1):
            team = [[reverse.get(character.text(), character.text()), technique.currentData()]
                    for character, technique in rows if character.text().strip()]
            values[f"{self.prefix}_team{index}"] = team
        return values

    def validate_inputs(self):
        error = None
        if self.first_level.value() > self.last_level.value():
            error = tr("关卡范围的起始值不能大于结束值。")
        seen = set()
        team_count = 3 if (self.stellar_enable is not None and self.stellar_enable.isChecked()
                           and self.last_level.value() == self.highest_level) else 2
        if self.source is not None and self.source.isChecked():
            team_count = 0
        for index, rows in enumerate(self.team_rows[:team_count], 1):
            selected_rows = [(character, technique) for character, technique in rows if character.text().strip()]
            characters = [character.text() for character, _ in selected_rows]
            if not characters or any(c not in self.template.values() for c in characters):
                error = tr("请为队伍{index}选择1至4名有效角色。").format(index=index)
                break
            if len(set(characters)) != len(characters) or seen.intersection(characters):
                error = tr("出战队伍不能重复使用同一角色。")
                break
            if sum(technique.currentData() == -1 for _, technique in selected_rows) > 1:
                error = tr("每个队伍只允许一名角色配置为“秘技 / 开怪”")
                break
            seen.update(characters)
        if error:
            InfoBar.error(title=tr("输入错误"), content=error, orient=Qt.Horizontal,
                          isClosable=True, position=InfoBarPosition.TOP, duration=3000, parent=self)
            return False
        return True

    def accept(self):
        if self.validate_inputs():
            _cleanup_infobars(self)
            super().accept()

    def reject(self):
        _cleanup_infobars(self)
        super().reject()


class ChallengeConfigCard(SettingCard):
    def __init__(self, icon, title, prefix, highest_level, parent=None):
        self.prefix = prefix
        self.highest_level = highest_level
        self.dialog_title = title
        super().__init__(icon, title, "", parent)
        self.button = PushButton(tr("配置"), self)
        self.hBoxLayout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignRight)
        self.hBoxLayout.addSpacing(16)
        self.button.clicked.connect(self._edit)
        self.refresh()

    def refresh(self):
        first, last = _get_level_range(self.prefix, self.highest_level)
        description = f"{tr('关卡范围')} {first}–{last}"
        if self.prefix in ("purefiction", "forgottenhall", "apocalyptic"):
            mode = tr("星启模式") if cfg.get_value(f"{self.prefix}_stellar_enable", False) else tr("常规模式")
            description += f" · {mode}"
        self.contentLabel.setText(description)

    def _edit(self):
        host = self.window()
        dialog = ChallengeConfigDialog(self.dialog_title, self.prefix, self.highest_level, host)
        if dialog.exec():
            if reason := dialog.save_problem():
                InfoBar.error(title=tr("未保存队伍"), content=reason, duration=5000, parent=host)
                return
            values = dialog.values()
            if dialog.recommended:
                # 不把旧版单关写成范围，也不把编辑器的默认占位角色写入未改动的第三队。
                third = f"{self.prefix}_team3"
                if len(dialog.recommended.result.teams) == 2 and values[third] == dialog.opened_values[third]:
                    del values[third]
                level = f"{self.prefix}_level"
                original = cfg.get_value(level)
                if isinstance(original, list) and len(original) == 1 and values[level] == original * 2:
                    values[level] = original
            range_changed = values[f"{self.prefix}_level"] != cfg.get_value(
                f"{self.prefix}_level", [self.highest_level, self.highest_level])
            mode_changed = (self.prefix in ("purefiction", "forgottenhall", "apocalyptic") and
                            values[f"{self.prefix}_stellar_enable"] != bool(
                                cfg.get_value(f"{self.prefix}_stellar_enable", False)))
            source = f"{self.prefix}_team_source"
            if values.get(source) == "auto":
                for index in (1, 2, 3):
                    # 自动配队仍保存手动草稿，未编辑的占位队伍不写回。
                    key = f"{self.prefix}_team{index}"
                    if key in values and values[key] == dialog.opened_values[key]:
                        del values[key]
            source_changed = source in values and (
                (values[source] == "manual") != (cfg.get_value(source, "auto") == "manual"))
            if range_changed or mode_changed or source_changed:
                values[f"{self.prefix}_timestamp"] = 0
            try:
                cfg.set_values(values)
            except (OSError, RuntimeError) as error:
                InfoBar.error(title=tr("未保存队伍"), content=tr("保存失败，请检查配置权限和账号状态后重试。{error}").format(
                    error=str(error)), duration=5000, parent=host)
                return
            self.refresh()

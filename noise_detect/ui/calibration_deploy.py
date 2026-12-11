"""NPZ to board UVCRGN1 .bin conversion and streamlined ADB upload workspace."""
from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from noise_detect.defects import flatfield as ff
from noise_detect.defects.adb_deploy import (
    Adb,
    DeployError,
    Device,
    REGION_TARGET,
    Receipt,
)
from noise_detect.defects.region_table import (
    RegionTableInfo,
    export_region_bin,
    find_missing_board_donor,
    parse_region_table,
)
from .adb_deploy_dialog import _Task
from .flatfield_replay_dialog import ReplayDialog
from .theme import configure_group_box, set_button_role, set_label_role, set_widget_property


class CalibrationDeployWidget(QWidget):
    """Convert .npz -> .bin locally and/or deploy .npz/.bin to an ADB camera device."""

    busy_changed = Signal(bool)

    def __init__(
        self,
        parent=None,
        *,
        output_root: Path = Path('output'),
        adb: Adb | None = None,
        preview_hooks_provider=None,
        preview_feedback=None,
    ):
        super().__init__(parent)
        self.output_root = Path(output_root)
        self._adb = adb if adb is not None else Adb()
        self._preview_hooks_provider = preview_hooks_provider
        self._preview_feedback = preview_feedback

        self._asset: ff.FlatfieldAsset | None = None
        self._asset_summary: ff.AssetSummary | None = None
        self._missing_donor: tuple[int, int] | None = None
        self._bin_bytes: bytes | None = None
        self._bin_info: RegionTableInfo | None = None
        self._source_label = ''

        self._task: _Task | None = None
        self._task_kind = ''
        self._devices_loaded_once = False
        self._receipt: Receipt | None = None
        self._published_device: Device | None = None
        self._reload_stage: str | None = None
        self._preview_token = None

        if self._preview_feedback is not None:
            self._preview_feedback.connect(self._on_preview_feedback)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 6, 0, 0)
        root.setSpacing(8)

        file_group = QGroupBox('1. 选择或接收校正文件（.npz / .bin）')
        file_layout = QVBoxLayout(file_group)
        file_row = QHBoxLayout()
        file_row.setSpacing(6)
        self.open_file_button = QPushButton('打开 NPZ / BIN 文件…')
        set_button_role(self.open_file_button, 'primary')
        self.open_file_button.clicked.connect(self.browse_file)
        self.preview_npz_button = QPushButton('PC 效果预览…')
        self.preview_npz_button.clicked.connect(self.preview_npz)
        self.file_label = QLabel('尚未加载文件（可在此打开 .npz / .bin，或在「数据集分析」生成后直接传过来）')
        set_label_role(self.file_label, 'pathBadge')
        self.file_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        file_row.addWidget(self.open_file_button)
        file_row.addWidget(self.preview_npz_button)
        file_row.addWidget(self.file_label, 1)
        file_layout.addLayout(file_row)

        self.summary_label = QLabel('支持将任意 1920×1080 校正包 (.npz) 转换为板端区域表 (.bin)，也可直接加载已生成的 .bin 文件上传。')
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        set_label_role(self.summary_label, 'muted')
        file_layout.addWidget(self.summary_label)
        configure_group_box(file_group)
        root.addWidget(file_group)

        deploy_group = QGroupBox('2. 转换参数与 ADB 设备上传')
        deploy_layout = QVBoxLayout(deploy_group)

        device_row = QHBoxLayout()
        device_row.setSpacing(6)
        device_row.addWidget(QLabel('目标 ADB 设备：'))
        self.device_combo = QComboBox()
        self.device_combo.setPlaceholderText('点击右侧「刷新设备」扫描在线 ADB 设备')
        self.device_combo.currentIndexChanged.connect(self._device_changed)
        self.refresh_button = QPushButton('刷新设备')
        self.refresh_button.clicked.connect(self.refresh_devices)
        device_row.addWidget(self.device_combo, 1)
        device_row.addWidget(self.refresh_button)
        deploy_layout.addLayout(device_row)

        param_row = QHBoxLayout()
        param_row.setSpacing(6)
        param_row.addWidget(QLabel('板端 Y 域：'))
        self.domain_combo = QComboBox()
        self.domain_combo.addItem('Full Range (0..255，decoded-full)', 'decoded-full')
        self.domain_combo.addItem('Limited Range (16..235，y-limited)', 'y-limited')
        self.domain_combo.setCurrentIndex(0)
        self.domain_combo.setToolTip('决定转换写入板端 UVCRGN1 文件头的 Y 域模式，默认 decoded-full')
        self.domain_combo.currentIndexChanged.connect(self._update_controls)
        param_row.addWidget(self.domain_combo)

        param_row.addWidget(QLabel('目标序列号：'))
        self.target_serial_edit = QLineEdit()
        self.target_serial_edit.setPlaceholderText('选择设备自动填入；离线导出 .bin 可手动填写')
        self.target_serial_edit.setToolTip('板端 UVCRGN1 校验用的设备序列号（ASCII，最多 256 字符）')
        self.target_serial_edit.textChanged.connect(self._update_controls)
        param_row.addWidget(self.target_serial_edit, 1)
        deploy_layout.addLayout(param_row)

        action_row = QHBoxLayout()
        action_row.setSpacing(6)
        self.export_bin_button = QPushButton('转换为 .bin 并保存…')
        self.export_bin_button.clicked.connect(self.export_bin)
        self.upload_button = QPushButton('上传到设备（ADB）')
        set_button_role(self.upload_button, 'success')
        self.upload_button.clicked.connect(self.upload_to_device)
        self.reload_button = QPushButton('重载相机服务')
        set_button_role(self.reload_button, 'primary')
        self.reload_button.hide()
        self.reload_button.clicked.connect(self.reload_camera_service)
        action_row.addWidget(self.export_bin_button)
        action_row.addWidget(self.upload_button)
        action_row.addWidget(self.reload_button)
        action_row.addStretch(1)
        deploy_layout.addLayout(action_row)

        hint = QLabel(f'上传目标路径：{REGION_TARGET}。自动备份旧表、SHA-256 回读校验；上传后不会自动中断视频。')
        hint.setWordWrap(True)
        set_label_role(hint, 'muted')
        deploy_layout.addWidget(hint)
        configure_group_box(deploy_group)
        root.addWidget(deploy_group)

        log_group = QFrame()
        set_widget_property(log_group, 'role', 'panelCard')
        log_layout = QVBoxLayout(log_group)
        log_layout.setContentsMargins(10, 8, 10, 8)
        log_layout.setSpacing(6)
        log_title = QLabel('3. 转换与上传状态')
        set_label_role(log_title, 'sectionTitle')
        log_layout.addWidget(log_title)
        self.log_output = QPlainTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setPlaceholderText('转换结果、ADB 上传校验与回滚恢复命令将显示在这里……')
        log_layout.addWidget(self.log_output, 1)
        root.addWidget(log_group, 1)

        self._update_controls()

    def set_output_root(self, root: Path) -> None:
        self.output_root = Path(root)

    def is_busy(self) -> bool:
        return self._task is not None

    def ensure_devices_loaded(self) -> None:
        if not self._devices_loaded_once and self._task is None:
            self._devices_loaded_once = True
            self.refresh_devices()

    def load_asset_object(self, asset: ff.FlatfieldAsset, label: str = '已加载 NPZ') -> None:
        summary = ff.summarize_asset(asset)
        missing_donor = find_missing_board_donor(asset) if summary.board_compatible else None
        self._asset = asset
        self._asset_summary = summary
        self._missing_donor = missing_donor
        self._bin_bytes = None
        self._bin_info = None
        self._source_label = label
        self._reset_receipt()
        self.file_label.setText(label)
        self.file_label.setToolTip(label)
        origin = asset.source_identity or '未绑定特定设备'
        base = (
            f'NPZ 校正包 · 分辨率 {summary.width}×{summary.height} · 区域 {summary.region_count} 个 · '
            f'像素 {summary.pixel_count} 个（仿射 {summary.affine_count} / 插值 {summary.interpolate_count}） · '
            f'拟合域 {summary.domain} · 来源 {origin}'
        )
        if not summary.board_compatible:
            set_label_role(self.summary_label, 'statusWarning')
            self.summary_label.setText(base + f' · 不可转板端 .bin：{summary.board_blocker}')
        elif missing_donor is not None:
            set_label_role(self.summary_label, 'statusWarning')
            mx, my = missing_donor
            self.summary_label.setText(
                base + f' · 不可转板端 .bin：插值像素 ({mx}, {my}) 周围 16 像素内没有板端可用背景样本（请重新分析数据集以生成仿射补偿，或取消勾选超大纯插值区域）。'
            )
        else:
            set_label_role(self.summary_label, 'statusSuccess')
            self.summary_label.setText(base + ' · 可直接转换为板端 .bin 或上传。')
        self.domain_combo.setCurrentIndex(0)
        self._append_log(f'已加载校正包：{label}' if '像素' in label else f'已加载校正包：{label}（{summary.pixel_count} 像素）')
        self._update_controls()

    def load_file(self, path: Path) -> None:
        path = Path(path)
        suffix = path.suffix.lower()
        if path.is_symlink() or not path.is_file():
            raise ValueError('请选择有效的本地 .npz 或 .bin 文件。')
        if suffix == '.npz':
            asset = ff.load_asset(path)
            self.load_asset_object(asset, str(path))
            return
        if suffix == '.bin':
            blob = path.read_bytes()
            info = parse_region_table(blob)
            self._asset = None
            self._asset_summary = None
            self._missing_donor = None
            self._bin_bytes = blob
            self._bin_info = info
            self._source_label = str(path)
            self._reset_receipt()
            self.file_label.setText(str(path))
            self.file_label.setToolTip(str(path))
            idx = self.domain_combo.findData(info.board_y_domain)
            if idx >= 0:
                self.domain_combo.setCurrentIndex(idx)
            self.target_serial_edit.setText(info.serial)
            set_label_role(self.summary_label, 'statusSuccess')
            self.summary_label.setText(
                f'UVCRGN1 区域表 (.bin) · {info.width}×{info.height} · '
                f'条目 {info.entry_count}（仿射 {info.affine_count} / 插值 {info.interpolate_count}） · '
                f'Y 域 {info.board_y_domain} · 绑定序列号 {info.serial} · CRC32 0x{info.crc32:08x}'
            )
            self._append_log(f'已加载并校验 .bin 文件：{path}（序列号 {info.serial}，{info.entry_count} 条）')
            self._update_controls()
            return
        raise ValueError(f'不支持的文件格式：{path.suffix}（仅支持 .npz 和 .bin）。')

    def browse_file(self) -> None:
        if self._task is not None:
            return
        start = str(self.output_root.resolve()) if self.output_root.exists() else str(Path.cwd())
        name, _ = QFileDialog.getOpenFileName(
            self,
            '选择校正包 (.npz) 或区域表 (.bin)',
            start,
            '校正文件 (*.npz *.bin);;NPZ 校正包 (*.npz);;区域表 (*.bin)',
        )
        if not name:
            return
        try:
            self.load_file(Path(name))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, '文件无效', str(exc))
            self._append_log(f'打开文件失败：{exc}')

    def preview_npz(self) -> None:
        if self._asset is None:
            return
        dialog = ReplayDialog(self, self._asset, (), strict=False)
        dialog.exec()
        dialog.deleteLater()

    def export_bin(self) -> Path | None:
        if self._task is not None or self._asset is None:
            return None
        serial = self.target_serial_edit.text().strip()
        if not serial:
            QMessageBox.warning(self, '缺少目标序列号', '请先连接并选择 ADB 设备，或在「目标序列号」输入框填写目标设备的序列号。')
            return None
        default_path = str(self.output_root / 'regions_1920x1080.bin')
        name, _ = QFileDialog.getSaveFileName(self, '保存板端区域表 (.bin)', default_path, '区域表 (*.bin)')
        if not name:
            return None
        path = Path(name)
        if path.suffix.lower() != '.bin':
            path = path.with_suffix('.bin')
        domain = self.domain_combo.currentData() or 'decoded-full'
        try:
            blob, info = export_region_bin(self._asset, path, target_serial=serial, board_y_domain=domain)
            digest = hashlib.sha256(blob).hexdigest()
            self._append_log(
                f'已转换并保存 .bin：{path}\n'
                f'  条目 {info.entry_count}（仿射 {info.affine_count} / 插值 {info.interpolate_count}） · '
                f'Y 域 {info.board_y_domain} · 绑定序列号 {info.serial} · SHA-256 {digest[:16]}…'
            )
            return path
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, '转换 .bin 失败', str(exc))
            self._append_log(f'转换 .bin 失败：{exc}')
            return None

    def refresh_devices(self) -> None:
        if self._task is not None:
            return
        self._devices_loaded_once = True
        self.device_combo.clear()
        self._start_task('devices', self._adb.devices, '正在扫描在线 ADB 设备……')

    def upload_to_device(self) -> None:
        if self._task is not None:
            return
        device = self.device_combo.currentData()
        if not isinstance(device, Device):
            return
        self._reset_receipt()
        if self._asset is not None:
            asset = self._asset
            domain = self.domain_combo.currentData() or 'decoded-full'
            self._published_device = device
            self._start_task(
                'deploy',
                lambda: self._adb.deploy_npz(asset, device, board_y_domain=domain),
                f'正在转换并上传校正表到设备 {device.serial}（备份旧表 + SHA-256 回读校验）……',
            )
        elif self._bin_bytes is not None:
            blob = self._bin_bytes
            self._published_device = device
            self._start_task(
                'deploy',
                lambda: self._adb.deploy_region_binary(blob, device),
                f'正在校验并上传 .bin 到设备 {device.serial}（备份旧表 + SHA-256 回读校验）……',
            )

    def reload_camera_service(self) -> None:
        if self._task is not None or self._reload_stage != 'ready' or self._receipt is None or self._published_device is None:
            return
        hooks = self._preview_hooks_provider() if self._preview_hooks_provider is not None else None
        identity = self._asset.source_identity if self._asset is not None else None
        if hooks is not None:
            try:
                self._preview_token = hooks[0](identity)
            except (ValueError, RuntimeError, OSError) as exc:
                self._append_log(f'未重启视频服务：{exc}')
                return
        self._reload_stage = 'restarting'
        device, receipt = self._published_device, self._receipt
        self._start_task(
            'reload',
            lambda: self._adb.reload_camera(device, receipt),
            f'正在重启设备 {device.serial} 的视频应用以加载新校正表……',
        )

    def _device_changed(self) -> None:
        device = self.device_combo.currentData()
        if isinstance(device, Device) and self._bin_info is None:
            self.target_serial_edit.setText(device.serial)
        self._update_controls()

    def _reset_receipt(self) -> None:
        self._receipt = None
        self._published_device = None
        self._reload_stage = None
        self.reload_button.hide()

    def _start_task(self, kind: str, action, status_message: str) -> None:
        self._task_kind = kind
        self._append_log(status_message)
        self._task = _Task(self, action)
        self._task.finished.connect(self._on_task_finished)
        self.busy_changed.emit(True)
        self._update_controls()
        self._task.start()

    def _on_task_finished(self) -> None:
        task = self._task
        kind = self._task_kind
        self._task = None
        self._task_kind = ''
        try:
            if kind == 'devices':
                if task.error:
                    self._append_log(f'扫描设备失败：{task.error}')
                else:
                    devices = task.result or []
                    for dev in devices:
                        label = f'{dev.serial}  ({dev.details})' if dev.details else dev.serial
                        self.device_combo.addItem(label, dev)
                    if devices:
                        self.device_combo.setCurrentIndex(0)
                        self._append_log(f'发现 {len(devices)} 台在线设备，已自动选中 {devices[0].serial}。')
                    else:
                        self._append_log('未发现已授权的在线 ADB 设备，请检查 USB 连接或驱动；仍可手动填写序列号离线导出 .bin。')
            elif kind == 'deploy':
                if task.error:
                    self._published_device = None
                    self._append_log(f'上传失败：\n{task.error}')
                    QMessageBox.warning(self, '上传失败', task.error)
                elif isinstance(task.result, Receipt):
                    self._receipt = task.result
                    self._append_log(
                        f'上传并回读校验成功！\n'
                        f'  设备：{self._receipt.serial}\n'
                        f'  目标：{self._receipt.target}\n'
                        f'  SHA-256：{self._receipt.sha256}\n'
                        f'{self._receipt.recovery()}'
                    )
                    if self._published_device is not None:
                        self._reload_stage = 'checking'
                        device, receipt = self._published_device, self._receipt
                        task.deleteLater()
                        self._start_task(
                            'check_reload',
                            lambda: self._adb.check_reload(device, receipt),
                            '正在只读核对设备是否支持在线重载视频服务……',
                        )
                        return
            elif kind == 'check_reload':
                if task.error:
                    self._reload_stage = 'unavailable'
                    self._append_log(f'设备不支持一键重载或条件未满足：{task.error}（可手动断电重连使新表生效）')
                else:
                    self._reload_stage = 'ready'
                    self._append_log('设备支持在线重载视频服务，可点击「重载相机服务」立即生效（会短暂中断视频流）。')
            elif kind == 'reload':
                self._reload_stage = 'done'
                hooks = self._preview_hooks_provider() if self._preview_hooks_provider is not None else None
                if task.error:
                    note = f'重载未确认：{task.error}（未回滚文件，请核实后手动重连预览）'
                else:
                    note = '视频服务已重新启动。'
                    if hooks is not None and self._preview_token is not None:
                        try:
                            note += hooks[1](self._preview_token)
                        except (ValueError, RuntimeError, OSError) as exc:
                            note += f' 未自动恢复预览：{exc}'
                if hooks is not None:
                    hooks[2]()
                self._preview_token = None
                self._append_log(note)
        finally:
            if task is not None:
                task.deleteLater()
            self.busy_changed.emit(self._task is not None)
            self._update_controls()

    def _on_preview_feedback(self, message: str) -> None:
        if self._reload_stage == 'done':
            self._append_log(message)

    def _append_log(self, message: str) -> None:
        self.log_output.appendPlainText(message)

    def _update_controls(self) -> None:
        idle = self._task is None
        is_npz = self._asset is not None
        is_bin = self._bin_bytes is not None and self._bin_info is not None
        board_ok = bool(self._asset_summary and self._asset_summary.board_compatible and self._missing_donor is None)
        device = self.device_combo.currentData()
        has_device = isinstance(device, Device)

        self.open_file_button.setEnabled(idle)
        self.preview_npz_button.setEnabled(idle and is_npz)
        self.refresh_button.setEnabled(idle)
        self.device_combo.setEnabled(idle and self.device_combo.count() > 0)

        self.domain_combo.setEnabled(idle and is_npz)
        self.target_serial_edit.setEnabled(idle and is_npz)
        self.target_serial_edit.setReadOnly(is_bin)

        self.export_bin_button.setEnabled(
            idle and is_npz and board_ok and bool(self.target_serial_edit.text().strip())
        )
        can_upload_npz = is_npz and board_ok and has_device
        can_upload_bin = is_bin and has_device and self._bin_info.serial == device.serial
        self.upload_button.setEnabled(idle and (can_upload_npz or can_upload_bin))

        show_reload = self._reload_stage == 'ready'
        self.reload_button.setVisible(show_reload)
        self.reload_button.setEnabled(idle and show_reload)

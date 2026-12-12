"""Relix runs in a native window, with a local renderer and image pipeline."""
import base64
import gzip
from io import BytesIO
import json
import os
from shutil import copyfile
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    from relix_runtime import start

    start()

from PIL import Image, ImageOps
from PySide6.QtCore import QByteArray, QObject, QProcess, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPalette, QPixmap, QShortcut
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox,
    QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget,
)

from relix_preview import ROOT, blob_mesh

RENDERER = ROOT / "Relix" / "src" / "atherium" / "renderer.html"
LOADING_MESH = ROOT / "Relix" / "assets" / "white-hole.mesh.json.gz"
STYLES = """
QWidget { color: #f1f1f1; font-size: 14px; }
QMainWindow, QWidget#relixPanel { background: #000; }
QFrame#workspaceTabs { border-top: 1px solid #272729; background: #000; }
QLabel#workspaceTitle { font-size: 14px; }
QFrame#composerShell {
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #2c2e30,stop:.50 #292b2d,stop:1 #202021);
}
QLineEdit#composerInput {
    border: 0; padding: 0; background: transparent; font-size: 15px;
    selection-background-color: #656569; selection-color: #fff;
}
QLabel#attachmentPreview { background: #141415; border: 1px solid #4b4b4d; border-radius: 4px; }
QPushButton, QComboBox { border: 0; border-radius: 4px; padding: 6px 9px; background: #242426; }
QPushButton:hover { background: #343436; }
QPushButton#panelIcon { padding: 0; background: transparent; }
QPushButton#panelIcon:hover, QPushButton#panelIcon:focus { background: #38383b; }
QPushButton#panelIcon:pressed { background: #505054; }
QPushButton#panelIcon::menu-indicator { width: 0; image: none; }
QLabel#status, QLabel#settingValue { color: #a0a0a4; }
QDialog, QMenu, QListWidget { background: #181819; }
QMenu::item { padding: 7px 22px; }
QMenu::item:selected { background: #343436; }
QListWidget { border: 1px solid #292929; }
QListWidget::item { padding: 6px; }
QListWidget::item:selected { background: #545457; color: #fff; }
QSlider::groove:horizontal { height: 3px; background: #424244; border-radius: 1px; }
QSlider::sub-page:horizontal { background: #9b9b9c; border-radius: 1px; }
QSlider::handle:horizontal { width: 13px; background: #f3f3f3; margin: -5px 0; border-radius: 6px; }
QSlider::handle:horizontal:disabled { background: #777; }
"""

ICON_PATHS = {
    "info": '<circle cx="12" cy="12" r="8.5"/><path d="M12 10.5v5.5m-1.5 0h3m-1.5-8.3v.1"/>',
    "pencil": '<path d="m4.5 19.5 4.5-1 10-10-3.5-3.5-10 10-1 4.5Zm9-12.5 3.5 3.5"/>',
    "download": '<path d="M12 4v12m-5-5 5 5 5-5M5 20h14"/>',
    "close": '<path d="m6 6 12 12M18 6 6 18"/>',
    "search": '<circle cx="10.5" cy="10.5" r="5.7"/><path d="m15 15 4.8 4.8"/>',
    "add": '<path d="M12 5v14M5 12h14"/>',
    "chevron": '<path d="m5 15 7-6 7 6"/>',
    "stop": '<circle cx="12" cy="12" r="12" fill="#fff" stroke="none"/><rect x="8.3" y="8.3" width="7.4" height="7.4" rx="1" fill="#000" stroke="none"/>',
    "send": '<path d="M12 19.4V4.6m-5.6 5.8L12 4.6l5.6 5.8"/>',
    "gear": '<path d="m10.5 3-.7 2.6-1.7.8-2.4-1.2-2 2 1.2 2.4-.8 1.7-2.6.7v2.7l2.6.7.8 1.7-1.2 2.4 2 2 2.4-1.2 1.7.8.7 2.6h2.8l.7-2.6 1.7-.8 2.4 1.2 2-2-1.2-2.4.8-1.7 2.6-.7V12l-2.6-.7-.8-1.7 1.2-2.4-2-2-2.4 1.2-1.7-.8-.7-2.6z" transform="translate(1.2 0) scale(.9)"/><circle cx="12" cy="12" r="3.1"/>',
}


def panel_icon(name):
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="#ededed" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">{ICON_PATHS[name]}</svg>'
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    pixels = QPixmap(40, 40)
    pixels.setDevicePixelRatio(2)
    pixels.fill(Qt.transparent)
    painter = QPainter(pixels)
    renderer.render(painter, QRectF(0, 0, 20, 20))
    painter.end()
    return QIcon(pixels)


class Task(QObject):
    phase = Signal(object)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, job, parent):
        super().__init__(parent)
        self.directory = TemporaryDirectory(prefix="relix-job-")
        self.folder = Path(self.directory.name)
        self.request = self.folder / "job.json"
        self.request.write_text(json.dumps(job), encoding="utf-8")
        self.result = None
        self.error = ""
        self.cancelled = False
        self.process = QProcess(self)
        self.process.readyReadStandardOutput.connect(self.read_events)
        self.process.readyReadStandardError.connect(self.process.readAllStandardError)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_error)

    def start(self):
        self.process.start(sys.executable, ["-E", "-s", str(ROOT / "relix_worker.py"), str(self.request)])

    def read_events(self):
        while self.process.canReadLine():
            line = bytes(self.process.readLine())
            if self.cancelled:
                continue
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if "phase" in event:
                self.phase.emit(event)
            elif "result" in event:
                self.result = event["result"]
            elif "error" in event:
                self.error = event["error"]

    def finished(self, code, _status):
        self.read_events()
        try:
            if not self.cancelled:
                if code == 0 and self.result is not None:
                    self.completed.emit(self.result)
                else:
                    self.failed.emit(self.error or "The background task stopped. Try again.")
        finally:
            self.cleanup()

    def process_error(self, error):
        if error == QProcess.FailedToStart:
            try:
                if not self.cancelled:
                    self.failed.emit(self.process.errorString())
            finally:
                self.cleanup()

    def cancel(self, closing=False):
        self.cancelled = True
        if self.process.state() != QProcess.NotRunning:
            self.process.kill()
            if closing:
                self.process.waitForFinished(200)

    def cleanup(self):
        self.directory.cleanup()
        self.deleteLater()


class Preview(QWebEngineView):
    failed = Signal(str)
    shown = Signal(int)

    def __init__(self):
        super().__init__()
        self.ready = False
        self.pending = []
        self.probes = 0
        self.generation = 0
        self.sequence = 0
        self.waiting = None
        self.show_timer = QTimer(self)
        self.show_timer.setSingleShot(True)
        self.show_timer.timeout.connect(self.check_shown)
        self.settings().setAttribute(QWebEngineSettings.LocalContentCanAccessRemoteUrls, False)
        self.settings().setAttribute(QWebEngineSettings.LocalContentCanAccessFileUrls, False)
        self.page().setBackgroundColor(QColor("#000000"))
        self.setContextMenuPolicy(Qt.NoContextMenu)
        self.loadFinished.connect(self._loaded)
        self.renderProcessTerminated.connect(lambda *_: self.fail("The preview renderer stopped."))
        self.load(QUrl.fromLocalFile(str(RENDERER)))

    def _loaded(self, ok):
        if ok:
            self._probe()
        else:
            self.fail("Relix could not open its local renderer.")

    def _probe(self):
        generation = self.generation
        self.page().runJavaScript(
            "JSON.stringify({ready:!!window.rendererReady,error:window.rendererError||''})",
            lambda value: self._check(generation, value),
        )

    def _check(self, generation, value):
        if generation != self.generation:
            return
        status = json.loads(value) if value else {}
        if status.get("ready"):
            self.ready = True
            self.page().runJavaScript("window.setMesh(" + json.dumps(blob_mesh().payload()) + ")")
            for token, scene in self.pending:
                self.present(token, scene)
            self.pending.clear()
        elif status.get("error") or self.probes >= 20:
            self.fail(status.get("error") or "The preview needs a working WebGL 2 graphics context.")
        else:
            self.probes += 1
            QTimer.singleShot(100, self._probe)

    def fail(self, message):
        self.ready = False
        self.failed.emit(message)

    def reset(self):
        self.generation += 1
        self.pending.clear()
        self.waiting = None
        self.show_timer.stop()
        self.ready = False
        self.probes = 0
        self.reload()

    def send(self, payload):
        return self.send_json(json.dumps(payload, separators=(",", ":")))

    def send_json(self, scene):
        self.sequence += 1
        token = self.sequence
        if self.ready:
            self.present(token, scene)
        else:
            self.pending.append((token, scene))
        return token

    def present(self, token, scene):
        self.page().runJavaScript(f"window.presentScene({scene},{token})")

    def watch(self, token):
        self.waiting = token
        self.show_timer.start(100)

    def check_shown(self):
        token = self.waiting
        if token is not None:
            self.page().runJavaScript(
                "JSON.stringify({shown:window.shownScene ?? 0,error:window.rendererError||''})",
                lambda value: self.show_checked(token, value),
            )

    def show_checked(self, token, value):
        if token != self.waiting:
            return
        state = json.loads(value) if value else {}
        if state.get("error"):
            self.fail(state["error"])
        elif state.get("shown", 0) >= token:
            self.waiting = None
            self.shown.emit(token)
        else:
            self.show_timer.start(100)


class RelixWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Relix")
        self.resize(560, 790)
        self.setMinimumSize(380, 530)
        self.mode = "Search"
        self.attachment = None
        self.glb = None
        self.export_folder = None
        self.frames = {}
        self.task = None
        self.rendering = None
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self.task_timed_out)

        main = QWidget(objectName="relixPanel")
        self.setCentralWidget(main)
        layout = QVBoxLayout(main)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        tabs = QFrame(objectName="workspaceTabs")
        tab_row = QHBoxLayout(tabs)
        tab_row.setContentsMargins(20, 6, 20, 4)
        tab_row.addWidget(QLabel("Relix", objectName="workspaceTitle"))
        tab_row.addWidget(self.icon_button("close", "Close Relix", self.close))
        tab_row.addStretch()
        layout.addWidget(tabs)

        header = QHBoxLayout()
        header.setContentsMargins(6, 0, 8, 0)
        self.history = self.icon_button("pencil", "Pipeline stages", self.show_stages)
        self.history.hide()
        header.addWidget(self.history)
        header.addWidget(self.icon_button("info", "About the preview", self.show_info))
        header.addStretch()
        self.export = self.icon_button("download", "Download GLB", self.download)
        self.export.hide()
        header.addWidget(self.export)
        layout.addLayout(header)

        self.preview = Preview()
        layout.addWidget(self.preview, 1)
        footer = QVBoxLayout()
        footer.setContentsMargins(18, 0, 18, 8)
        footer.setSpacing(6)
        self.results = QListWidget()
        self.results.setMaximumHeight(150)
        self.results.itemActivated.connect(self.select_relic)
        self.results.itemClicked.connect(self.select_relic)
        self.results.hide()
        footer.addWidget(self.results)

        self.status = QLabel(objectName="status", wordWrap=True)
        self.status.hide()
        self.preview.failed.connect(self.preview_error)
        self.preview.shown.connect(self.render_finished)
        footer.addWidget(self.status)
        self.mode_button = self.icon_button("chevron", "Choose Search or Create")
        menu = QMenu(self.mode_button)
        for mode in ("Search", "Create"):
            menu.addAction(mode, lambda _checked=False, selected=mode: self.choose_mode(selected))
        self.mode_button.setMenu(menu)
        footer.addWidget(self.mode_button, 0, Qt.AlignRight)

        shell = QFrame(objectName="composerShell")
        shell.setMinimumHeight(76)
        composer = QHBoxLayout(shell)
        composer.setContentsMargins(12, 10, 12, 10)
        composer.setSpacing(7)
        self.search_icon = QLabel()
        self.search_icon.setFixedWidth(31)
        self.search_icon.setAlignment(Qt.AlignCenter)
        self.search_icon.setPixmap(panel_icon("search").pixmap(QSize(20, 20)))
        composer.addWidget(self.search_icon)
        self.add = self.icon_button("add", "Add image", self.add_image)
        composer.addWidget(self.add)
        self.attachment_preview = QLabel(objectName="attachmentPreview")
        self.attachment_preview.setAlignment(Qt.AlignCenter)
        self.attachment_preview.setFixedSize(48, 48)
        self.attachment_preview.hide()
        composer.addWidget(self.attachment_preview)
        self.input = QLineEdit(objectName="composerInput")
        palette = self.input.palette()
        palette.setColor(QPalette.PlaceholderText, QColor("#9c9c9e"))
        self.input.setPalette(palette)
        self.input.returnPressed.connect(self.send_from_input)
        composer.addWidget(self.input, 1)
        self.settings_button = self.icon_button("gear", "Depth and isolation settings", self.show_settings)
        composer.addWidget(self.settings_button)
        self.send = self.icon_button("send", "Search Relics", self.submit)
        self.send_icon = self.send.icon()
        self.stop_icon = panel_icon("stop")
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self.cancel_task)
        composer.addWidget(self.send)
        footer.addWidget(shell)
        layout.addLayout(footer)
        self.settings = {"isolate_subject": True, "seg_model": "u2netp",
                         "mask_threshold": .25, "depth_scale": .40}
        self.choose_mode("Search")

    @staticmethod
    def button(label, name, action=None):
        button = QPushButton(label)
        button.setAccessibleName(name)
        button.setToolTip(name)
        if action is not None:
            button.clicked.connect(action)
        return button

    @classmethod
    def icon_button(cls, icon, name, action=None):
        button = cls.button("", name, action)
        button.setObjectName("panelIcon")
        button.setIcon(panel_icon(icon))
        button.setIconSize(QSize(20, 20))
        button.setFixedSize(34, 34)
        return button

    def set_status(self, message):
        self.status.setText(message)
        self.status.setVisible(bool(message))

    def choose_mode(self, mode):
        self.mode = mode
        self.mode_button.setToolTip(f"{mode} · choose Search or Create")
        creating = mode == "Create"
        self.input.setPlaceholderText(
            "Describe your 3D asset and attach a reference image" if creating else "Search products — try T-shirt")
        self.search_icon.setVisible(not creating)
        self.add.setVisible(creating)
        self.attachment_preview.setVisible(creating and self.attachment is not None)
        self.results.setVisible(not creating and self.results.count() > 0)
        self.update_send()

    def busy(self):
        return self.task is not None or self.rendering is not None

    def update_send(self):
        busy = self.busy()
        name = ("Stop current task" if busy else
                "Create 3D asset" if self.mode == "Create" else "Search Relics")
        self.send.setIcon(self.stop_icon if busy else self.send_icon)
        self.send.setIconSize(QSize(30, 30) if busy else QSize(20, 20))
        self.send.setAccessibleName(name)
        self.send.setToolTip(name + " (Esc)" if busy else name)
        self.send.setEnabled(busy or self.mode == "Search" or self.attachment is not None)
        self.add.setEnabled(not busy)

    def show_info(self):
        QMessageBox.information(self, "Relix", "Drag to orbit. Control-scroll to zoom. "
                                "Image-created meshes have a textured front and a liquid backing in the preview.")

    def add_image(self):
        name, _ = QFileDialog.getOpenFileName(
            self, "Add reference image", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)")
        if name:
            self.attach_image(Path(name))

    def attach_image(self, path):
        try:
            with Image.open(path) as image:
                image.draft("RGB", (88, 88))
                image.thumbnail((88, 88), Image.Resampling.LANCZOS)
                thumbnail = ImageOps.exif_transpose(image).convert("RGBA")
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            self.set_status(f"Could not open {path.name}: {error}")
            return
        with BytesIO() as buffer:
            thumbnail.save(buffer, format="PNG")
            pixmap = QPixmap()
            pixmap.loadFromData(buffer.getvalue(), "PNG")
        pixmap.setDevicePixelRatio(2)
        self.attachment = path
        self.attachment_preview.setPixmap(pixmap)
        self.attachment_preview.setToolTip(path.name)
        self.attachment_preview.setAccessibleName(f"Attached image {path.name}")
        self.attachment_preview.setVisible(self.mode == "Create")
        self.set_status("")
        self.update_send()

    def show_settings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Create settings")
        layout = QFormLayout(dialog)
        isolate = QCheckBox("Isolate subject")
        isolate.setChecked(self.settings["isolate_subject"])
        layout.addRow(isolate)
        masker = QComboBox()
        masker.addItem("U²-NetP", "u2netp")
        masker.addItem("IS-Net", "isnet")
        masker.setCurrentIndex(masker.findData(self.settings["seg_model"]))
        layout.addRow("Isolation model", masker)
        mask, mask_row = self.setting_slider("Mask threshold", .05, .85)
        depth, depth_row = self.setting_slider("Depth", .10, 1.)
        mask.setValue(round(self.settings["mask_threshold"] / .05))
        depth.setValue(round(self.settings["depth_scale"] / .05))
        layout.addRow("Mask threshold", mask_row)
        layout.addRow("Depth", depth_row)
        masker.setEnabled(isolate.isChecked())
        mask_row.setEnabled(isolate.isChecked())
        isolate.toggled.connect(masker.setEnabled)
        isolate.toggled.connect(mask_row.setEnabled)
        layout.addRow(self.button("Done", "Apply settings", dialog.accept))
        if dialog.exec():
            self.settings = {"isolate_subject": isolate.isChecked(), "seg_model": masker.currentData(),
                             "mask_threshold": round(mask.value() * .05, 2),
                             "depth_scale": round(depth.value() * .05, 2)}

    @staticmethod
    def setting_slider(title, low, high):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        slider = QSlider(Qt.Horizontal)
        slider.setAccessibleName(title)
        slider.setRange(round(low / .05), round(high / .05))
        slider.setMinimumWidth(170)
        value = QLabel(f"{low:.2f}", objectName="settingValue")
        value.setFixedWidth(35)
        slider.valueChanged.connect(lambda step: value.setText(f"{step * .05:.2f}"))
        layout.addWidget(slider)
        layout.addWidget(value)
        return slider, row

    def send_from_input(self):
        if not self.busy():
            self.submit()

    def submit(self):
        if self.busy():
            self.cancel_task()
        elif self.mode == "Search":
            self.search_relics()
        elif self.attachment is not None:
            self.create_asset()

    def start(self, job, finished, timeout):
        try:
            task = Task(job, self)
        except OSError as error:
            self.set_status(str(error))
            return
        self.task = task
        task.phase.connect(lambda event: self.show_phase(task, event))
        task.completed.connect(lambda result: self.task_finished(task, result, finished))
        task.failed.connect(lambda error: self.task_failed(task, error))
        self.deadline.start(timeout)
        self.update_send()
        task.start()

    def task_finished(self, task, result, finished):
        if task is not self.task:
            return
        self.deadline.stop()
        self.task = None
        try:
            finished(task.folder, result)
        except (OSError, ValueError) as error:
            self.set_status(str(error))
        self.update_send()

    def task_failed(self, task, error):
        if task is self.task:
            self.abort_task(error)

    def task_timed_out(self):
        if self.rendering is not None:
            self.abort_task("The preview took too long. Try again.")
        else:
            self.abort_task("The task took too long and was stopped. Try again.")

    def preview_error(self, error):
        if self.busy():
            self.abort_task(error)
        else:
            self.set_status(error)

    def cancel_task(self):
        if self.busy():
            self.abort_task("Stopped.")

    def abort_task(self, message, *, closing=False):
        self.deadline.stop()
        task, self.task = self.task, None
        rendering, self.rendering = self.rendering, None
        if task is not None:
            task.cancel(closing)
        if rendering is not None and rendering[2]:
            self.clear_export()
        if not closing:
            self.preview.reset()
            self.set_status(message)
            self.update_send()

    def create_asset(self):
        path = self.attachment
        self.attachment = None
        self.attachment_preview.clear()
        self.attachment_preview.setToolTip("")
        self.attachment_preview.setAccessibleName("")
        self.attachment_preview.hide()
        self.frames.clear()
        self.history.hide()
        self.export.hide()
        self.clear_export()
        self.set_status("Preparing image…")
        self.start({"kind": "create", "source": str(path), "settings": self.settings.copy()},
                   self.show_glb, 300_000)

    def show_phase(self, task, event):
        if task is not self.task:
            return
        name = event["phase"]
        scene = (task.folder / event["scene"]).read_text(encoding="utf-8")
        self.preview.send_json(scene)
        self.set_status({"Input": "Preparing isolation…", "Isolation": "Estimating depth…",
                         "Depth": "Building the mesh…"}.get(name, name))
        if event["image"]:
            self.frames[name] = (task.folder / event["image"]).read_bytes()
        elif name == "Input":
            self.frames[name] = base64.b64decode(json.loads(scene)["texture"].split(",", 1)[1])

    def clear_export(self):
        self.glb = None
        if self.export_folder is not None:
            self.export_folder.cleanup()
            self.export_folder = None

    def show_glb(self, folder, result):
        self.export_folder = TemporaryDirectory(prefix="relix-export-")
        self.glb = (folder / result["glb"]).replace(Path(self.export_folder.name) / "asset.glb")
        self.asset_name = result["title"]
        self.finish_render(folder, result, "Ready to orbit · GLB available to download", True)

    def finish_render(self, folder, result, status, downloadable=False):
        token = self.preview.send_json((folder / result["scene"]).read_text(encoding="utf-8"))
        self.rendering = (token, status, downloadable)
        self.set_status("Opening preview…")
        self.deadline.start(20_000)
        self.preview.watch(token)

    def render_finished(self, token):
        if self.rendering is None or token != self.rendering[0]:
            return
        _, status, downloadable = self.rendering
        self.rendering = None
        self.deadline.stop()
        if downloadable:
            self.export.show()
            self.history.setVisible(bool(self.frames))
        self.set_status(status)
        self.update_send()

    def download(self):
        if not self.glb:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save GLB", self.asset_name + ".glb", "GLB files (*.glb)")
        if path:
            destination = Path(path)
            if destination.suffix.lower() != ".glb":
                destination = destination.with_name(destination.name + ".glb")
            try:
                copyfile(self.glb, destination)
            except OSError as error:
                self.set_status(str(error))

    def show_stages(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Pipeline stages")
        dialog.resize(530, 650)
        layout = QVBoxLayout(dialog)
        content = QWidget()
        scenes = QVBoxLayout(content)
        for name, png in self.frames.items():
            scenes.addWidget(QLabel(name))
            image = QPixmap()
            if image.loadFromData(png, "PNG"):
                view = QLabel()
                view.setAlignment(Qt.AlignCenter)
                view.setPixmap(image.scaled(460, 340, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                scenes.addWidget(view)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        layout.addWidget(scroll)
        layout.addWidget(self.button("Download GLB", "Download final GLB", self.download))
        dialog.exec()

    def search_relics(self):
        self.set_status("Searching the Relix library…")
        self.start({"kind": "search", "query": self.input.text().strip()}, self.show_results, 20_000)

    def show_results(self, folder, result):
        rows = json.loads((folder / result["rows"]).read_text(encoding="utf-8"))
        self.results.clear()
        for row in rows:
            self.results.addItem(row["name"])
            self.results.item(self.results.count() - 1).setData(Qt.UserRole, row)
        self.results.setVisible(self.mode == "Search" and bool(rows))
        self.set_status(f"{len(rows)} matching Relics" if rows else "No matching Relics.")

    def select_relic(self, row):
        if self.busy():
            return
        product = row.data(Qt.UserRole)
        if not product["has_mesh"] and not product["has_image"]:
            self.set_status("This Relic has no local preview in the bundled catalog.")
            return
        self.set_status(f"Loading {row.text()}…")
        with gzip.open(LOADING_MESH, "rt") as source:
            self.preview.send({**json.load(source), "loadingSpin": True})
        self.start({"kind": "relic", "product": product}, self.show_relic, 30_000)

    def show_relic(self, folder, result):
        self.finish_render(folder, result, result["title"])

    def closeEvent(self, event):
        if self.busy():
            self.abort_task("", closing=True)
        self.clear_export()
        super().closeEvent(event)


def main():
    app = QApplication([])
    app.setApplicationName("Relix")
    app.setStyle("Fusion")
    palette = app.palette()
    palette.setColor(QPalette.Highlight, QColor("#57575b"))
    palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    palette.setColor(QPalette.Accent, QColor("#d0d0d2"))
    app.setPalette(palette)
    app.setStyleSheet(STYLES)
    window = RelixWindow()
    if os.environ.get("RELIX_REMOTE_WINDOW"):
        window.showFullScreen()
    else:
        window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

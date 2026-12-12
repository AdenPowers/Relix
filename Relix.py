"""Relix runs in a native window, with a local renderer and image pipeline."""
import base64
import gzip
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    from relix_runtime import start

    start()

from PIL import Image
from PySide6.QtCore import QByteArray, QObject, QRectF, QSize, QRunnable, QThreadPool, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox,
    QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget,
)

from relix_preview import ROOT, blob_mesh, glb_scene, image_payload, open_image
from atherium.catalog import Catalog, SEED_SUFFIXES

RENDERER = ROOT / "Relix" / "src" / "atherium" / "renderer.html"
LOADING_MESH = ROOT / "Relix" / "assets" / "white-hole.mesh.json.gz"
PRODUCT_IMAGES = ROOT / "Relix" / "library" / "images"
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


class TaskSignals(QObject):
    phase = Signal(str, object, object)
    done = Signal(object)
    failed = Signal(str)


class Task(QRunnable):
    def __init__(self, function):
        super().__init__()
        self.function = function
        self.signals = TaskSignals()

    def run(self):
        try:
            result = self.function(self.signals.phase.emit)
        except Exception as error:
            self.signals.failed.emit(str(error))
        else:
            self.signals.done.emit(result)


class Preview(QWebEngineView):
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self.ready = False
        self.pending = []
        self.probes = 0
        self.settings().setAttribute(QWebEngineSettings.LocalContentCanAccessRemoteUrls, False)
        self.settings().setAttribute(QWebEngineSettings.LocalContentCanAccessFileUrls, False)
        self.page().setBackgroundColor(QColor("#000000"))
        self.setContextMenuPolicy(Qt.NoContextMenu)
        self.loadFinished.connect(self._loaded)
        self.renderProcessTerminated.connect(lambda *_: self.failed.emit("The preview renderer stopped."))
        self.load(QUrl.fromLocalFile(str(RENDERER)))

    def _loaded(self, ok):
        if ok:
            self._probe()
        else:
            self.failed.emit("Relix could not open its local renderer.")

    def _probe(self):
        self.page().runJavaScript(
            "JSON.stringify({ready:!!window.rendererReady,error:window.rendererError||''})",
            self._check,
        )

    def _check(self, value):
        status = json.loads(value) if value else {}
        if status.get("ready"):
            self.ready = True
            self.send(blob_mesh().payload())
            for payload in self.pending:
                self.send(payload)
            self.pending.clear()
        elif status.get("error") or self.probes >= 20:
            self.failed.emit(status.get("error") or "The preview needs a working WebGL 2 graphics context.")
        else:
            self.probes += 1
            QTimer.singleShot(100, self._probe)

    def send(self, payload):
        if self.ready:
            self.page().runJavaScript("window.presentScene(" + json.dumps(payload, separators=(",", ":")) + ")")
        else:
            self.pending.append(payload)


class RelixWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Relix")
        self.resize(560, 790)
        self.setMinimumSize(380, 530)
        self.mode = "Search"
        self.attachment = None
        self.glb = None
        self.frames = {}
        self.loading_relic = False
        self.pipeline = None
        self.task = None
        self.cache = TemporaryDirectory(prefix="relix-catalog-")
        self.catalog = None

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
        self.preview.failed.connect(self.set_status)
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
        self.input.returnPressed.connect(self.submit)
        composer.addWidget(self.input, 1)
        self.settings_button = self.icon_button("gear", "Depth and isolation settings", self.show_settings)
        composer.addWidget(self.settings_button)
        self.send = self.icon_button("send", "Search Relics", self.submit)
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
        self.send.setAccessibleName("Create 3D asset" if creating else "Search Relics")
        self.results.setVisible(not creating and self.results.count() > 0)
        self.update_send()

    def update_send(self):
        self.send.setEnabled(self.task is None and (self.mode == "Search" or self.attachment is not None))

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
            image = open_image(path)
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            self.set_status(f"Could not open {path.name}: {error}")
            return
        thumbnail = image.copy()
        thumbnail.thumbnail((88, 88), Image.Resampling.LANCZOS)
        with BytesIO() as buffer:
            thumbnail.save(buffer, format="PNG")
            pixmap = QPixmap()
            pixmap.loadFromData(buffer.getvalue(), "PNG")
        pixmap.setDevicePixelRatio(2)
        self.attachment = (path, image)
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

    def submit(self):
        if self.task is not None:
            return
        if self.mode == "Search":
            self.search_relics()
        elif self.attachment is not None:
            self.create_asset()

    def start(self, function, finished):
        self.task = Task(function)
        self.task.signals.phase.connect(self.show_phase)
        self.task.signals.done.connect(self.idle)
        self.task.signals.done.connect(finished)
        self.task.signals.failed.connect(self.report_error)
        self.update_send()
        self.add.setEnabled(False)
        QThreadPool.globalInstance().start(self.task)

    def idle(self, *_):
        self.task = None
        self.add.setEnabled(True)
        self.update_send()

    def report_error(self, error):
        self.idle()
        if self.loading_relic:
            self.loading_relic = False
            self.preview.send(blob_mesh().payload())
        self.set_status(error)

    def create_asset(self):
        path, image = self.attachment
        settings = self.settings.copy()
        self.attachment = None
        self.attachment_preview.clear()
        self.attachment_preview.setToolTip("")
        self.attachment_preview.setAccessibleName("")
        self.attachment_preview.hide()
        self.frames.clear()
        self.history.hide()
        self.export.hide()
        self.glb = None
        self.set_status("Preparing image…")

        def create(phase):
            phase("Input", image_payload("Input", image), None)
            from pipeline import DepthToMeshPipeline
            if self.pipeline is None:
                self.pipeline = DepthToMeshPipeline()

            def progress(title, encoded):
                png = base64.b64decode(encoded)
                with Image.open(BytesIO(png)) as stage:
                    phase(title, image_payload(title, stage), png)

            # Feed the pipeline the same orientation shown in the reference preview.
            with TemporaryDirectory(prefix="relix-input-") as folder:
                normalized = Path(folder) / "input.png"
                image.save(normalized)
                output = self.pipeline.compile_mesh(str(normalized), progress=progress, **settings)
            binary = output["mesh"].export(file_type="glb")
            cutout = base64.b64decode(output["stage1_cutout_b64"])
            with Image.open(BytesIO(cutout)) as isolation:
                scene = glb_scene(binary, path.stem, backing_mask=isolation.getchannel("A"))
            return binary, scene, path.stem

        self.start(create, self.show_glb)

    def show_phase(self, name, scene, png):
        self.preview.send(scene)
        self.set_status({"Input": "Preparing isolation…", "Isolation": "Estimating depth…",
                             "Depth": "Building the mesh…"}.get(name, name))
        if png is not None:
            self.frames[name] = png
        elif name == "Input":
            self.frames[name] = base64.b64decode(scene["texture"].split(",", 1)[1])

    def show_glb(self, result):
        self.glb, scene, self.asset_name = result
        self.preview.send(scene)
        self.export.show()
        self.history.setVisible(bool(self.frames))
        self.set_status("Ready to orbit · GLB available to download")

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
                destination.write_bytes(self.glb)
            except OSError as error:
                self.report_error(str(error))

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
        query = self.input.text().strip()
        self.set_status("Searching the Relix library…")

        def search(_phase):
            if self.catalog is None:
                self.catalog = Catalog(self.cache.name)
            return self.catalog.search(query)

        self.start(search, self.show_results)

    def show_results(self, rows):
        self.results.clear()
        for row in rows:
            self.results.addItem(row["name"])
            self.results.item(self.results.count() - 1).setData(Qt.UserRole, row)
        self.results.setVisible(self.mode == "Search" and bool(rows))
        self.set_status(f"{len(rows)} matching Relics" if rows else "No matching Relics.")

    def select_relic(self, row):
        if self.task:
            return
        product = row.data(Qt.UserRole)
        product_id = product["id"]
        has_mesh = any(Path(name).name.startswith(f"{product_id}_") and name.endswith(SEED_SUFFIXES)
                       for name in self.catalog.entries)
        image_url = product.get("image") or ""
        image_path = PRODUCT_IMAGES / (sha256(image_url.encode()).hexdigest() + ".png")
        if not has_mesh and not image_path.is_file():
            self.set_status("This Relic has no local preview in the bundled catalog.")
            return
        self.set_status(f"Loading {row.text()}…")
        self.loading_relic = True
        with gzip.open(LOADING_MESH, "rt") as source:
            self.preview.send({**json.load(source), "loadingSpin": True})

        def find(_phase):
            if not has_mesh:
                return image_payload(row_title, open_image(image_path))
            _asset, payload, _details = self.catalog.asset(product_id)
            return payload

        row_title = row.text()
        self.start(find, self.show_relic)

    def show_relic(self, payload):
        self.loading_relic = False
        self.preview.send(payload)
        self.set_status(payload["title"])

    def closeEvent(self, event):
        if self.task is not None:
            self.set_status("Relix will be ready to close when the current task finishes.")
            event.ignore()
            return
        self.cache.cleanup()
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

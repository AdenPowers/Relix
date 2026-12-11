"""Relix runs in a native window, with a local renderer and image pipeline."""
import base64
import gzip
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    from relix_runtime import start

    start()

from PIL import Image
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from relix_preview import ROOT, blob_mesh, glb_scene, image_payload, open_image, palette_color
from atherium.catalog import Catalog, SEED_SUFFIXES

RENDERER = ROOT / "Relix" / "src" / "atherium" / "renderer.html"
LOADING_MESH = ROOT / "Relix" / "assets" / "white-hole.mesh.json.gz"
PRODUCT_IMAGES = ROOT / "Relix" / "library" / "images"
STYLES = """
QWidget { background: #161619; color: #edeef0; font-size: 14px; }
QPushButton, QComboBox, QDoubleSpinBox { border: 0; border-radius: 8px; padding: 7px 11px; background: #242428; }
QPushButton:hover { background: #34343a; }
QPushButton:disabled { color: #75757b; }
QLineEdit { border: 0; background: #242428; padding: 11px; border-radius: 8px; }
QLabel#status { color: #acacb5; }
QListWidget { border: 0; background: #202024; }
QListWidget::item { padding: 6px; }
"""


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
        self.page().setBackgroundColor(QColor("#161619"))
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
        self.resize(510, 760)
        self.setMinimumSize(380, 530)
        self.mode = "Search"
        self.image_path = None
        self.glb = None
        self.frames = {}
        self.loading_relic = False
        self.pipeline = None
        self.task = None
        self.cache = TemporaryDirectory(prefix="relix-catalog-")
        self.catalog = None

        main = QWidget()
        self.setCentralWidget(main)
        layout = QVBoxLayout(main)
        layout.setContentsMargins(12, 10, 12, 12)
        header = QHBoxLayout()
        self.history = self.button("✎", "Pipeline stages", self.show_stages)
        self.history.hide()
        header.addWidget(self.history)
        header.addWidget(self.button("ⓘ", "About the preview", self.show_info))
        header.addStretch()
        self.export = self.button("↓", "Download GLB", self.download)
        self.export.hide()
        header.addWidget(self.export)
        layout.addLayout(header)
        self.preview = Preview()
        layout.addWidget(self.preview, 1)
        self.results = QListWidget()
        self.results.setMaximumHeight(150)
        self.results.itemActivated.connect(self.select_relic)
        self.results.itemClicked.connect(self.select_relic)
        self.results.hide()
        layout.addWidget(self.results)

        self.status = QLabel(objectName="status", wordWrap=True)
        self.preview.failed.connect(self.status.setText)
        layout.addWidget(self.status)
        mode_row = QHBoxLayout()
        mode_row.addStretch()
        self.mode_button = QPushButton("Search ⌃")
        self.mode_button.setAccessibleName("Choose Search or Create")
        menu = QMenu(self.mode_button)
        for mode in ("Search", "Create"):
            menu.addAction(mode, lambda _checked=False, selected=mode: self.choose_mode(selected))
        self.mode_button.setMenu(menu)
        mode_row.addWidget(self.mode_button)
        layout.addLayout(mode_row)

        composer = QHBoxLayout()
        self.add = self.button("+", "Add image or import a GLB")
        attachments = QMenu(self.add)
        attachments.addAction("Add image…", self.add_image)
        attachments.addAction("Import GLB…", self.import_glb)
        self.add.setMenu(attachments)
        composer.addWidget(self.add)
        self.input = QLineEdit()
        self.input.returnPressed.connect(self.submit)
        composer.addWidget(self.input, 1)
        self.settings_button = self.button("⚙", "Depth and isolation settings", self.show_settings)
        composer.addWidget(self.settings_button)
        self.send = self.button("→", "Search Relics", self.submit)
        composer.addWidget(self.send)
        layout.addLayout(composer)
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

    def choose_mode(self, mode):
        self.mode = mode
        self.mode_button.setText(mode + " ⌃")
        creating = mode == "Create"
        self.input.setPlaceholderText(
            "Describe your 3D asset and attach a reference image" if creating else "Search Relics")
        self.add.setVisible(creating)
        self.settings_button.setVisible(creating)
        self.send.setAccessibleName("Create 3D asset" if creating else "Search Relics")
        self.results.setVisible(not creating and self.results.count() > 0)
        self.update_send()

    def update_send(self):
        self.send.setEnabled(self.task is None and (self.mode == "Search" or self.image_path is not None))

    def show_info(self):
        QMessageBox.information(self, "Relix", "Drag to orbit. Control-scroll to zoom. "
                                "Image-created meshes have a textured front and a liquid backing in the preview.")

    def add_image(self):
        name, _ = QFileDialog.getOpenFileName(
            self, "Add reference image", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)")
        if name:
            self.image_path = Path(name)
            self.status.setText(f"Ready to create from {self.image_path.name}")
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
        mask = QDoubleSpinBox()
        mask.setRange(.05, .85)
        mask.setSingleStep(.05)
        mask.setValue(self.settings["mask_threshold"])
        layout.addRow("Mask threshold", mask)
        depth = QDoubleSpinBox()
        depth.setRange(.10, 1)
        depth.setSingleStep(.05)
        depth.setValue(self.settings["depth_scale"])
        layout.addRow("Depth", depth)
        masker.setEnabled(isolate.isChecked())
        mask.setEnabled(isolate.isChecked())
        isolate.toggled.connect(masker.setEnabled)
        isolate.toggled.connect(mask.setEnabled)
        layout.addRow(self.button("Done", "Apply settings", dialog.accept))
        if dialog.exec():
            self.settings = {"isolate_subject": isolate.isChecked(), "seg_model": masker.currentData(),
                             "mask_threshold": mask.value(), "depth_scale": depth.value()}

    def submit(self):
        if self.task is not None:
            return
        if self.mode == "Search":
            self.search_relics()
        elif self.image_path is not None:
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
        self.status.setText(error)

    def create_asset(self):
        path, settings = self.image_path, self.settings.copy()
        self.frames.clear()
        self.history.hide()
        self.export.hide()
        self.glb = None
        self.status.setText("Preparing image…")

        def create(phase):
            image = open_image(path)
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
            return binary, glb_scene(binary, path.stem, backdrop=True,
                                     palette=palette_color(image)), path.stem

        self.start(create, self.show_glb)

    def show_phase(self, name, scene, png):
        self.preview.send(scene)
        self.status.setText({"Input": "Preparing isolation…", "Isolation": "Estimating depth…",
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
        self.status.setText("Ready to orbit · GLB available to download")

    def import_glb(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import GLB", "", "GLB files (*.glb)")
        if not path or self.task:
            return
        source = Path(path)
        self.frames.clear()
        self.history.hide()
        self.export.hide()
        self.glb = None
        self.status.setText("Opening GLB…")

        def read(_phase):
            if source.stat().st_size > 64 * 1024 * 1024:
                raise ValueError("Choose a GLB smaller than 64 MB.")
            binary = source.read_bytes()
            return binary, glb_scene(binary, source.stem), source.stem

        self.start(read, self.show_glb)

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
        self.status.setText("Searching the Relix library…")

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
        self.status.setText(f"{len(rows)} matching Relics" if rows else "No matching Relics.")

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
            self.status.setText("This Relic has no local preview in the bundled catalog.")
            return
        self.status.setText(f"Loading {row.text()}…")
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
        self.status.setText(payload["title"])

    def closeEvent(self, event):
        if self.task is not None:
            self.status.setText("Relix will be ready to close when the current task finishes.")
            event.ignore()
            return
        self.cache.cleanup()
        super().closeEvent(event)


def main():
    app = QApplication([])
    app.setApplicationName("Relix")
    app.setStyleSheet(STYLES)
    window = RelixWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

"""Persistent liquid scenes and the Aegent and Relic libraries."""

import base64
import gzip
import json
import os
import re
import shutil
import sys
from uuid import uuid4
from functools import lru_cache
from pathlib import Path
from PySide6.QtCore import (
    Qt,
    QElapsedTimer,
    QUrl,
    Signal,
    QSignalBlocker,
    QStandardPaths,
    QTimer,
)
from PySide6.QtGui import QColor, QDesktopServices, QFontMetrics
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QPushButton,
    QLabel,
    QListWidget,
    QScrollArea,
    QFileDialog,
    QStackedWidget,
    QSlider,
    QApplication,
    QTextEdit,
    QDialog,
    QLineEdit,
    QStackedLayout,
    QGraphicsDropShadowEffect,
    QSizePolicy,
)
from .seeds import blob_mesh, decode_seed, import_assets
from .jobs import Worker
from .presentation import GlassFrame, palette, apply_icon
from .media import VaelLoader
from .vaels import ProductGrid, ProductPage, VaelEditor, VaelStore, FinishedVael, SavedVaels


@lru_cache(maxsize=2)
def mesh_payload(path, stamp):
    payload = decode_seed(path).payload()
    payload["_script"] = "setMesh(" + json.dumps(payload, separators=(",", ":")) + ")"
    return payload


@lru_cache(maxsize=1)
def default_payload():
    return blob_mesh().payload()


@lru_cache(maxsize=1)
def loading_payload():
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    try:
        with gzip.open(root / "assets" / "white-hole.mesh.json.gz", "rt") as stream:
            return {**json.load(stream), "loadingSpin": True}
    except (OSError, ValueError):
        return None


class LiquidView(QWidget):
    rendered = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtWebEngineCore import QWebEngineSettings

        self.web = QWebEngineView(self)
        self.web.setAcceptDrops(False)
        self.web.setContextMenuPolicy(Qt.NoContextMenu)
        self.web.settings().setAttribute(
            QWebEngineSettings.LocalContentCanAccessRemoteUrls, False
        )
        self.web.settings().setAttribute(
            QWebEngineSettings.LocalContentCanAccessFileUrls, False
        )
        self.web.page().setBackgroundColor(QColor(Qt.transparent))
        self.web.setStyleSheet("background:transparent;")
        from personal_intelligence.home_visuals import BlobPreview

        self.fallback = BlobPreview()
        self.fallback.appearance = {}
        layout = QStackedLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setStackingMode(QStackedLayout.StackAll)
        layout.addWidget(self.web)
        layout.addWidget(self.fallback)
        layout.setCurrentWidget(self.fallback)
        self.ready = False
        self.started = False
        self.skin_path = None
        self.color = "#ffffff"
        self.thinking = False
        self.loading_started = QElapsedTimer()
        self.loading_end = QTimer(self)
        self.loading_end.setSingleShot(True)
        self.loading_end.timeout.connect(lambda: self.set_thinking(False, force=True))
        self.pending = default_payload()
        self.skin_url = {}
        self.web.loadFinished.connect(self.loaded)

    def loaded(self, ok):
        if ok:
            self.web.page().runJavaScript("window.rendererReady===true", self._ready)

    def _ready(self, ready):
        self.ready = bool(ready)
        if self.ready:
            self.fallback.hide()
            self.layout().setCurrentWidget(self.web)
            pending = self.pending
            self.web.page().runJavaScript(
                "setMesh(" + json.dumps(default_payload(), separators=(",", ":")) + ")"
            )
            if pending is not default_payload():
                self.set_mesh(pending, force=True)
            self.set_skin(self.skin_path, force=True)
            self.set_color(self.color)
            self.set_thinking(self.thinking, force=True)
            self.web.page().runJavaScript(
                "setActive(" + str(self.isVisible()).lower() + ")"
            )

    def set_mesh(self, payload, *, force=False):
        if payload is self.pending and not force:
            return
        self.pending = payload
        if self.ready and not (self.thinking and loading_payload()):
            self.render_mesh(payload)

    def render_mesh(self, payload):
        self.web.page().runJavaScript(
                payload.get("_script")
            or "setMesh(" + json.dumps(payload, separators=(",", ":")) + ")",
            lambda _result: self.rendered.emit(),
        )

    def set_skin(self, path, force=False):
        if path == self.skin_path and not force:
            return
        self.skin_path = path
        self.fallback.appearance["skin_path"] = path
        self.fallback.update()
        if not self.ready or (self.thinking and loading_payload()):
            return
        if path:
            from PIL import Image
            import io

            stamp = Path(path).stat().st_mtime_ns
            key = (path, stamp)
            if key not in self.skin_url:
                with Image.open(path) as source:
                    source.thumbnail((1536, 1536))
                    buffer = io.BytesIO()
                    source.convert("RGBA").save(buffer, "PNG")
                self.skin_url = {
                    key: "data:image/png;base64,"
                    + base64.b64encode(buffer.getvalue()).decode()
                }
            url = self.skin_url[key]
        else:
            url = ""
        self.web.page().runJavaScript("setSkin(" + json.dumps(url) + ")")

    def set_color(self, color):
        self.color = color
        self.fallback.appearance["color"] = color
        self.fallback.update()
        if self.ready and not (self.thinking and loading_payload()):
            self.web.page().runJavaScript("setColor(" + json.dumps(color) + ")")

    def set_thinking(self, value, *, force=False):
        value = bool(value)
        if value or force:
            self.loading_end.stop()
        if value == self.thinking and not force:
            return
        loader = loading_payload() if self.ready else None
        if loader and not value and not force and self.loading_started.isValid():
            remaining = 1900 - self.loading_started.elapsed()
            if remaining > 0:
                self.loading_end.start(remaining)
                return
        self.thinking = value
        if not self.ready:
            return
        if loader and value:
            self.loading_started.start()
            self.render_mesh(loader)
        elif loader:
            self.render_mesh(self.pending)
            self.set_skin(self.skin_path, force=True)
            self.set_color(self.color)
        self.web.page().runJavaScript("setThinking(" + str(value).lower() + ")")

    def hideEvent(self, event):
        if self.ready:
            self.web.page().runJavaScript("setActive(false)")
        super().hideEvent(event)

    def showEvent(self, event):
        if not self.started:
            self.started = True
            self.web.load(
                QUrl.fromLocalFile(str(Path(__file__).with_name("renderer.html")))
            )
        elif self.ready:
            self.web.page().runJavaScript("setActive(true)")
        super().showEvent(event)


class LibrarySurface(QWidget):
    """Keep the hero outside the scrollers so wheel input only moves the grid."""

    def __init__(self, hero, content, parent=None):
        super().__init__(parent)
        self.hero = hero
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(hero)
        layout.addWidget(content, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.hero.setFixedHeight(max(130, round(event.size().height() * .48)))

    def set_hero_enabled(self, enabled):
        self.hero.setVisible(enabled)


class Headliners(QScrollArea):
    def wheelEvent(self, event):
        pixels = event.pixelDelta()
        delta = pixels if not pixels.isNull() else event.angleDelta()
        amount = delta.x()
        if event.modifiers() & Qt.ShiftModifier:
            amount = amount or delta.y()
        if not amount:
            event.ignore()
            return
        bar = self.horizontalScrollBar()
        bar.setValue(bar.value() - (amount if not pixels.isNull() else round(amount / 3)))
        event.accept()


class VaelInput(QTextEdit):
    returnPressed = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("composerInput")
        self.setAcceptRichText(False)
        self.setFrameShape(QTextEdit.NoFrame)
        self.setPlaceholderText("Search products — try T-shirt")
        self.setMaximumHeight(70)
        self.setMinimumHeight(34)

    def text(self):
        return self.toPlainText()

    def setText(self, value):
        self.setPlainText(value)

    def keyPressEvent(self, event):
        if (
            event.key() in (Qt.Key_Return, Qt.Key_Enter)
            and not event.modifiers() & Qt.ShiftModifier
        ):
            self.returnPressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class AtheriumWorkspace(QWidget):
    def __init__(self, page):
        super().__init__()
        from personal_intelligence.composer import AttachmentComposer

        self.page = page
        self.worker = Worker(self)
        self.worker.completed.connect(self.asset_saved)
        self.worker.failed.connect(self.asset_failed)
        self.pending = False
        self.face_session = None
        self.operation_face = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.input_mode = 1
        info = QPushButton()
        info.setObjectName("modelNavButton")
        apply_icon(info, "info.circle")
        disclaimer = "Relix imitates the product’s shape. Its preview may differ from the finished product."
        info.setToolTip(disclaimer)
        info.setAccessibleName(disclaimer)
        info.clicked.connect(self.show_disclaimer)
        layout.addWidget(info, 0, Qt.AlignLeft)
        self.disclaimer = QLabel(disclaimer, objectName="muted")
        self.disclaimer.setWordWrap(True)
        self.disclaimer.setContentsMargins(10, 0, 10, 0)
        self.disclaimer.hide()
        layout.addWidget(self.disclaimer)
        self.viewer = LiquidView()
        layout.addWidget(self.viewer, 1)
        self.inputs = QStackedWidget()
        self.create = QWidget()
        create_layout = QVBoxLayout(self.create)
        create_layout.setContentsMargins(8, 12, 8, 8)
        self.status = QLabel(objectName="muted")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.hide()
        create_layout.addWidget(self.status)
        self.face_actions = QWidget()
        face_row = QHBoxLayout(self.face_actions)
        face_row.setContentsMargins(0, 0, 0, 0)
        back = QPushButton("Back to Save Aegent")
        back.clicked.connect(lambda: self.end_face(False))
        face_row.addWidget(back)
        self.use_face = QPushButton("Use this face")
        self.use_face.clicked.connect(lambda: self.end_face(True))
        face_row.addWidget(self.use_face)
        self.face_actions.hide()
        create_layout.addWidget(self.face_actions)
        self.composer = AttachmentComposer(compact=True)
        self.composer.input.setPlaceholderText("Describe your 3D asset and attach a reference image")
        self.composer.send_button.setAccessibleName("Create 3D asset")
        for button in (self.composer.approval_button, self.composer.safe_search_button, self.composer.cursor_button):
            button.hide()
        self.composer.add_menu.clear()
        self.composer.add_menu.addAction("Reference image…", self.composer.choose_pictures)
        self.composer.add_menu.addAction("Import GLB…", self.choose_glb)
        self.composer.add_button.setToolTip("Add a reference image or import a GLB")
        self.composer.generation_button.setToolTip("Atherium skins")
        self.composer.settings_requested.connect(page.open_skins)
        self.composer.send_requested.connect(self.generate)
        apply_input_shadow(self.composer)
        create_layout.addWidget(self.composer)
        self.inputs.addWidget(self.create)
        vaels = QWidget()
        vael_layout = QVBoxLayout(vaels)
        vael_layout.setContentsMargins(8, 12, 8, 8)
        vael_layout.addWidget(page.query_box)
        self.inputs.addWidget(vaels)
        self.input_choices = QWidget()
        choices = QVBoxLayout(self.input_choices)
        choices.setContentsMargins(8, 0, 8, 0)
        choices.setSpacing(3)
        for mode, label in ((1, "Search"), (0, "Create")):
            button = QPushButton(label)
            button.setObjectName("modelNavButton")
            button.clicked.connect(lambda _checked=False, index=mode: self.choose_input(index))
            choices.addWidget(button)
        self.input_choices.hide()
        layout.addWidget(self.input_choices, 0, Qt.AlignRight)
        self.input_toggle = QPushButton()
        self.input_toggle.setObjectName("modelNavButton")
        self.input_toggle.setCheckable(True)
        self.input_toggle.setAccessibleName("Choose Search or Create")
        apply_icon(self.input_toggle, "chevron.up")
        self.input_toggle.toggled.connect(self.input_choices.setVisible)
        layout.addWidget(self.input_toggle, 0, Qt.AlignRight)
        layout.addWidget(self.inputs)
        self.show_mode(1)

    def begin_face(self, appearance, finish):
        if self.face_session:
            self.end_face(False)
        self.face_session = (dict(appearance), finish)
        self.face_actions.show()
        self.use_face.setEnabled(not self.pending)
        self.page.preview_appearance("create", appearance)
        self.composer.input.setFocus()

    def end_face(self, use):
        if not self.face_session or (use and self.pending):
            return
        appearance, finish = self.face_session
        self.face_session = None
        self.face_actions.hide()
        if not self.pending:
            self.page.preview_appearance("create", self.page.states[0])
        finish(appearance if use else None)

    def show_disclaimer(self):
        self.disclaimer.setVisible(self.disclaimer.isHidden())

    def choose_input(self, index):
        self.input_toggle.setChecked(False)
        self.show_mode(index)
        (self.page.query if index == 1 else self.composer.input).setFocus()

    def set_status(self, text):
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def choose_glb(self):
        file, _ = QFileDialog.getOpenFileName(self, "Import GLB", "", "3D models (*.glb)")
        if not file or self.pending:
            return
        from personal_intelligence.atherium_assets import import_glb

        root = self.page.host.home_store.root
        self.pending = True
        self.operation_face = self.face_session
        self.use_face.setEnabled(False)
        self.worker.run("import", lambda: import_glb(root, Path(file)))
        self.set_status("Importing asset…")

    def generate(self, prompt, attachments):
        if self.pending:
            return
        if len(attachments) != 1:
            self.set_status("Attach one reference image for Cube.")
            return
        model = os.environ.get("ATHERIA_CUBE_MODEL", "").strip()
        if not model:
            self.set_status("3D generation is waiting for Cube’s Vertex deployment.")
            return
        from personal_intelligence.atherium_assets import generate_cube

        host = self.page.host
        token = host.account.token()
        root = host.home_store.root
        self.pending = True
        self.operation_face = self.face_session
        self.use_face.setEnabled(False)
        self.viewer.set_thinking(True)
        self.set_status("Creating 3D asset…")
        self.worker.run("generate", lambda: generate_cube(root, token, model, Path(attachments[0]), prompt))

    def asset_saved(self, kind, path):
        if kind == "preview":
            self.pending = False
            self.use_face.setEnabled(True)
            if self.operation_face is not None and self.operation_face is not self.face_session:
                self.page.preview_appearance("create", self.page.states[0])
                self.viewer.set_thinking(False, force=True)
                return
            self.page.workspace_aegent_payload = path
            if self.input_mode == 0:
                self.show_mode(0)
            return
        self.pending = True
        self.viewer.set_thinking(True)
        self.set_status(f"Saved {path.name} · Assets → 3D")
        if self.operation_face is not None:
            self.operation_face[0].update(face_path=str(path), mesh_path=None, skin_path=None)
            self.page.workspace_aegent_skin = None
        else:
            self.page.states[0]["face_path"] = str(path)
            self.page.publish_appearance()
        from personal_intelligence.atherium_assets import glb_preview
        self.worker.run("preview", lambda: glb_preview(path))
        if kind == "generate":
            self.composer.clear()
            self.page.host.billing_link.refresh()

    def asset_failed(self, kind, message):
        self.pending = False
        self.use_face.setEnabled(True)
        self.viewer.set_thinking(self.page.asset_spinning if self.input_mode == 1 else False)
        self.set_status(message)
        if kind == "generate":
            self.page.host.billing_link.refresh()

    def show_mode(self, index):
        if index not in (0, 1):
            return
        changed = self.input_mode != index
        self.input_mode = index
        self.inputs.setCurrentIndex(index)
        self.inputs.setMaximumHeight(self.page.query_box.minimumHeight() + 20 if index == 1 else 316)
        state = self.face_session[0] if index == 0 and self.face_session else self.page.states[index]
        self.viewer.set_mesh(self.page.workspace_vael_payload if index == 1 else self.page.workspace_aegent_payload)
        self.viewer.set_color(state.get("color", "#ffffff"))
        self.viewer.set_skin(self.page.workspace_vael_skin if index == 1 else self.page.workspace_aegent_skin)
        self.viewer.set_thinking(self.page.asset_spinning if index == 1 else self.pending, force=changed)


def apply_input_shadow(widget, radius=12):
    shadow = QGraphicsDropShadowEffect(widget)
    shadow.setBlurRadius(radius)
    shadow.setOffset(0, -2)
    shadow.setColor(QColor(0, 0, 0, 65))
    widget.setGraphicsEffect(shadow)


class AtherialPage(QWidget):
    vael_saved = Signal(object)

    def __init__(self, intelligence, settings, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.settings = settings
        self.host = parent
        self.intelligence = intelligence
        self.online = False
        self.library_queries = ["", ""]
        self.right_panel = None
        self.workspace_vael_payload = default_payload()
        self.workspace_aegent_payload = default_payload()
        self.workspace_vael_skin = None
        self.workspace_aegent_skin = None
        self.appearance_requests = {}
        self.detail_viewer = None
        self.library_preview_id = None
        self.library_timer = QTimer(self, interval=10_000)
        self.library_timer.timeout.connect(self.advance_library_preview)
        self.mesh_request = 0
        self.asset_request = 0
        self.asset_loading = False
        self.asset_spinning = False
        self.asset_spinner_timer = QTimer(self, interval=320)
        self.asset_spinner_timer.setSingleShot(True)
        self.asset_spinner_timer.timeout.connect(self.begin_asset_spinner)
        self.mesh_job = None
        self.current_product_asset = None
        self.view_index = -1
        self.states = [{}, {}]
        self.vael_mode = "catalog"
        self.vael_loading = False
        self.batch = None
        self.catalog = None
        self.loader = None
        self.catalog_started = False
        self.editor = None
        self.browse_query = ""
        self.browse_category_name = None
        self.saved_origin = False
        self.worker = Worker(self)
        self.worker.completed.connect(self.finished)
        self.worker.failed.connect(self.failed)
        self.checkout_worker = Worker(self)
        self.checkout_worker.completed.connect(self.checkout_ready)
        self.checkout_worker.failed.connect(self.checkout_failed)
        self.checkout_page = None
        root = os.environ.get("PI_DATA_ROOT") or QStandardPaths.writableLocation(
            QStandardPaths.AppDataLocation
        )
        self.library = Path(root) / "Atherial Intelligence"
        self.library.mkdir(parents=True, exist_ok=True)
        self.manifest = self.library / "library.json"
        try:
            data = json.loads(self.manifest.read_text())
            self.assets = data.get("assets", [])
            self.skins = data.get("skins", [])
            states = data.get("states", [{}, {}])
            self.states = (
                states
                if isinstance(states, list)
                and len(states) == 2
                and all(isinstance(v, dict) for v in states)
                else [{}, {}]
            )
        except (OSError, ValueError, TypeError):
            self.assets = []
            self.skins = []
        self.assets = [a for a in self.assets if Path(a.get("path", "")).is_file()]
        self.skins = [a for a in self.skins if Path(a.get("path", "")).is_file()]
        user_root = (
            parent.home_store.root
            if parent is not None and hasattr(parent, "home_store")
            else self.library.parent / "context/User/memory/user-data"
        )
        self.vael_store = VaelStore(user_root)
        self.vael_store.catalog_cache = self.library / "catalog"
        self.vael_store.catalog_loader = lambda: self.loader or self.load_catalog()[1]
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        header = QHBoxLayout()
        title = QLabel("Atherial Intelligence")
        title.setStyleSheet("font-size:14px;font-weight:600;")
        header.addWidget(title)
        header.addStretch()
        self.header_title = title
        self.buttons = []
        for index, name in enumerate(("Aegents", "Relicks")):
            button = QPushButton(name)
            button.setCheckable(True)
            button.setMinimumSize(100, 30)
            button.clicked.connect(lambda _, i=index: self.choose_view(i))
            header.addWidget(button)
            self.buttons.append(button)
        header.addStretch()
        layout.addLayout(header)
        source_row = QHBoxLayout()
        self.source_buttons = []
        for online, title in ((True, "Explore"), (False, "Your library")):
            button = QPushButton(title)
            button.setObjectName("modelNavButton")
            button.setCheckable(True)
            button.clicked.connect(lambda _, source=online: self.choose_source(source))
            source_row.addWidget(button)
            self.source_buttons.append(button)
        source_row.addStretch()
        layout.addLayout(source_row)
        self.hero = QWidget()
        stage = QHBoxLayout(self.hero)
        stage.setContentsMargins(0, 0, 0, 0)
        shelf_widget = QWidget()
        self.skins_dialog = QDialog(self)
        self.skins_dialog.setWindowTitle("Atherium skins")
        self.skins_dialog.setMinimumWidth(300)
        QVBoxLayout(self.skins_dialog).addWidget(shelf_widget)
        shelf = QVBoxLayout(shelf_widget)
        shelf.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        skins = QPushButton("Skins  ▾")
        skins.setCheckable(True)
        skins.setObjectName("disclosureButton")
        row.addWidget(skins)
        self.color_button = QPushButton()
        self.color_button.setFixedSize(18, 18)
        self.color_button.setAccessibleName("Surface color")
        self.color_button.clicked.connect(self.choose_color)
        row.addWidget(self.color_button)
        shelf.addLayout(row)
        section = QWidget()
        inside = QVBoxLayout(section)
        inside.setContentsMargins(0, 0, 0, 0)
        self.skins_list = QListWidget()
        self.skins_list.setMaximumHeight(150)
        inside.addWidget(self.skins_list)
        add = QPushButton("+")
        add.clicked.connect(lambda: self.import_library("Skins"))
        inside.addWidget(add)
        section.hide()
        skins.toggled.connect(section.setVisible)
        shelf.addWidget(section)
        self.color_strip = QWidget()
        colors = QHBoxLayout(self.color_strip)
        colors.setContentsMargins(0, 0, 0, 0)
        self.color_slider = QSlider(Qt.Horizontal)
        self.color_slider.setRange(0, 359)
        self.color_slider.setStyleSheet(
            "QSlider::groove:horizontal {height:7px;background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #ff456b,stop:.17 #ffd54a,stop:.34 #76df56,stop:.5 #48d9de,stop:.67 #5288ff,stop:.84 #d85fe7,stop:1 #ff456b);}"
        )
        self.color_slider.valueChanged.connect(
            lambda value: self.apply_color(QColor.fromHsv(value, 160, 255).name())
        )
        colors.addWidget(self.color_slider)
        white = QPushButton()
        white.setFixedSize(14, 14)
        white.setStyleSheet("background:white;border:none;border-radius:7px;")
        white.clicked.connect(lambda: self.apply_color("#ffffff"))
        colors.addWidget(white)
        self.color_strip.hide()
        shelf.addWidget(self.color_strip)
        reset = QPushButton("Restore Atherium")
        reset.setObjectName("modelNavButton")
        reset.setStyleSheet("background:transparent;border:none;")
        reset.clicked.connect(self.restore_blob)
        shelf.addWidget(reset)
        self.thinking_label = QLabel("Atherium is thinking…")
        self.thinking_label.setWordWrap(True)
        self.thinking_label.setObjectName("muted")
        self.thinking_label.hide()
        shelf.addWidget(self.thinking_label)
        shelf.addStretch()
        self.viewer = LiquidView()
        self.viewer.setMinimumWidth(260)
        stage.addWidget(self.viewer, 1)
        lower = QWidget()
        main = QVBoxLayout(lower)
        main.setContentsMargins(0, 0, 0, 0)
        self.notice = QLabel("")
        self.notice.setWordWrap(True)
        self.notice.setObjectName("muted")
        self.stack = QStackedWidget()
        if hasattr(intelligence, "explore_button"):
            intelligence.explore_button.hide()
            intelligence.library_button.hide()
            intelligence.play_requested.connect(self.show_playground)
        self.stack.addWidget(intelligence)
        self.assets_page = QWidget()
        results_layout = QVBoxLayout(self.assets_page)
        results_layout.setContentsMargins(0, 0, 0, 0)
        self.results = ProductGrid()
        self.results.chosen.connect(self.open_product)
        results_layout.addWidget(self.results, 1)
        self.more_button = self.results.footer
        self.more_button.setText("Show more products")
        self.more_button.clicked.connect(self.load_more)
        results_layout.insertWidget(0, self.notice)
        self.browse_stack = QStackedWidget()
        self.stack.addWidget(self.browse_stack)
        self.saved_vaels = SavedVaels(self.vael_store, preview_first=True)
        self.saved_vaels.preview_requested.connect(self.preview_library_relic)
        self.saved_vaels.library_changed.connect(self.sync_library_preview)
        self.saved_vaels.edit_requested.connect(lambda record: self.open_saved(record, from_library=True))
        self.vael_saved.connect(lambda _: self.saved_vaels.refresh())
        self.stack.addWidget(self.saved_vaels)
        main.addWidget(self.stack, 1)
        self.scroll = LibrarySurface(self.hero, lower)
        self.workspace = QStackedWidget()
        self.workspace.addWidget(self.scroll)
        browse = QVBoxLayout()
        browse.setContentsMargins(0, 0, 0, 0)
        browse.setSpacing(0)
        browse.addWidget(self.workspace, 1)
        layout.addLayout(browse, 1)
        self.catalog_page = QWidget()
        catalog_layout = QVBoxLayout(self.catalog_page)
        catalog_layout.setContentsMargins(0, 0, 0, 0)
        catalog_header = QHBoxLayout()
        catalog_header.addWidget(QLabel("Relicks", objectName="settingsSection"))
        catalog_header.addStretch()
        catalog_layout.addLayout(catalog_header)
        self.category_list = QWidget()
        self.category_layout = QHBoxLayout(self.category_list)
        self.category_layout.setContentsMargins(0, 0, 0, 0)
        self.category_layout.setSpacing(6)
        categories = Headliners()
        categories.setWidgetResizable(True)
        categories.setFrameShape(QScrollArea.NoFrame)
        categories.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        categories.setFixedHeight(76)
        categories.setStyleSheet(
            "QScrollBar:horizontal {height: 6px;} "
            "QScrollBar::handle:horizontal {background: palette(mid); min-width: 32px; border-radius:3px;}"
        )
        categories.setWidget(self.category_list)
        self.category_strip = categories
        results_layout.insertWidget(0, categories)
        self.catalog_status = QLabel("")
        self.catalog_status.setObjectName("muted")
        catalog_layout.addWidget(self.catalog_status)
        catalog_layout.addStretch()
        self.browse_stack.addWidget(self.catalog_page)
        self.browse_stack.addWidget(self.assets_page)
        self.waiting_page = QLabel("Preparing product…")
        self.waiting_page.setAlignment(Qt.AlignCenter)
        self.waiting_page.setObjectName("muted")
        self.workspace.addWidget(self.waiting_page)
        self.query_box = GlassFrame()
        self.query_box.setObjectName("composerShell")
        query_layout = QHBoxLayout(self.query_box)
        query_layout.setContentsMargins(16, 10, 14, 10)
        icon = QLabel()
        from personal_intelligence.native_icons import symbol
        icon.setPixmap(symbol("magnifyingglass").pixmap(18, 18))
        query_layout.addWidget(icon)
        self.query = VaelInput()
        self.query.returnPressed.connect(self.search)
        query_layout.addWidget(self.query, 1)
        settings_button = QPushButton()
        apply_icon(settings_button, "gearshape")
        settings_button.setToolTip("Atherium skins")
        settings_button.clicked.connect(self.open_skins)
        query_layout.addWidget(settings_button)
        from personal_intelligence.composer import SendButton

        self.send = SendButton()
        self.send.setObjectName("sendButton")
        self.send.refresh_send_icon()
        self.send.setAccessibleName("Search Relicks")
        self.send.clicked.connect(self.search)
        query_layout.addWidget(self.send)
        self.query_box.setMinimumHeight(76)
        self.searches = QStackedWidget()
        self.searches.setObjectName("catalogSearchStack")
        self.searches.setStyleSheet("QStackedWidget#catalogSearchStack { background: transparent; border: none; }")
        self.aegent_search = getattr(intelligence, "catalog_search", QWidget())
        self.aegent_search.setObjectName("composerShell")
        self.aegent_search.setProperty("catalogSearch", True)
        self.aegent_search.setMinimumHeight(64)
        self.searches.addWidget(self.aegent_search)
        self.vael_search = self.bottom_search("Search the Relicks catalog", self._search_catalog)
        self.library_search = self.bottom_search("Search your library", self._filter_library, live=True)
        search_dock = QVBoxLayout()
        search_dock.setContentsMargins(16, 0, 16, 18)
        search_dock.addWidget(self.searches)
        browse.addLayout(search_dock)
        self.workspace.currentChanged.connect(self.sync_page_controls)
        self.more_button.hide()
        self.skins_list.currentRowChanged.connect(self.select_skin)
        self.refresh_lists()
        self.choose_view(0)
        if hasattr(intelligence, "face_provider"):
            intelligence.face_provider = lambda: dict(self.states[0])
            intelligence.atherial_selected.connect(self.select_atherial)
            intelligence.library_source_requested.connect(self.choose_source)
            intelligence.library_preview_requested.connect(
                lambda record: self.preview_appearance("library", record.get("appearance") or {})
            )
            intelligence.create_face = self.open_face_workspace

    def sync_page_controls(self, _index=None):
        browsing = self.workspace.currentWidget() is self.scroll
        for control in (*self.buttons, *self.source_buttons, self.header_title, self.searches):
            control.setVisible(browsing)
        if not browsing:
            self.library_timer.stop()

    def bottom_search(self, placeholder, search, *, live=False):
        shell = GlassFrame()
        shell.setObjectName("composerShell")
        row = QHBoxLayout(shell)
        shell.setProperty("catalogSearch", True)
        shell.setMinimumHeight(64)
        row.setContentsMargins(14, 8, 12, 8)
        from personal_intelligence.native_icons import symbol
        search_icon = QLabel()
        search_icon.setPixmap(symbol("magnifyingglass").pixmap(16, 16))
        row.addWidget(search_icon)
        field = QLineEdit()
        field.setPlaceholderText(placeholder)
        field.setAccessibleName(placeholder)
        row.addWidget(field, 1)
        if live:
            field.textChanged.connect(search)
            field.returnPressed.connect(lambda: search(field.text()))
        else:
            from personal_intelligence.composer import SendButton
            button = SendButton()
            button.setObjectName("sendButton")
            button.setAccessibleName(placeholder)
            button.refresh_send_icon()

            def submit():
                if field.text().strip():
                    button.sent()
                search(field.text())

            button.clicked.connect(submit)
            field.returnPressed.connect(submit)
            row.addWidget(button)
        self.searches.addWidget(shell)
        return field

    def choose_source(self, online):
        previous_online = self.online
        self.online = bool(online)
        if previous_online and not self.online and self.vael_loading:
            self.mesh_request += 1
            self.vael_loading = False
        self.library_timer.stop()
        if previous_online != self.online:
            self.invalidate_relic_asset()
            self.library_preview_id = None
        for button, selected in zip(self.source_buttons, (self.online, not self.online)):
            button.setChecked(selected)
        self.workspace.setCurrentWidget(self.scroll)
        self.scroll.set_hero_enabled(not self.online)
        if self.view_index == 0:
            self.stack.setCurrentWidget(self.intelligence)
            if hasattr(self.intelligence, "show_source"):
                self.intelligence.show_source(online=self.online)
            if not self.online:
                self.render_state()
        else:
            self.stack.setCurrentWidget(self.browse_stack if self.online else self.saved_vaels)
            if not self.online and previous_online:
                self.saved_vaels.set_selected(None)
            if self.online and self.loader and previous_online:
                self.load_asset(lambda: self.loader.first_asset(self.browse_query, self.browse_category_name))
            if self.online and self.loader and self.batch is None and not self.vael_loading:
                QTimer.singleShot(0, self.start_catalog_if_needed)
            if self.online and not self.catalog_started:
                self.catalog_started = True
                self.catalog_status.setText("Loading Relicks…")
                self.worker.run("catalog", self.load_catalog)
        if self.online:
            self.searches.setCurrentIndex(self.view_index)
        else:
            self.searches.setCurrentIndex(2)
            query = self.library_queries[self.view_index]
            with QSignalBlocker(self.library_search):
                self.library_search.setText(query)
            self._filter_library(query)
        self.searches.show()
        self.sync_library_preview()

    def start_catalog_if_needed(self):
        if self.online and self.view_index == 1 and self.batch is None and not self.vael_loading:
            self.start_browse()

    def _filter_library(self, query):
        self.library_queries[self.view_index] = query
        library = self.intelligence if self.view_index == 0 else self.saved_vaels
        if hasattr(library, "filter_library"):
            library.filter_library(query)

    def _search_catalog(self, query):
        self.start_browse(query.strip())

    def open_skins(self):
        self.skins_dialog.show()
        self.skins_dialog.raise_()

    def workspace_tab(self):
        if self.right_panel is None:
            self.right_panel = AtheriumWorkspace(self)
        return self.right_panel

    def open_workspace(self, index):
        self.choose_view(index)
        if self.host is None:
            return
        self.host.utility.add_tab("Relix")
        self.right_panel.show_mode(index)
        if not self.host.utility_open:
            self.host.set_utility(True)

    def open_face_workspace(self, appearance, finish):
        if self.host is None:
            return False
        self.open_workspace(0)
        self.right_panel.begin_face(appearance, finish)
        return True

    def choose_view(self, index):
        changed = index != self.view_index
        if changed:
            if self.vael_loading:
                self.back_to_catalog()
            self.invalidate_relic_asset()
            self.mesh_request += 1
            self.view_index = index
            self.library_preview_id = None
            if index == 1:
                self.saved_vaels.set_selected(None)
            self.notice.setVisible(index == 1)
            self.choose_source(self.online)
            self.render_state()
            if index == 1 and self.vael_mode == "editor" and self.editor:
                self.workspace.setCurrentWidget(self.editor)
            elif index == 1 and self.vael_mode == "detail" and hasattr(self, "detail_page"):
                self.workspace.setCurrentWidget(self.detail_page)
            elif index == 1 and self.vael_mode == "finished" and hasattr(self, "finished_page"):
                self.workspace.setCurrentWidget(self.finished_page)
        app = QApplication.instance()
        p = palette(
            app.property("themeAccent") or "#ffffff",
            app.property("themeMode") or "dark",
        )
        self.send.refresh_send_icon()
        for i, button in enumerate(self.buttons):
            button.setChecked(i == index)
            button.setStyleSheet(
                "QPushButton {font-size:14px;border:none;border-radius:12px;padding:5px 14px;color:"
                + p["ink"]
                + ";background:"
                + (p["raised"] if i == index else "transparent")
                + ";}"
            )

    def hideEvent(self, event):
        self.library_timer.stop()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.sync_library_preview)

    def render_state(self):
        if self.view_index == 0 and not self.online:
            record = next(
                (record for record in getattr(self.intelligence, "atherials", ())
                 if record["id"] == getattr(self.intelligence, "library_selected_id", None)),
                None,
            )
            self.preview_appearance("library", (record or {}).get("appearance", self.states[0]))
        elif not self.online:
            self.sync_library_preview()
        self.update_color_button()
        self.publish_appearance()

    def preview_appearance(self, target, state):
        face = Path(state.get("face_path") or "")
        mesh = state.get("mesh_path")
        skin = state.get("skin_path")
        if face.is_file():
            if face.suffix.casefold() == ".glb":
                mesh = str(face)
            else:
                skin = str(face)
        skin = str(skin) if skin and Path(skin).is_file() else None
        color = state.get("color") or "#ffffff"
        sequence = self.appearance_requests.get(target, 0) + 1
        self.appearance_requests[target] = sequence
        self.display_appearance(target, default_payload(), skin, color)
        if mesh and Path(mesh).is_file():
            def load():
                path = Path(mesh)
                if path.suffix.casefold() == ".glb":
                    from personal_intelligence.atherium_assets import glb_preview
                    payload = glb_preview(path)
                else:
                    payload = mesh_payload(str(path), path.stat().st_mtime_ns)
                return payload, skin, color

            self.worker.run(f"appearance:{target}:{sequence}", load)

    def display_appearance(self, target, payload, skin, color):
        if target == "library" and self.view_index != 0:
            return
        if target == "create":
            self.workspace_aegent_payload = payload
            self.workspace_aegent_skin = skin
            if self.right_panel and self.right_panel.input_mode == 0:
                view = self.right_panel.viewer
            else:
                return
        else:
            view = self.detail_viewer if target == "detail" else self.viewer
        view.set_mesh(payload)
        view.set_skin(skin)
        view.set_color(color)

    def update_color_button(self):
        self.color_button.setStyleSheet(
            "border:none;border-radius:9px;background:"
            + self.states[max(0, self.view_index)].get("color", "#ffffff")
            + ";"
        )

    def publish_appearance(self):
        if self.view_index < 0:
            return
        state = self.states[0]
        QApplication.instance().setProperty("atheriumAppearance", dict(state))
        self.settings.setValue("atherium/homeAppearance", json.dumps(state))
        self.save()

    def select_atherial(self, record, *, navigate=True):
        self.states[0] = dict(record.get("appearance", {}))
        if navigate:
            self.choose_view(0)
        if self.view_index == 0:
            self.render_state()
        else:
            self.publish_appearance()
        self.preview_appearance("create", self.states[0])

    def apply_color(self, color):
        self.viewer.set_color(color)
        if self.right_panel:
            self.right_panel.viewer.set_color(color)
        self.states[self.view_index]["color"] = color
        self.update_color_button()
        self.publish_appearance()

    def choose_color(self):
        self.color_strip.setVisible(not self.color_strip.isVisible())

    def restore_blob(self):
        if self.vael_loading:
            return
        self.mesh_request += 1
        self.states[self.view_index] = {}
        self.viewer.set_skin(None)
        self.viewer.set_color("#ffffff")
        self.update_color_button()
        self.viewer.set_mesh(default_payload())
        if self.view_index == 1:
            self.workspace_vael_payload = default_payload()
        if self.right_panel:
            self.right_panel.show_mode(self.right_panel.input_mode)
        self.publish_appearance()

    def save(self):
        temporary = self.manifest.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {"assets": self.assets, "skins": self.skins, "states": self.states},
                indent=2,
            )
        )
        temporary.replace(self.manifest)

    def refresh_lists(self):
        self.skins_list.blockSignals(True)
        self.skins_list.clear()
        self.skins_list.addItems(
            ["Default white"] + [a["title"] for a in self.skins]
        )
        self.skins_list.blockSignals(False)

    def load_catalog(self):
        from .catalog import Catalog

        token_provider = (
            (lambda: self.host.account.token())
            if self.host is not None and hasattr(self.host, "account")
            else (lambda: "")
        )
        try:
            from personal_intelligence.integration_config import gateway_url

            service = gateway_url(self.settings)
        except ImportError:
            service = self.settings.value("atherium/serviceURL", "", type=str)
        catalog = Catalog(
            self.library, token_provider=token_provider, auth_origin=service or None
        )
        endpoint = self.settings.value("atherium/catalogEndpoint", "") or (
            service + "/app/releases/current" if service else ""
        )
        if endpoint:
            try:
                catalog.update(endpoint)
            except Exception as error:
                catalog.update_error = str(error)
        return catalog, VaelLoader(catalog, self.library)

    def populate_categories(self):
        while self.category_layout.count():
            item = self.category_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        names = ["All Products", *(name for name, _count in self.loader.categories())]
        for index, name in enumerate(names):
            button = QPushButton(name.replace("&", "&&"))
            button.setStyleSheet("QPushButton {padding: 8px 13px; font-size: 15px;}")
            button.ensurePolished()
            font = button.font()
            font.setBold(True)
            button.setMinimumSize(QFontMetrics(font).horizontalAdvance(name) + 34, 48)
            button.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Fixed)
            button.setObjectName("modelNavButton")
            category = name if index else None
            button.setCheckable(True)
            button.setProperty("category", category or "")
            button.clicked.connect(lambda _, c=category: self.start_browse("", c))
            self.category_layout.addWidget(button)
        error = getattr(self.catalog, "update_error", "")
        self.catalog_status.setText("Using cached catalog: " + error if error else "")
        self.category_strip.horizontalScrollBar().setValue(0)

    def search(self):
        query = self.query.text().strip()
        if query:
            self.send.sent()
            if self.host is not None and self.host.content.currentWidget() is not self:
                self.host.content.setCurrentWidget(self)
                self.host._set_composer_visible(False)
            self.start_browse(query)

    def start_browse(self, query="", category=None):
        self.choose_view(1)
        self.choose_source(True)
        if query and self.host and (self.right_panel is None or not self.host.utility_open):
            self.open_workspace(1)
        self.browse_query, self.browse_category_name = query, category
        self.mesh_request += 1
        self.vael_loading = True
        self.vael_mode = "results"
        self.browse_stack.setCurrentWidget(self.assets_page)
        self.results.clear()
        self.batch = None
        self.more_button.hide()
        self.notice.setText("Finding products…")
        for index in range(self.category_layout.count()):
            button = self.category_layout.itemAt(index).widget()
            if button:
                button.setChecked(button.property("category") == (category or ""))
        if self.loader:
            self.load_browse_results()

    def load_browse_results(self):
        request = self.mesh_request
        query, category = self.browse_query, self.browse_category_name
        loader = self.loader

        def load():
            total = len(loader.available(query, category))
            return {"products": loader.catalog_page(category, query), "total": total}

        self.worker.run(f"search:{request}", load)
        self.load_asset(lambda: loader.first_asset(query, category))

    def invalidate_relic_asset(self):
        self.asset_request += 1
        if self.mesh_job:
            self.mesh_job.cancel()
        self.asset_loading = False
        self.asset_spinning = False
        self.asset_spinner_timer.stop()
        self.current_product_asset = None
        self.workspace_vael_payload = default_payload()
        self.workspace_vael_skin = None
        if self.viewer.thinking:
            self.viewer.set_thinking(False, force=True)
        if self.right_panel and self.right_panel.input_mode == 1:
            self.right_panel.show_mode(1)

    def sync_library_preview(self):
        if not self.isVisible() or self.view_index != 1 or self.online or self.workspace.currentWidget() is not self.scroll:
            self.library_timer.stop()
            return
        if self.vael_mode not in ("catalog", "results"):
            return
        rows = self.saved_vaels.visible_records
        identifiers = {record["id"] for record in rows}
        if self.saved_vaels.selected_id not in identifiers:
            self.saved_vaels.set_selected(None)
        if self.library_preview_id not in identifiers:
            self.preview_library_relic(rows[0] if rows else None, automatic=True)
        if len(rows) > 1 and self.saved_vaels.selected_id is None and not self.library_timer.isActive():
            self.library_timer.start()
        elif len(rows) < 2 or self.saved_vaels.selected_id is not None:
            self.library_timer.stop()

    def advance_library_preview(self):
        rows = self.saved_vaels.visible_records
        if rows and self.saved_vaels.selected_id is None:
            index = next((i for i, row in enumerate(rows) if row["id"] == self.library_preview_id), -1)
            self.preview_library_relic(rows[(index + 1) % len(rows)], automatic=True)

    def preview_library_relic(self, record, *, automatic=False):
        if not automatic:
            self.library_timer.stop()
        identifier = record["id"] if record else None
        if identifier == self.library_preview_id and (record or (self.viewer.pending is default_payload() and not self.viewer.skin_path)):
            return
        self.library_preview_id = identifier
        self.invalidate_relic_asset()
        if not record:
            self.viewer.set_mesh(default_payload())
            self.viewer.set_skin(None)
            self.viewer.set_color("#ffffff")
            return
        seed = record.get("atherium_asset")
        folder = Path(record["folder"])
        mockup = folder / record.get("mockup", "Mockup.png")
        self.workspace_vael_skin = str(mockup) if mockup.is_file() else None

        def load():
            pid = str(record["product"]["product"]["id"])
            path = Path((seed or {}).get("path") or "")
            if path.is_file():
                try:
                    payload = mesh_payload(str(path), path.stat().st_mtime_ns)
                    if str(payload.get("product_id")) == pid:
                        return seed, payload
                except (OSError, ValueError):
                    pass
            cached = self.vael_store.preview_cache.get(pid) or self.vael_store.load_previews([record]).get(pid)
            if cached:
                asset = cached[1]
                path = Path(asset["path"])
                return asset, mesh_payload(str(path), path.stat().st_mtime_ns)
            return None, None

        self.load_asset(load, passive=automatic)

    def load_asset(self, function, *, passive=False):
        self.asset_request += 1
        if self.mesh_job:
            self.mesh_job.cancel()
        self.asset_loading = True
        self.asset_spinner_timer.stop()
        self.current_product_asset = None
        if passive:
            self.asset_spinner_timer.start()
        else:
            self.begin_asset_spinner()
        self.mesh_job = self.worker.run(f"asset:{self.asset_request}", function)

    def begin_asset_spinner(self):
        if not self.asset_loading:
            return
        self.asset_spinning = True
        if self.view_index == 1 and not self.online:
            self.viewer.set_thinking(True)
        if self.right_panel and self.right_panel.isVisible() and self.right_panel.input_mode == 1:
            self.right_panel.viewer.set_thinking(True)

    def apply_vael_asset(self, asset, payload):
        self.asset_loading = False
        self.asset_spinning = False
        self.asset_spinner_timer.stop()
        self.current_product_asset = asset
        if asset and self.online and self.editor and str(asset.get("product_id")) == str(self.editor.detail["product"]["id"]):
            self.editor.atherium_asset = asset
        self.workspace_vael_payload = payload or default_payload()
        if self.view_index == 1 and not self.online:
            if payload:
                self.workspace_vael_skin = None
            self.viewer.set_mesh(self.workspace_vael_payload)
            self.viewer.set_skin(self.workspace_vael_skin)
            self.viewer.set_thinking(False)
        elif payload and self.host and self.isVisible() and self.view_index == 1 and self.online:
            if self.right_panel is None or not self.host.utility_open:
                self.open_workspace(1)
        if self.right_panel and self.right_panel.input_mode == 1:
            self.right_panel.show_mode(1)

    def load_more(self):
        if not self.loader or not self.batch or not self.more_button.isEnabled():
            return
        self.more_button.setEnabled(False)
        query, category, offset = self.browse_query, self.browse_category_name, len(self.batch["products"])
        self.worker.run("more:" + str(self.mesh_request),
                        lambda: self.loader.catalog_page(category, query, offset))

    def update_more_button(self):
        self.more_button.setVisible(bool(self.batch and len(self.batch["products"]) < self.batch["total"]))

    def update_results(self, appended=None):
        products = self.batch["products"]
        self.results.populate(products if appended is None else appended, append=appended is not None)
        self.more_button.setEnabled(True)
        self.update_more_button()
        count = self.batch["total"]
        self.notice.setText(f"{len(products)} of {count} products" if count else "No matching products")

    def back_to_catalog(self):
        self.mesh_request += 1
        self.asset_request += 1
        self.asset_loading = False
        self.vael_loading = False
        self.thinking_label.hide()
        self.vael_mode = "catalog"
        self.notice.clear()
        self.viewer.set_thinking(False)
        self.send.setEnabled(True)
        self.buttons[0].setEnabled(True)
        self.browse_stack.setCurrentWidget(self.catalog_page)
        if self.view_index == 1:
            self.workspace.setCurrentWidget(self.scroll)
            self.render_state()

    def open_product(self, product):
        if product.get("summary_only"):
            self.product_origin = self.vael_mode
            self.mesh_request += 1
            pid = product["detail"]["product"]["id"]
            self.load_asset(lambda: self.loader.product_asset(pid))
            self.workspace.setCurrentWidget(self.waiting_page)
            self.waiting_page.setText("Loading product…")
            self.worker.run("product:" + str(self.mesh_request), lambda: self.loader.product(pid))
            return
        self.saved_origin = False
        self.product_origin = "results" if self.batch else "catalog"
        self.vael_mode = "detail"
        page = ProductPage(product)
        page.back_requested.connect(self.return_from_product)
        page.customize_requested.connect(self.customize)
        self.replace_page("detail_page", page)
        self.workspace.setCurrentWidget(page)

    def return_from_product(self):
        if self.product_origin == "results" and self.batch:
            self.vael_mode = "results"
            self.workspace.setCurrentWidget(self.scroll)
        else:
            self.back_to_catalog()

    def replace_page(self, name, page):
        old = getattr(self, name, None)
        if old:
            self.workspace.removeWidget(old)
            old.deleteLater()
        setattr(self, name, page)
        self.workspace.addWidget(page)

    def customize(self, detail, variant_id, record=None):
        self.mesh_request += 1
        request = self.mesh_request
        self.pending_editor = (detail, variant_id, record)
        self.workspace.setCurrentWidget(self.waiting_page)
        self.waiting_page.setText("Preparing your customization…")
        loader = self.loader or VaelLoader(None, self.library)
        placement = (
            record.get("template", {}).get("placement", "front") if record else "front"
        )
        self.worker.run(
            "editor:" + str(request),
            lambda: loader.editor(detail, variant_id, placement),
        )

    def open_saved(self, record, *, from_library=False):
        self.saved_origin = True
        self.saved_from_library = from_library
        self.choose_view(1)
        self.show_finished(record=record)

    def show_finished(self, design=None, record=None):
        from .media import ImageCache

        page = FinishedVael(self.vael_store, design=design, record=record,
                            image_loader=(self.loader.images if self.loader else ImageCache(self.library)).get,
                            token_provider=self.host.account.token if self.host else None)
        if record:
            page.edit_requested.connect(lambda: self.customize(record["product"], record["variant_id"], record))
        else:
            page.edit_requested.connect(self.edit_finished)
        page.back_requested.connect(self.return_from_editor)
        page.saved.connect(self.finished_saved)
        page.deleted.connect(self.finished_deleted)
        page.checkout_attempt = uuid4().hex
        self.replace_page("finished_page", page)
        self.vael_mode = "finished"
        page.order_requested.connect(self.show_checkout)
        self.workspace.setCurrentWidget(page)

    def show_playground(self, model):
        if self.host:
            from personal_intelligence.model_playground import ModelPlayground
            page = ModelPlayground(model, self.host)
            page.back_requested.connect(lambda: self.workspace.setCurrentWidget(self.scroll))
            self.replace_page("model_playground", page)
            self.workspace.setCurrentWidget(page)

    def show_checkout(self, record):
        from personal_intelligence.billing_client import BillingAPI

        page = self.finished_page
        if self.checkout_page is not None or not self.host:
            return
        self.checkout_page = page
        page.order_slider.setEnabled(False)
        page.notice.setText("Opening Stripe test checkout…")
        token = self.host.account.token()
        body = {"relic_id": record["id"], "variant_id": int(record["variant_id"]),
                "attempt": page.checkout_attempt}
        self.checkout_worker.run(
            "checkout", lambda: BillingAPI().request("POST", "/app/relicks/checkout", token, body)
        )

    def active_checkout_page(self):
        page, self.checkout_page = self.checkout_page, None
        if page is getattr(self, "finished_page", None) and page is not None:
            page.order_slider.setEnabled(True)
            if self.workspace.currentWidget() is page and self.isVisible():
                return page
        return None

    def checkout_ready(self, _name, result):
        page = self.active_checkout_page()
        if page is None:
            return
        value = result.get("url")
        url = QUrl(value if isinstance(value, str) else "")
        if (result.get("test_mode") is True and url.isValid() and url.scheme() == "https"
                and url.host() == "checkout.stripe.com" and url.port(443) == 443
                and not url.userInfo() and re.fullmatch(r"/c/pay/cs_test_[A-Za-z0-9]+", url.path())
                and QDesktopServices.openUrl(url)):
            page.notice.setText("Stripe test checkout opened in your browser.")
        else:
            page.notice.setText("Could not open Stripe test checkout.")

    def checkout_failed(self, _name, message):
        page = self.active_checkout_page()
        if page is not None:
            page.notice.setText(message)

    def finished_deleted(self, record):
        if self.saved_vaels.selected_id == record["id"]:
            self.saved_vaels.set_selected(None)
        self.library_preview_id = None
        self.saved_vaels.refresh()
        self.return_from_editor()

    def edit_finished(self):
        self.editor.title.setText(self.finished_page.title.text())
        self.vael_mode = "editor"
        self.workspace.setCurrentWidget(self.editor)

    def finished_saved(self, record):
        if self.editor:
            self.editor.identifier = record["id"]
            self.editor.title.setText(record["title"])
        self.vael_saved.emit(record)

    def change_placement(self, placement):
        if not self.editor:
            return
        self.editor.setEnabled(False)
        request = self.mesh_request
        loader = self.loader or VaelLoader(None, self.library)
        self.worker.run(
            "placement:" + str(request),
            lambda: loader.editor(
                self.editor.detail, self.editor.variant_id, placement
            ),
        )

    def finished(self, kind, value):
        if kind.startswith("appearance:"):
            _, target, sequence = kind.split(":")
            if int(sequence) == self.appearance_requests.get(target):
                self.display_appearance(target, *value)
            return
        if kind.startswith("asset:"):
            if kind == f"asset:{self.asset_request}":
                self.apply_vael_asset(*value)
            return
        if ":" in kind and int(kind.split(":")[1]) != self.mesh_request:
            return
        if kind == "catalog":
            self.catalog, self.loader = value
            self.populate_categories()
            if self.view_index == 1 and self.online:
                if self.vael_loading:
                    self.load_browse_results()
                else:
                    self.start_browse()
        elif kind.startswith("product:"):
            self.open_product(value)
        elif kind.startswith("search:"):
            self.vael_loading = False
            self.batch = value
            self.update_results()
        elif kind.startswith("more:"):
            self.batch["products"].extend(value)
            self.update_results(value)
        elif kind.startswith("mesh:"):
            self.viewer.set_mesh(value)
        elif kind.startswith("editor:"):
            detail, variant_id, record = self.pending_editor
            picker = None
            if self.host:
                from personal_intelligence.data_library import pick_asset
                picker = lambda parent: pick_asset(parent, self.host, ("Images",))
            page = VaelEditor(detail, variant_id, value, self.vael_store, record=record, artwork_picker=picker)
            if not record and self.current_product_asset and str(self.current_product_asset.get("product_id")) == str(detail["product"]["id"]):
                page.atherium_asset = self.current_product_asset
            page.back_requested.connect(self.return_from_editor)
            page.template_requested.connect(self.change_placement)
            page.saved.connect(self.vael_saved)
            page.finished.connect(self.show_finished)
            self.replace_page("editor", page)
            self.vael_mode = "editor"
            self.workspace.setCurrentWidget(page)
        elif kind.startswith("placement:"):
            if self.editor:
                self.editor.replace_template(value)
                self.editor.setEnabled(True)
        elif kind in ("skins", "assets"):
            target = self.skins if kind == "skins" else self.assets
            known = {a["id"] for a in target}
            target.extend(a for a in value if a["id"] not in known)
            self.save()
            self.refresh_lists()
            if value and kind == "skins":
                self.select_skin(
                    1 + next(
                        i
                        for i, a in enumerate(self.skins)
                        if a["id"] == value[-1]["id"]
                    )
                )
            elif value:
                self.select_asset(
                    next(
                        i
                        for i, a in enumerate(self.assets)
                        if a["id"] == value[0]["id"]
                    )
                )

    def failed(self, kind, message):
        if kind.startswith("appearance:"):
            return
        if kind.startswith("asset:"):
            if kind == f"asset:{self.asset_request}":
                self.apply_vael_asset(None, None)
            return
        if ":" in kind and int(kind.split(":")[1]) != self.mesh_request:
            return
        if kind.startswith("placement:") and self.editor:
            self.editor.setEnabled(True)
            self.editor.placement.blockSignals(True)
            self.editor.placement.setCurrentIndex(self.editor.placement.findData(self.editor.canvas.template["placement"]))
            self.editor.placement.blockSignals(False)
            self.editor.notice.setText(message)
            return
        if kind.startswith("search:"):
            self.vael_loading = False
            self.notice.setText(message)
            return
        if kind.startswith("more:"):
            self.more_button.setEnabled(True)
            self.notice.setText(message)
            return
        if kind.startswith("product:"):
            self.back_to_catalog()
            self.catalog_status.setText(message)
            return
        if kind.startswith("editor:"):
            self.return_from_editor()
            self.catalog_status.setText(message)
            return
        if kind == "catalog":
            self.catalog_started = False
        self.back_to_catalog()
        self.catalog_status.setText(message)

    def return_from_editor(self):
        if self.saved_origin and self.saved_from_library:
            self.vael_mode = "catalog"
            self.choose_source(False)
            return
        if (
            self.saved_origin
            and self.host is not None
            and hasattr(self.host, "_home_section")
        ):
            main = self.host
            main._home_section("User Context")
            main._home_pages["User Context"].tabs.setCurrentIndex(2)
            return
        if hasattr(self, "detail_page"):
            self.vael_mode = "detail"
            self.workspace.setCurrentWidget(self.detail_page)
        else:
            self.back_to_catalog()

    def select_skin(self, index):
        if index == 0:
            state = self.states[max(0, self.view_index)]
            state.pop("skin_path", None)
            state["color"] = "#ffffff"
            self.viewer.set_skin(None)
            self.viewer.set_color("#ffffff")
            if self.right_panel:
                self.right_panel.show_mode(self.view_index)
            self.update_color_button()
            self.publish_appearance()
            return
        index -= 1
        if 0 <= index < len(self.skins):
            path = self.skins[index]["path"]
            self.viewer.set_skin(path)
            self.states[self.view_index]["skin_path"] = path
            if self.right_panel:
                self.right_panel.viewer.set_skin(path)
            self.publish_appearance()

    def select_asset(self, index):
        if not 0 <= index < len(self.assets):
            return
        asset = self.assets[index]
        self.states[1]["mesh_path"] = asset["path"]
        self.mesh_request += 1
        request = self.mesh_request
        if self.view_index == 1:
            self.worker.run(
                "mesh:" + str(request),
                lambda: mesh_payload(
                    asset["path"], Path(asset["path"]).stat().st_mtime_ns
                ),
            )
            self.publish_appearance()

    def import_library(self, kind):
        if kind == "Assets":
            path, _ = QFileDialog.getOpenFileName(
                self, "Import geometry seeds", "", "Atherium seeds (*.zip *.txt *.json)"
            )
            if path:
                self.worker.run(
                    "assets", lambda: import_assets(path, self.library / "assets")
                )
        else:
            paths, _ = QFileDialog.getOpenFileNames(
                self, "Import skins", "", "Images (*.png *.jpg *.jpeg *.webp)"
            )
            if paths:
                self.worker.run("skins", lambda: self.copy_skins(paths))

    def copy_skins(self, paths):
        from PIL import Image
        import hashlib

        folder = self.library / "skins"
        folder.mkdir(exist_ok=True)
        result = []
        for value in paths:
            path = Path(value)
            import io
            from PIL import ImageOps
            with Image.open(path) as image:
                image = ImageOps.exif_transpose(image)
                image.thumbnail((2048, 2048))
                buffer = io.BytesIO()
                image.convert("RGBA").save(buffer, "PNG")
            data = buffer.getvalue()
            identity = hashlib.sha256(data).hexdigest()[:20]
            target = folder / (identity + ".png")
            if not target.exists():
                target.write_bytes(data)
            result.append({"id": identity, "title": path.stem, "path": str(target)})
        return result

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and all(
            u.isLocalFile() for u in event.mimeData().urls()
        ):
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [
            Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()
        ]
        for path in paths:
            if path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                self.worker.run("skins", lambda p=path: self.copy_skins([p]))
            elif path.suffix.lower() in (".zip", ".txt", ".json"):
                self.worker.run(
                    "assets", lambda p=path: import_assets(p, self.library / "assets")
                )
        event.acceptProposedAction()

"""Product details, template-based customization, and local saved Relics."""

import html
import base64
import io
import re
import json
import math
import shutil
import time
import uuid
from pathlib import Path
from PySide6.QtCore import QBuffer, QIODevice, Qt, Signal, QRectF, QPointF, QSize, QTimer
from PySide6.QtGui import QColor, QPainter, QImage, QPixmap, QPen, QTransform, QFont, QIcon, QImageReader
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QComboBox,
    QLineEdit,
    QTextBrowser,
    QSlider,
    QFileDialog,
    QColorDialog,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QButtonGroup,
    QStyle,
    QStyleOptionSlider,
)
from .presentation import apply_icon, palette
from .media import gallery_images, templates
from .jobs import Worker
from personal_intelligence.model_explorer import CatalogGrid, LibraryCard


def save_asset_preview(asset, target, *, product_id=None):
    if not asset or not asset.get("path"):
        return False
    from PIL import Image, ImageDraw
    from .seeds import decode_seed
    import numpy as np

    mesh = decode_seed(asset["path"])
    if product_id is not None and str(mesh.product_id) != str(product_id):
        return False
    xyz = mesh.positions @ np.array([[.94, -.08, .33], [0, .97, .24], [-.34, -.22, .91]], dtype=np.float32)
    triangles = mesh.indices.reshape(-1, 3)
    if len(triangles) > 15000:
        triangles = triangles[::math.ceil(len(triangles) / 15000)]
    centers = xyz[triangles, 2].mean(axis=1)
    points = list(map(tuple, (160 + xyz[:, :2] * [113, -113]).astype(int)))
    image = Image.new("RGBA", (320, 320))
    painter = ImageDraw.Draw(image)
    for index in centers.argsort():
        face = triangles[index]
        shade = int(max(140, min(245, 200 + centers[index] * 36)))
        painter.polygon([points[i] for i in face], fill=(shade, shade, min(255, shade + 12), 255))
    image.save(target, "PNG")
    return True


def cached_product_seeds(folder, wanted):
    """Inspect the geometry headers used by the catalog's on-disk cache."""
    results = {}
    for path in folder.glob("*.geometry-seed.txt"):
        try:
            with path.open("rb") as stream:
                header = stream.read(64 * 1024)
            identifier = re.search(rb'"product_id"\s*:\s*"?(\d+)"?\s*[,}]', header)
            if not identifier:
                identifier = re.search(rb'"source_asset"\s*:\s*"[^"]*?(\d+)_', header)
            if identifier:
                product_id = identifier[1].decode("ascii")
                if product_id in wanted:
                    results[product_id] = {"path": str(path)}
        except OSError:
            continue
    return results


class ProductTile(LibraryCard):
    chosen = Signal(object)

    def __init__(self, product, parent=None):
        super().__init__(parent)
        self.product = product
        if "record" in product:
            self.setObjectName("relicLibraryCard")
            self.setToolTip("Select to preview. Click again to open.")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        image = QLabel()
        image.setAlignment(Qt.AlignCenter)
        pixmap = QPixmap()
        pixmap.loadFromData(product["image"])
        if pixmap.isNull():
            if "record" in product:
                from personal_intelligence.native_icons import symbol
                from personal_intelligence.appearance import palette
                from PySide6.QtWidgets import QApplication
                app = QApplication.instance()
                colors = palette(app.property("themeAccent") or "#ffffff", app.property("themeMode") or "dark")
                image.setPixmap(symbol("cube", colors["secondary"]).pixmap(72, 72))
                image.setMinimumHeight(150)
            else:
                image.setText("Preview unavailable")
        else:
            image.setPixmap(pixmap.scaled(220, 150, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        layout.addWidget(image)
        detail = product["detail"]
        name = QLabel(detail["product"]["name"])
        name.setWordWrap(True)
        layout.addWidget(name)
        price = detail.get("lowest_variant_price")
        label = QLabel(
            ("From " + str(price) + " " + detail.get("price_currency", ""))
            if price is not None
            else "View Relic"
        )
        label.setObjectName("muted")
        layout.addWidget(label)
        self.setCursor(Qt.PointingHandCursor)
        for widget in (image, name, label):
            widget.setAttribute(Qt.WA_TransparentForMouseEvents)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.chosen.emit(self.product)
        super().mouseReleaseEvent(event)


class ProductGrid(CatalogGrid):
    chosen = Signal(object)

    def __init__(self, parent=None):
        super().__init__(QSize(255, 265), parent)

    def populate(self, products, *, append=False):
        if not append:
            self.clear()
        cards = []
        for product in products:
            card = ProductTile(product)
            card.chosen.connect(self.chosen)
            cards.append(card)
        self.append(cards)

class ProductGallery(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.version = 0
        self.selected = 0
        self.entries = []
        self.pixmaps = {}
        self.worker = Worker(self)
        self.worker.completed.connect(self.loaded)
        self.worker.failed.connect(self.unavailable)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.image = QLabel()
        self.image.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.image.setMinimumSize(220, 220)
        self.image.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        layout.addWidget(self.image, 1)
        self.strip = QScrollArea()
        self.strip.setWidgetResizable(True)
        self.strip.setFrameShape(QScrollArea.NoFrame)
        self.strip.setFixedHeight(85)
        self.strip.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        bar = QWidget()
        self.thumbnails = QHBoxLayout(bar)
        self.thumbnails.setContentsMargins(2, 2, 2, 2)
        self.strip.setWidget(bar)
        layout.addWidget(self.strip)

    def show_images(self, entries, loader=None):
        self.version += 1
        self.entries, self.loader = entries, loader
        self.pixmaps.clear()
        while self.thumbnails.count():
            item = self.thumbnails.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if hasattr(self, "group"):
            self.group.deleteLater()
        self.group = QButtonGroup(self)
        self.thumbs = []
        remotes = []
        for index, (title, source) in enumerate(entries):
            thumb = QPushButton(str(index + 1))
            thumb.setToolTip(title)
            thumb.setAccessibleName(title)
            thumb.setIconSize(QSize(51, 51))
            thumb.setFixedSize(62, 62)
            thumb.setCheckable(True)
            self.group.addButton(thumb, index)
            self.thumbnails.addWidget(thumb)
            self.thumbs.append(thumb)
            if isinstance(source, str):
                remotes.append((index, source))
            else:
                self.set_image(index, QImage.fromData(source) if isinstance(source, bytes) else source)
        self.thumbnails.addStretch()
        self.strip.setVisible(len(entries) > 1)
        self.group.idClicked.connect(self.select)
        self.select(0)
        for index, url in remotes:
            self.worker.run(f"{self.version}:{index}", lambda url=url: loader(url))

    def set_image(self, index, image):
        if image.isNull():
            return
        pixmap = QPixmap.fromImage(image)
        self.pixmaps[index] = pixmap
        self.thumbs[index].setIcon(QIcon(pixmap))
        self.thumbs[index].setText("")

    def select(self, index):
        self.selected = index
        if index < len(self.thumbs):
            self.thumbs[index].setChecked(True)
        self.update_preview()

    def loaded(self, key, data):
        version, index = map(int, key.split(":"))
        if version == self.version:
            self.set_image(index, QImage.fromData(data))
            if self.selected == index:
                self.update_preview(failed=index not in self.pixmaps)

    def unavailable(self, key, _message):
        version, index = map(int, key.split(":"))
        if version == self.version and index == self.selected:
            self.update_preview(failed=True)

    def update_preview(self, *, failed=False):
        pixmap = self.pixmaps.get(self.selected)
        if pixmap:
            self.image.setPixmap(pixmap.scaled(self.image.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            remote = self.selected < len(self.entries) and isinstance(self.entries[self.selected][1], str)
            self.image.setText("Loading preview…" if remote and not failed else "Preview unavailable")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_preview()


class ProductPage(QWidget):
    back_requested = Signal()
    customize_requested = Signal(object, int)

    def __init__(self, product, parent=None):
        super().__init__(parent)
        self.product = product
        self.detail = product["detail"]
        layout = QVBoxLayout(self)
        back = QPushButton("‹ Back")
        back.setObjectName("modelNavButton")
        back.clicked.connect(self.back_requested)
        layout.addWidget(back, 0, Qt.AlignLeft)
        row = QHBoxLayout()
        self.gallery = ProductGallery()
        row.addWidget(self.gallery, 3)
        side = QVBoxLayout()
        title = QLabel(self.detail["product"]["name"])
        title.setWordWrap(True)
        title.setObjectName("calendarTitle")
        side.addWidget(title)
        self.variants = QComboBox()
        for variant in self.detail.get("variants", []):
            self.variants.addItem(
                variant.get("name", str(variant["id"])), variant["id"]
            )
        side.addWidget(self.variants)
        self.price = QLabel()
        self.price.setObjectName("settingsSection")
        side.addWidget(self.price)
        self.variants.currentIndexChanged.connect(self.update_variant)
        description = QTextBrowser()
        description.setFrameShape(QTextBrowser.NoFrame)
        description.setOpenExternalLinks(False)
        description.setStyleSheet("font-size: 16px;")
        description.setHtml(self.detail["product"].get("description", ""))
        side.addWidget(description, 1)
        self.customize_button = QPushButton("Customize")
        self.customize_button.setObjectName("primaryButton")
        self.customize_button.clicked.connect(
            lambda: self.customize_requested.emit(
                self.detail, int(self.variants.currentData())
            )
        )
        side.addWidget(self.customize_button)
        if not templates(self.detail):
            side.addWidget(
                QLabel(
                    "This catalog release has no customization template for this product.",
                    objectName="muted",
                )
            )
        row.addLayout(side, 2)
        layout.addLayout(row, 1)
        self.update_variant()

    def update_variant(self):
        self.update_price()
        variant_id = self.variants.currentData()
        self.customize_button.setEnabled(any(
            variant_id in t.get("catalog_variant_ids", t.get("variant_ids", ()))
            for t in templates(self.detail)
        ))
        urls = gallery_images(self.detail, variant_id)
        hero_url = self.detail["product"].get("image")
        entries = [("Product image", self.product["image"])] if self.product["image"] else []
        loader = self.product.get("image_loader")
        if loader:
            entries.extend((f"Product view {i}", url) for i, url in enumerate(urls, 2)
                           if not entries or url != hero_url)
        self.gallery.show_images(entries, loader)

    def update_price(self):
        variant = next(
            (
                v
                for v in self.detail.get("variants", [])
                if v["id"] == self.variants.currentData()
            ),
            {},
        )
        price = variant.get("lowest_price", self.detail.get("lowest_variant_price"))
        self.price.setText(
            (str(price) + " " + self.detail.get("price_currency", ""))
            if price is not None
            else ""
        )


class DesignCanvas(QWidget):
    changed = Signal()

    def __init__(self, template, image, background=None, parent=None):
        super().__init__(parent)
        self.template = template
        self.base = QImage.fromData(image)
        self.background = QImage.fromData(background) if background else QImage()
        self.layers = []
        self.active_layer = 0
        self.add_artwork(QImage())
        self.artwork = QImage()
        self.text = ""
        self.text_color = "#ffffff"
        self.scale = 0.7
        self.x = 0.0
        self.y = 0.0
        self.rotation = 0.0
        self.dragging = None
        self.loading_artwork = False
        self.loading_phase = 0
        self.loading_timer = QTimer(self)
        self.loading_timer.setInterval(45)
        self.loading_timer.timeout.connect(self.advance_loading)
        self.setMinimumSize(320, 320)

    def advance_loading(self):
        self.loading_phase = (self.loading_phase + 18) % 360
        self.update()

    def set_artwork_loading(self, loading):
        self.loading_artwork = loading
        if loading:
            self.loading_timer.start()
        else:
            self.loading_timer.stop()
        self.update()

    def area(self):
        t = self.template
        return QRectF(
            float(t["print_area_left"]),
            float(t["print_area_top"]),
            float(t["print_area_width"]),
            float(t["print_area_height"]),
        )

    def add_artwork(self, image, name="Artwork"):
        layer = {"image": image.copy(), "name": name, "scale": .7,
                 "x": 0., "y": 0., "rotation": 0.}
        if len(self.layers) == 1 and self.layers[0]["image"].isNull():
            self.layers[0] = layer
            self.active_layer = 0
        else:
            self.layers.append(layer)
            self.active_layer = len(self.layers) - 1
        self.update()

    def remove_artwork(self, index):
        if 0 <= index < len(self.layers):
            self.layers.pop(index)
            self.active_layer = min(self.active_layer, max(0, len(self.layers) - 1))
            if not self.layers:
                self.add_artwork(QImage())
            self.update()

    def snapshot(self):
        return {"layers": [{**layer, "image": layer["image"].copy()} for layer in self.layers],
                "active_layer": self.active_layer, "text": self.text,
                "text_color": self.text_color}

    def load_snapshot(self, value):
        self.layers = [{**layer, "image": layer["image"].copy()} for layer in value["layers"]]
        self.active_layer = min(value.get("active_layer", 0), max(0, len(self.layers) - 1))
        if not self.layers:
            self.add_artwork(QImage())
        self.text = value.get("text", "")
        self.text_color = value.get("text_color", "#ffffff")
        self.update()

    def has_design(self):
        return bool(self.text) or any(not layer["image"].isNull() for layer in self.layers)

    def _get_layer_value(self, key):
        return self.layers[self.active_layer][key]

    def _set_layer_value(self, key, value):
        self.layers[self.active_layer][key] = value

    artwork = property(lambda s: s._get_layer_value("image"), lambda s, v: s._set_layer_value("image", v))
    scale = property(lambda s: s._get_layer_value("scale"), lambda s, v: s._set_layer_value("scale", v))
    rotation = property(lambda s: s._get_layer_value("rotation"), lambda s, v: s._set_layer_value("rotation", v))
    x = property(lambda s: s._get_layer_value("x"), lambda s, v: s._set_layer_value("x", v))
    y = property(lambda s: s._get_layer_value("y"), lambda s, v: s._set_layer_value("y", v))

    def artwork_rect(self, layer=None):
        layer = layer or self.layers[self.active_layer]
        area = self.area()
        width = area.width() * layer["scale"]
        height = width * layer["image"].height() / max(1, layer["image"].width())
        return QRectF(
            area.center().x() + layer["x"] * area.width() / 2 - width / 2,
            area.center().y() + layer["y"] * area.height() / 2 - height / 2,
            width,
            height,
        )

    def coverage_scale(self):
        if self.artwork.isNull():
            return 1.0
        area = self.area()
        ratio = self.artwork.height() / self.artwork.width()
        angle = math.radians(self.rotation)
        rise, run = abs(math.sin(angle)), abs(math.cos(angle))
        return max(
            run + rise * area.height() / area.width(),
            (rise + run * area.height() / area.width()) / ratio,
        )

    def fill_print_area(self):
        if self.artwork.isNull():
            return
        self.x = self.y = 0.
        self.scale = self.coverage_scale()
        self.changed.emit()
        self.update()

    def draw_design(self, painter):
        area = self.area()
        painter.save()
        painter.setClipRect(area)
        for layer in self.layers:
            if layer["image"].isNull():
                continue
            rect = self.artwork_rect(layer)
            painter.save()
            painter.translate(rect.center())
            painter.rotate(layer["rotation"])
            painter.drawImage(
                QRectF(
                    -rect.width() / 2, -rect.height() / 2, rect.width(), rect.height()
                ),
                layer["image"],
            )
            painter.restore()
        if self.text:
            painter.setPen(QColor(self.text_color))
            font = QFont(".AppleSystemUIFont")
            font.setPixelSize(max(12, int(area.width() * 0.075)))
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(
                area.adjusted(0, area.height() * 0.62, 0, 0),
                Qt.AlignHCenter | Qt.AlignTop,
                self.text,
            )
        painter.restore()

    def compose(self, painter, guides=False):
        t = self.template
        whole = QRectF(0, 0, float(t["template_width"]), float(t["template_height"]))
        painter.fillRect(whole, QColor(t.get("background_color") or "#f3f3f5"))
        if not self.background.isNull():
            painter.drawImage(whole, self.background)
        if t.get("template_positioning") == "overlay":
            self.draw_design(painter)
            painter.drawImage(whole, self.base)
        else:
            painter.drawImage(whole, self.base)
            self.draw_design(painter)
        if guides:
            painter.setPen(
                QPen(QColor("#0a84ff"), max(1, whole.width() / 450), Qt.DashLine)
            )
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(self.area())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        t = self.template
        scale = min(
            self.width() / float(t["template_width"]),
            self.height() / float(t["template_height"]),
        )
        left = (self.width() - float(t["template_width"]) * scale) / 2
        top = (self.height() - float(t["template_height"]) * scale) / 2
        self.transform = QTransform().translate(left, top).scale(scale, scale)
        painter.setTransform(self.transform)
        self.compose(painter, True)
        painter.resetTransform()
        if self.loading_artwork:
            area = self.transform.mapRect(self.area())
            frame = QRectF(0, 0, area.width() * .7, min(area.height(), area.width() * .7))
            frame.moveCenter(area.center())
            painter.setPen(QPen(QColor("#0a84ff"), 2, Qt.DashLine))
            painter.drawRoundedRect(frame, 4, 4)
            painter.setPen(QPen(QColor("#0a84ff"), 3))
            center = frame.center()
            painter.drawArc(QRectF(center.x() - 10, center.y() - 10, 20, 20), self.loading_phase * 16, 250 * 16)
        if not self.artwork.isNull():
            handle_pen = QPen(QColor("#0a84ff"), 2)
            painter.setPen(handle_pen)
            painter.setBrush(QColor("#ffffff"))
            for corner in self.artwork_corners():
                handle = self.transform.map(corner)
                painter.drawRoundedRect(QRectF(handle.x() - 4, handle.y() - 4, 8, 8), 2, 2)
        painter.end()

    def artwork_corners(self):
        rect = self.artwork_rect()
        center = rect.center()
        rotate = QTransform().translate(center.x(), center.y()).rotate(self.rotation).translate(-center.x(), -center.y())
        return [rotate.map(p) for p in (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft())]

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton or self.artwork.isNull() or not hasattr(self, "transform"):
            return
        pointer = event.position()
        corners = self.artwork_corners()
        for index, corner in enumerate(corners):
            if (self.transform.map(corner) - pointer).manhattanLength() <= 16:
                anchor = corners[(index + 2) % 4]
                self.dragging = ("resize", anchor, corner - anchor, self.scale)
                self.setCursor(Qt.SizeAllCursor)
                return
        inverse, ok = self.transform.inverted()
        if ok:
            rect = self.artwork_rect()
            center = rect.center()
            unrotate = QTransform().translate(center.x(), center.y()).rotate(-self.rotation).translate(-center.x(), -center.y())
            if rect.contains(unrotate.map(inverse.map(pointer))):
                self.dragging = ("move", pointer)

    def mouseMoveEvent(self, event):
        if self.dragging is None:
            return
        transform = getattr(self, "transform", QTransform())
        inverse, ok = transform.inverted()
        if not ok:
            return
        area = self.area()
        pointer = inverse.map(event.position())
        if self.dragging[0] == "resize":
            _, anchor, vector, start_scale = self.dragging
            factor = QPointF.dotProduct(pointer - anchor, vector) / QPointF.dotProduct(vector, vector)
            maximum = max(2., self.coverage_scale() * 1.5, start_scale)
            self.scale = max(.10, min(maximum, start_scale * factor))
            center = anchor + vector * (self.scale / start_scale / 2)
        else:
            center = self.artwork_rect().center() + pointer - inverse.map(self.dragging[1])
            self.dragging = ("move", event.position())
        self.x = max(-1, min(1, 2 * (center.x() - area.center().x()) / area.width()))
        self.y = max(-1, min(1, 2 * (center.y() - area.center().y()) / area.height()))
        self.changed.emit()
        self.update()

    def mouseReleaseEvent(self, event):
        self.dragging = None
        self.unsetCursor()

    def preview(self):
        t = self.template
        image = QImage(
            700,
            round(700 * float(t["template_height"]) / float(t["template_width"])),
            QImage.Format_ARGB32_Premultiplied,
        )
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.scale(
            image.width() / float(t["template_width"]),
            image.height() / float(t["template_height"]),
        )
        self.compose(painter)
        painter.end()
        return image

    def print_image(self, detail):
        styles = detail.get("mockup_data", {}).get("mockup_styles", {})
        styles = styles.get("data", []) if isinstance(styles, dict) else []
        style = next(
            (
                s
                for s in styles
                if s.get("placement") == self.template["placement"]
                and s.get("technique") == self.template.get("technique")
            ),
            None,
        )
        if not style:
            raise ValueError("Print dimensions and DPI are missing from this release.")
        width = round(float(style["print_area_width"]) * float(style.get("dpi", 300)))
        height = round(float(style["print_area_height"]) * float(style.get("dpi", 300)))
        if width < 1 or height < 1 or width * height > 36_000_000:
            raise ValueError("Unsupported print dimensions.")
        image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        area = self.area()
        painter.scale(width / area.width(), height / area.height())
        painter.translate(-area.left(), -area.top())
        self.draw_design(painter)
        painter.end()
        return image

    def state(self):
        return {
            "scale": self.scale,
            "x": self.x,
            "y": self.y,
            "rotation": self.rotation,
            "text": self.text,
            "text_color": self.text_color,
            "active_layer": self.active_layer,
            "layers": [{k: v for k, v in layer.items() if k != "image"} for layer in self.layers],
        }


class VaelStore:
    def __init__(self, root):
        self.catalog_loader = None
        self.preview_cache = {}
        self.root = Path(root) / "Vaels"
        self.root.mkdir(parents=True, exist_ok=True)

    def load_previews(self, records):
        pending = {}
        for record in records:
            pid = record.get("product", {}).get("product", {}).get("id")
            if pid is not None:
                pending[str(pid)] = record.get("atherium_asset")
        root = getattr(self, "catalog_cache", None)
        cache = cached_product_seeds(root, pending) if root else {}
        results = {}
        loader = None
        for product_id, saved in pending.items():
            candidates = (saved, cache.get(product_id))
            for asset in candidates:
                try:
                    target = io.BytesIO()
                    if save_asset_preview(asset, target, product_id=product_id):
                        results[product_id] = (target.getvalue(), asset)
                        break
                except (OSError, ValueError, KeyError):
                    continue
            if product_id in results or not self.catalog_loader:
                continue
            try:
                if loader is None:
                    loader = self.catalog_loader()
                asset, _ = loader.product_asset(product_id)
                target = io.BytesIO()
                if save_asset_preview(asset, target, product_id=product_id):
                    results[product_id] = (target.getvalue(), asset)
            except (OSError, ValueError, KeyError):
                continue
        return results

    def records(self):
        result = []
        for path in self.root.glob("*/Metadata.txt"):
            if path.parent.name.startswith(".") or path.parent.is_symlink():
                continue
            try:
                value = json.loads(path.read_text())
                value["folder"] = str(path.parent)
                result.append(value)
            except (OSError, ValueError):
                continue
        return sorted(result, key=lambda r: r.get("title", "").casefold())

    def delete(self, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
            raise ValueError("Invalid Relic identifier.")
        folder = self.root / identifier
        if folder.is_symlink() or not (folder / "Metadata.txt").is_file():
            raise ValueError("This Relic is no longer in your library.")
        removed = self.root / (".deleted-" + uuid.uuid4().hex)
        folder.rename(removed)
        shutil.rmtree(removed)

    def save_exports(self, title, detail, variant_id, exports, identifier=None, asset=None):
        identifier = identifier or uuid.uuid4().hex
        if len(identifier) != 32 or any(c not in "0123456789abcdef" for c in identifier):
            raise ValueError("Invalid Relic identifier.")
        folder = self.root / identifier
        folder.mkdir(exist_ok=True)
        revision = "design-" + uuid.uuid4().hex
        target = folder / revision
        target.mkdir()
        placements = []
        try:
            for index, export in enumerate(exports):
                prefix = f"{revision}/{index}"
                (folder / prefix).mkdir()
                files = []
                for i, image in enumerate(export["images"]):
                    if image.isNull():
                        files.append("")
                        continue
                    name = f"{prefix}/Art-{i}.png"
                    if not image.save(str(folder / name), "PNG"):
                        raise IOError("Could not save artwork.")
                    files.append(name)
                paths = {}
                for key, image in (("mockup", export["preview"]), ("printfile", export["print_image"])):
                    name = f"{prefix}/{key}.png"
                    if image.isNull() or not image.save(str(folder / name), "PNG"):
                        raise IOError("Could not save " + key)
                    paths[key] = name
                placements.append({"template": export["template"], "design": export["state"],
                                   "artworks": files, **paths})
            if not placements:
                raise ValueError("Add a design before saving.")
            first = placements[0]
            record = {"schema": "vael-design-v2", "status": "finished", "id": identifier,
                      "title": title, "product": detail, "variant_id": variant_id,
                      "placements": placements, "template": first["template"],
                      "design": first["design"], "mockup": first["mockup"],
                      "printfile": first["printfile"], "artwork": first["artworks"][0] if first["artworks"] else ""}
            if asset:
                record["atherium_asset"] = dict(asset)
                try:
                    if save_asset_preview(asset, target / "Atherium.png"):
                        record["atherium_preview"] = f"{revision}/Atherium.png"
                except (OSError, ValueError, KeyError):
                    pass
            temporary = folder / "Metadata.tmp"
            temporary.write_text(json.dumps(record, indent=2))
            temporary.replace(folder / "Metadata.txt")
        except Exception:
            shutil.rmtree(target)
            raise
        record["folder"] = str(folder)
        return record

    def save(
        self,
        title,
        detail,
        variant_id,
        template,
        state,
        artwork,
        preview,
        print_image,
        identifier=None,
    ):
        identifier = identifier or uuid.uuid4().hex
        if (
            not all(c in "0123456789abcdef" for c in identifier)
            or len(identifier) != 32
        ):
            raise ValueError("Invalid Relic identifier.")
        folder = self.root / identifier
        folder.mkdir(exist_ok=True)
        for name, image in (
            ("Art.png", artwork),
            ("Mockup.png", preview),
            ("Print.png", print_image),
        ):
            if not image.isNull() and not image.save(str(folder / name), "PNG"):
                raise IOError("Could not save " + name)
        record = {
            "id": identifier,
            "title": title,
            "product": detail,
            "variant_id": variant_id,
            "template": template,
            "design": state,
            "artwork": "Art.png",
            "mockup": "Mockup.png",
            "printfile": "Print.png",
        }
        temporary = folder / "Metadata.tmp"
        temporary.write_text(json.dumps(record, indent=2))
        temporary.replace(folder / "Metadata.txt")
        return record


class VaelEditor(QWidget):
    back_requested = Signal()
    saved = Signal(object)
    finished = Signal(object)
    template_requested = Signal(str)

    def __init__(self, detail, variant_id, prepared, store, parent=None, record=None, artwork_picker=None):
        super().__init__(parent)
        self.worker = Worker(self)
        self.worker.completed.connect(self.saved_record)
        self.worker.failed.connect(self.save_failed)
        self.detail = detail
        self.variant_id = variant_id
        self.store = store
        self.artwork_picker = artwork_picker
        self.artwork_pending = False
        self.atherium_asset = (record or {}).get("atherium_asset")
        self.identifier = record.get("id") if record else None
        self.placement_designs = {}
        self.placement_exports = {}
        self.loaded_exports = {}
        template, image, background = prepared
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        back = QPushButton("‹ Product")
        back.setObjectName("modelNavButton")
        back.clicked.connect(self.back_requested)
        row.addWidget(back)
        row.addStretch()
        self.title = QLineEdit(record.get("title", "") if record else "")
        self.title.setPlaceholderText("Name this Relic")
        self.title.setStyleSheet("border-radius: 16px;")
        row.addWidget(self.title, 1)
        self.save_button = QPushButton("Finish")
        self.save_button.setObjectName("primaryButton")
        self.save_button.setStyleSheet("border-radius: 16px;")
        self.save_button.clicked.connect(self.finish)
        row.addWidget(self.save_button)
        layout.addLayout(row)
        body = QHBoxLayout()
        controls = QVBoxLayout()
        self.placement = QComboBox()
        placements = sorted(
            {
                t["placement"]
                for t in templates(detail)
                if variant_id in t.get("catalog_variant_ids", t.get("variant_ids", []))
            }
        )
        for placement in placements:
            self.placement.addItem(placement.replace("_", " ").title(), placement)
        self.placement.setCurrentIndex(self.placement.findData(template["placement"]))
        self.placement.currentIndexChanged.connect(
            lambda: self.template_requested.emit(self.placement.currentData())
        )
        controls.addWidget(QLabel("Placement"))
        controls.addWidget(self.placement)
        self.artwork_button = QPushButton("Artwork +")
        self.artwork_button.clicked.connect(self.import_artwork)
        controls.addWidget(self.artwork_button)
        self.artwork_shelf = QWidget()
        self.artwork_layout = QHBoxLayout(self.artwork_shelf)
        self.artwork_layout.setContentsMargins(0, 0, 0, 0)
        artwork_scroll = QScrollArea()
        artwork_scroll.setWidgetResizable(True)
        artwork_scroll.setFrameShape(QScrollArea.NoFrame)
        artwork_scroll.setFixedSize(250, 100)
        artwork_scroll.setWidget(self.artwork_shelf)
        controls.addWidget(artwork_scroll)
        self.text = QLineEdit()
        self.text.setPlaceholderText("Add text")
        self.text.textChanged.connect(self.set_text)
        controls.addWidget(self.text)
        color = QPushButton("Text color")
        color.setObjectName("modelNavButton")
        color.clicked.connect(self.choose_text_color)
        controls.addWidget(color)
        fill = QPushButton("Fill print area")
        controls.addWidget(fill)
        self.sliders = {}
        for key, label, low, high, default in (
            ("scale", "Size", 10, 100, 70),
            ("rotation", "Rotation", -180, 180, 0),
            ("x", "Horizontal", -100, 100, 0),
            ("y", "Vertical", -100, 100, 0),
        ):
            controls.addWidget(QLabel(label))
            slider = QSlider(Qt.Horizontal)
            slider.setRange(low, high)
            slider.setValue(default)
            slider.valueChanged.connect(lambda v, k=key: self.set_value(k, v))
            controls.addWidget(slider)
            self.sliders[key] = slider
        controls.addWidget(
            QLabel("Drag artwork inside the dashed print area.", objectName="muted")
        )
        controls.addStretch()
        body.addLayout(controls)
        self.canvas = DesignCanvas(template, image, background)
        self.canvas.changed.connect(self.sync_sliders)
        fill.clicked.connect(self.canvas.fill_print_area)
        body.addWidget(self.canvas, 1)
        layout.addLayout(body, 1)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setObjectName("muted")
        layout.addWidget(self.notice)
        if record:
            folder = Path(record["folder"])
            for placement in record.get("placements", []):
                state = placement["design"]
                images = [QImage(str(folder / name)) if name else QImage() for name in placement["artworks"]]
                layers = [{**layer, "image": image} for layer, image in zip(state.get("layers", []), images)]
                key = placement["template"]["placement"]
                self.placement_designs[key] = {"layers": layers, "active_layer": state.get("active_layer", 0),
                                               "text": state.get("text", ""), "text_color": state.get("text_color", "#ffffff")}
                self.loaded_exports[key] = {"template": placement["template"], "state": state,
                                            "images": images, "preview": QImage(str(folder / placement["mockup"])),
                                            "print_image": QImage(str(folder / placement["printfile"]))}
            key = template["placement"]
            if key in self.placement_designs:
                self.canvas.load_snapshot(self.placement_designs[key])
            else:
                self.canvas.artwork = QImage(str(folder / record.get("artwork", "Art.png")))
                for key in ("scale", "x", "y", "rotation", "text", "text_color"):
                    if key in record["design"]:
                        setattr(self.canvas, key, record["design"][key])
        self.sync_controls()

    def remember_placement(self):
        key = self.canvas.template["placement"]
        self.placement_designs[key] = self.canvas.snapshot()
        self.placement_exports[key] = (dict(self.canvas.template), self.canvas.base.copy(), self.canvas.background.copy())

    def replace_template(self, prepared):
        self.remember_placement()
        template, image, background = prepared
        self.canvas.template = template
        self.canvas.base = QImage.fromData(image)
        self.canvas.background = QImage.fromData(background) if background else QImage()
        self.canvas.load_snapshot(self.placement_designs.get(template["placement"],
            {"layers": [], "text": "", "text_color": "#ffffff"}))
        self.sync_controls()

    def sync_controls(self):
        self.text.blockSignals(True)
        self.text.setText(self.canvas.text)
        self.text.blockSignals(False)
        self.sync_sliders()
        self.refresh_artwork()

    def refresh_artwork(self):
        while self.artwork_layout.count():
            item = self.artwork_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for index, layer in enumerate(self.canvas.layers):
            if layer["image"].isNull():
                continue
            tile = QWidget()
            tile.setFixedSize(76, 80)
            select = QPushButton(tile)
            select.setGeometry(0, 8, 70, 70)
            from PySide6.QtGui import QIcon
            select.setIcon(QIcon(QPixmap.fromImage(layer["image"])))
            select.setIconSize(QSize(58, 58))
            select.setCheckable(True)
            select.setStyleSheet("QPushButton {padding:3px;border:1px solid #777;border-radius:8px;} QPushButton:checked {border:3px solid palette(text);}")
            select.setChecked(index == self.canvas.active_layer)
            select.setAccessibleName("Edit " + layer.get("name", "artwork"))
            select.setToolTip(layer.get("name", "Artwork"))
            select.clicked.connect(lambda _, i=index: self.select_artwork(i))
            remove = QPushButton("×", tile)
            remove.setStyleSheet("QPushButton {background:#333;color:white;font-size:17px;padding:0;border:none;border-radius:10px;}")
            remove.setGeometry(52, 0, 23, 23)
            remove.setAccessibleName("Remove " + layer.get("name", "artwork"))
            remove.clicked.connect(lambda _, i=index: self.remove_artwork(i))
            remove.raise_()
            self.artwork_layout.addWidget(tile)
        self.artwork_layout.addStretch()

    def select_artwork(self, index):
        self.canvas.active_layer = index
        self.canvas.update()
        self.sync_controls()

    def remove_artwork(self, index):
        self.canvas.remove_artwork(index)
        self.sync_controls()

    def set_value(self, key, value):
        setattr(self.canvas, key, value / 100 if key != "rotation" else value)
        self.canvas.update()
        if key == "rotation":
            self.sync_sliders()

    def set_text(self, value):
        self.canvas.text = value
        self.canvas.update()

    def sync_sliders(self):
        for key, slider in self.sliders.items():
            slider.blockSignals(True)
            if key == "scale":
                slider.setMaximum(math.ceil(max(2., self.canvas.coverage_scale() * 1.5, self.canvas.scale) * 100))
            slider.setValue(
                round(getattr(self.canvas, key) * (100 if key != "rotation" else 1))
            )
            slider.blockSignals(False)

    def choose_text_color(self):
        color = QColorDialog.getColor(
            QColor(self.canvas.text_color), self, "Text color"
        )
        if color.isValid():
            self.canvas.text_color = color.name()
            self.canvas.update()

    def import_artwork(self):
        if self.artwork_pending:
            return
        path = self.artwork_picker(self) if self.artwork_picker else None
        if not path:
            return
        path = Path(path)
        self.artwork_pending = True
        self.artwork_button.setEnabled(False)
        self.save_button.setEnabled(False)
        self.placement.setEnabled(False)
        self.canvas.set_artwork_loading(True)
        self.notice.setText("Loading artwork…")
        self.worker.run("artwork", lambda: (path.name, read_artwork(path)))

    def artwork_ready(self, name, image):
        self.reset_artwork_loading()
        pixels = sum(layer["image"].width() * layer["image"].height() for layer in self.canvas.layers)
        if len(self.canvas.layers) >= 16 or pixels + image.width() * image.height() > 64_000_000:
            self.notice.setText("Remove an image before adding more artwork.")
            return
        self.canvas.add_artwork(image, name)
        self.sync_controls()

    def reset_artwork_loading(self):
        self.artwork_pending = False
        self.artwork_button.setEnabled(True)
        self.save_button.setEnabled(True)
        self.placement.setEnabled(True)
        self.canvas.set_artwork_loading(False)
        self.notice.clear()

    def finish(self):
        self.remember_placement()
        exports = dict(self.loaded_exports)
        try:
            for key, snapshot in self.placement_designs.items():
                if key not in self.placement_exports:
                    continue
                template, base, background = self.placement_exports[key]
                canvas = DesignCanvas(template, b"")
                try:
                    canvas.base, canvas.background = base, background
                    canvas.load_snapshot(snapshot)
                    if not canvas.has_design():
                        exports.pop(key, None)
                        continue
                    exports[key] = {"template": template, "state": canvas.state(),
                                    "images": [layer["image"].copy() for layer in canvas.layers],
                                    "preview": canvas.preview(), "print_image": canvas.print_image(self.detail)}
                finally:
                    canvas.deleteLater()
            if not exports:
                self.notice.setText("Add artwork or text before finishing.")
                return
            self.finished.emit({"title": self.title.text().strip(), "detail": self.detail,
                                "variant_id": self.variant_id, "id": self.identifier,
                                "atherium_asset": self.atherium_asset,
                                "exports": list(exports.values())})
        except Exception as error:
            self.notice.setText("Could not finish: " + str(error))

    def save(self):
        if not self.title.text().strip():
            self.notice.setText("Name your Relic before saving.")
            return
        if self.canvas.artwork.isNull() and not self.canvas.text:
            self.notice.setText("Add artwork or text before saving.")
            return
        try:
            args = (
                self.title.text().strip(),
                self.detail,
                self.variant_id,
                dict(self.canvas.template),
                self.canvas.state(),
                self.canvas.artwork.copy(),
                self.canvas.preview(),
                self.canvas.print_image(self.detail),
                self.identifier,
            )
            self.save_button.setEnabled(False)
            self.notice.setText("Saving Relic…")
            self.worker.run("save", lambda: self.store.save(*args))
        except Exception as error:
            self.notice.setText("Could not save: " + str(error))

    def saved_record(self, kind, record):
        if kind == "artwork":
            self.artwork_ready(*record)
            return
        self.identifier = record["id"]
        self.save_button.setEnabled(True)
        self.notice.setText("Saved in Relicks → Your library and User Context → Relicks")
        self.saved.emit(record)

    def save_failed(self, kind, message):
        if kind == "artwork":
            self.reset_artwork_loading()
            self.notice.setText(message)
            return
        self.save_button.setEnabled(True)
        self.notice.setText("Could not save: " + message)


def read_artwork(path):
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > 6000:
        reader.setScaledSize(size.scaled(6000, 6000, Qt.KeepAspectRatio))
    image = reader.read()
    if image.isNull() or image.width() * image.height() > 36_000_000:
        raise ValueError("This image could not be decoded at a printable size.")
    return image


class OrderSlider(QSlider):
    ordered = Signal()

    def __init__(self):
        super().__init__(Qt.Horizontal)
        self.setRange(0, 100)
        self.setMinimumWidth(160)
        self.setMinimumHeight(40)
        self.setAccessibleName("Slide to order")
        self.setToolTip("Drag the arrow to checkout, or press Enter")
        self.setStyleSheet("""
            QSlider::groove:horizontal {height: 34px; background: transparent;}
            QSlider::sub-page:horizontal {background: transparent;}
            QSlider::handle:horizontal {width: 36px; height: 32px; background: transparent; border: none;}
        """)
        self.sliderReleased.connect(self.release_order)
        self.animation = QTimer(self)
        self.animation.setInterval(55)
        self.animation.timeout.connect(self.update)
        self.animation.start()

    def release_order(self):
        complete = self.value() >= 94
        self.setValue(0)
        if complete:
            self.ordered.emit()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.ordered.emit()
            event.accept()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        handle = self.style().subControlRect(QStyle.CC_Slider, option, QStyle.SC_SliderHandle, self)
        painter = QPainter(self)
        app = QApplication.instance()
        theme = palette(app.property("themeAccent") or "#ffffff", app.property("themeMode") or "dark")
        track = self.rect().adjusted(0, 3, 0, -3)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(theme["raised"]))
        painter.drawRoundedRect(track, track.height() / 2, track.height() / 2)
        progress = QColor(theme["accent"])
        progress.setAlpha(85)
        painter.setBrush(progress)
        painter.drawRoundedRect(track.adjusted(0, 0, handle.center().x() - track.right(), 0), 16, 16)
        painter.setBrush(QColor(theme["accent"]))
        painter.drawRoundedRect(handle, 16, 16)
        painter.setPen(QColor(theme["action_ink"]))
        painter.drawText(handle, Qt.AlignCenter, "→")
        ink = QColor(theme["ink"])
        ink.setAlpha(round(155 + 75 * math.sin(time.monotonic() * 3)))
        painter.setPen(ink)
        if self.value() < 37:
            painter.drawText(self.rect().adjusted(handle.right() + 4, 0, 0, 0), Qt.AlignCenter, "Slide to order")


def additional_design_views(detail, variant_id, designs, load_image):
    """Composite the print-ready artwork into each compatible published template."""
    published = gallery_images(detail, variant_id)
    order = {url: index for index, url in enumerate(published)}
    mapped = {
        (entry["template"]["placement"], entry["template"].get("technique")): entry
        for entry in designs
    }
    rows = sorted(templates(detail), key=lambda template: order.get(template.get("image_url"), len(order)))
    used = {entry["template"].get("image_url") for entry in designs}
    result = []
    for template in rows:
        key = template["placement"], template.get("technique")
        design = mapped.get(key)
        url = template.get("image_url")
        if (not design or not url or url in used
                or str(variant_id) not in {str(item) for item in template.get("catalog_variant_ids", template.get("variant_ids", ()))}
                or design["print_image"].isNull()):
            continue
        used.add(url)
        try:
            base = QImage.fromData(load_image(url))
            background_url = template.get("background_url")
            background = QImage.fromData(load_image(background_url)) if background_url else QImage()
        except (OSError, RuntimeError, ValueError):
            continue
        if base.isNull():
            continue
        width, height = float(template["template_width"]), float(template["template_height"])
        if not (width > 0 and height > 0):
            continue
        whole = QRectF(0, 0, width, height)
        area = QRectF(*(float(template["print_area_" + part]) for part in ("left", "top", "width", "height")))
        ratio = 900 / max(width, height)
        preview = QImage(max(1, round(width * ratio)), max(1, round(height * ratio)), QImage.Format_ARGB32_Premultiplied)
        preview.fill(QColor(template.get("background_color") or "#f3f3f5"))
        painter = QPainter(preview)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.scale(ratio, ratio)
        if not background.isNull():
            painter.drawImage(whole, background)
        if template.get("template_positioning") == "overlay":
            painter.drawImage(area, design["print_image"])
            painter.drawImage(whole, base)
        else:
            painter.drawImage(whole, base)
            painter.drawImage(area, design["print_image"])
        painter.end()
        title = template.get("title") or template.get("name") or key[0].replace("_", " ").title()
        result.append((str(title), preview))
    return result


def printful_mockup_request(detail, variant_id, exports, style_names):
    layouts = []
    for export in exports:
        image = export["print_image"]
        if image.isNull():
            continue
        if max(image.width(), image.height()) > 1500:
            image = image.scaled(1500, 1500, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        pixels = QBuffer()
        pixels.open(QIODevice.WriteOnly)
        if not image.save(pixels, "PNG"):
            raise ValueError("Could not prepare artwork for Printful.")
        template = export["template"]
        layouts.append({"placement": template["placement"], "technique": template.get("technique"),
                        "png": base64.b64encode(bytes(pixels.data())).decode("ascii")})
    if len(layouts) > 16 or sum(len(entry["png"]) for entry in layouts) > 8 * 1024 * 1024:
        raise ValueError("This design is too large to send for product photos.")
    if not layouts:
        raise ValueError("Add artwork before generating product photos.")
    return {"product_id": int(detail["product"]["id"]), "variant_id": int(variant_id),
            "style_ids": list(style_names)[:50], "placements": layouts}


def printful_mockup_styles(detail, exports):
    styles = detail.get("mockup_data", {}).get("mockup_styles") or {}
    rows = styles.get("data", ()) if isinstance(styles, dict) else styles
    placements = {(entry["template"]["placement"], entry["template"].get("technique"))
                  for entry in exports if not entry["print_image"].isNull()}
    result = {}
    for row in rows:
        if (row.get("placement"), row.get("technique")) not in placements:
            continue
        for style in row.get("mockup_styles", ()):
            if isinstance(style.get("id"), int):
                result.setdefault(style["id"], style.get("view_name") or style.get("name") or row["placement"])
    return result


class FinishedVael(QWidget):
    edit_requested = Signal()
    back_requested = Signal()
    saved = Signal(object)
    order_requested = Signal(object)
    deleted = Signal(object)

    def __init__(self, store, *, design=None, record=None, image_loader=None, token_provider=None, parent=None):
        super().__init__(parent)
        self.store, self.design, self.record = store, design, record
        self.saving = False
        self.order_pending = False
        self.saved_title = record["title"] if record else None
        self.worker = Worker(self)
        self.worker.completed.connect(self.saved_record)
        self.worker.failed.connect(self.save_failed)
        self.gallery_worker = Worker(self)
        self.gallery_worker.completed.connect(self.gallery_ready)
        self.photo_worker = Worker(self)
        self.photo_worker.completed.connect(self.photos_ready)
        self.photo_worker.failed.connect(self.photos_failed)
        self.photo_timer = QTimer(self, interval=4500, singleShot=True)
        self.photo_timer.timeout.connect(self.poll_photos)
        self.token_provider = token_provider
        self.image_loader = image_loader
        self.photo_ticket = None
        self.photo_deadline = 0
        self.photo_names = {}
        self.local_views = []
        self.photo_entries = []
        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        back = QPushButton("‹ Back")
        back.setObjectName("modelNavButton")
        back.clicked.connect(self.back_requested)
        header.addWidget(back)
        header.addStretch()
        edit = QPushButton("Edit")
        edit.setStyleSheet("background:transparent;border:none;")
        apply_icon(edit, "pencil")
        edit.clicked.connect(self.edit_requested)
        header.addWidget(edit)
        self.photos_button = QPushButton("Generate product photos")
        self.photos_button.setToolTip("Use Printful to create product photos with your design.")
        self.photos_button.clicked.connect(self.generate_photos)
        self.photos_button.hide()
        header.addWidget(self.photos_button)
        self.delete_button = QPushButton("Delete Relic")
        self.delete_button.setVisible(record is not None)
        self.delete_button.clicked.connect(self.delete)
        header.addWidget(self.delete_button)
        layout.addLayout(header)
        row = QHBoxLayout()
        self.gallery = ProductGallery()
        row.addWidget(self.gallery, 3)
        side = QVBoxLayout()
        self.title = QLineEdit(record["title"] if record else design["title"])
        self.title.setReadOnly(record is not None)
        self.title.setPlaceholderText("Name your Relic")
        side.addWidget(self.title)
        detail = record["product"] if record else design["detail"]
        variant_id = record["variant_id"] if record else design["variant_id"]
        variant = next((v for v in detail.get("variants", []) if v["id"] == variant_id), {})
        title = QLabel(detail["product"]["name"], objectName="calendarTitle")
        title.setWordWrap(True)
        side.addWidget(title)
        summary = QLabel(variant.get("name", str(variant_id)))
        summary.setWordWrap(True)
        side.addWidget(summary)
        amount = variant.get("lowest_price", detail.get("lowest_variant_price"))
        if amount is not None:
            side.addWidget(QLabel(f'{amount} {detail.get("price_currency", "")}', objectName="settingsSection"))
        description = QTextBrowser()
        description.setFrameShape(QTextBrowser.NoFrame)
        description.setOpenExternalLinks(False)
        description.setStyleSheet("font-size: 16px;")
        description.setHtml(detail["product"].get("description", ""))
        side.addWidget(description, 1)
        if record:
            rows = record.get("placements") or [record]
            folder = Path(record["folder"])
            exports = [
                {**entry, "preview": QImage(str(folder / entry.get("mockup", "Mockup.png"))),
                 "print_image": QImage(str(folder / entry.get("printfile", "Print.png")))}
                for entry in rows
            ]
        else:
            exports = design["exports"]
        self.photo_names = printful_mockup_styles(detail, exports)
        self.photo_inputs = detail, variant_id, exports
        self.photos_button.setVisible(bool(image_loader and token_provider and self.photo_names))
        self.design_views = [(entry["template"]["placement"].replace("_", " ").title(), entry["preview"])
                             for entry in exports]
        self.gallery.show_images(self.design_views)
        if image_loader:
            self.gallery_worker.run("views", lambda: additional_design_views(detail, variant_id, exports, image_loader))
        self.notice = QLabel("Saved in Relicks → Your library and User Context → Relicks" if record else "")
        self.notice.setWordWrap(True)
        side.addWidget(self.notice)
        cached = self.photo_cache_path()
        if cached and cached.is_file() and image_loader:
            try:
                self.set_photo_entries(json.loads(cached.read_text()))
            except (ValueError, OSError, TypeError):
                pass
        actions = QHBoxLayout()
        self.save_button = QPushButton("Saved" if record else "Save Relic")
        self.save_button.setEnabled(record is None)
        self.save_button.clicked.connect(self.save)
        actions.addWidget(self.save_button)
        self.order_slider = OrderSlider()
        self.order_slider.ordered.connect(self.order)
        actions.addWidget(self.order_slider, 1)
        side.addLayout(actions)
        row.addLayout(side, 2)
        layout.addLayout(row, 1)
        self.title.textChanged.connect(lambda: self.save_button.setEnabled(
            not self.saving and self.design is not None and self.title.text().strip() != self.saved_title))

    def gallery_ready(self, _name, views):
        if views:
            self.local_views = views
            if not self.photo_entries:
                self.refresh_gallery()

    def refresh_gallery(self):
        selected = self.gallery.selected
        entries = self.photo_entries + self.design_views + self.local_views
        self.gallery.show_images(entries, self.image_loader)
        if not self.photo_entries:
            self.gallery.select(min(selected, len(entries) - 1))

    def photo_cache_path(self):
        if not self.record:
            return None
        mockup = Path(self.record.get("mockup", "Mockup.png"))
        if len(mockup.parts) >= 2 and re.fullmatch(r"design-[0-9a-f]{32}", mockup.parts[0]):
            return Path(self.record["folder"]) / mockup.parts[0] / "photos.json"

    def set_photo_entries(self, rows):
        from urllib.parse import urlsplit

        entries = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("url"), str):
                continue
            url = urlsplit(row["url"])
            host = url.hostname or ""
            if (url.scheme != "https" or url.username or url.password or url.port
                    or not (host.endswith(".printful.com")
                            or re.fullmatch(r"printful-[a-z0-9-]+\.s3(?:[-.][a-z0-9-]+)?\.amazonaws\.com", host))):
                continue
            entries.append((self.photo_names.get(row.get("style"), "Product photo"), row["url"]))
        if entries:
            self.photo_entries = entries
            self.refresh_gallery()
        return bool(entries)

    def generate_photos(self):
        if self.photo_ticket:
            self.photo_deadline = time.monotonic() + 90
            self.photos_button.setEnabled(False)
            self.notice.setText("Finishing your Printful product photos…")
            self.poll_photos()
            return
        token = self.token_provider()
        if not token:
            self.notice.setText("Sign in to generate Printful product photos.")
            return
        answer = QMessageBox.question(
            self, "Generate product photos",
            "Send this Relic’s artwork to Printful to generate product photos?",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel,
        )
        if answer != QMessageBox.Yes:
            return
        from personal_intelligence.billing_client import BillingAPI

        detail, variant_id, exports = self.photo_inputs
        style_names = dict(self.photo_names)
        self.photos_button.setEnabled(False)
        self.notice.setText("Preparing your Printful product photos…")
        self.photo_deadline = time.monotonic() + 90

        def submit():
            body = printful_mockup_request(detail, variant_id, exports, style_names)
            return BillingAPI().request("POST", "/app/relicks/mockups", token, body)

        self.photo_worker.run("submit", submit)

    def poll_photos(self):
        from personal_intelligence.billing_client import BillingAPI

        if time.monotonic() >= self.photo_deadline:
            self.photos_button.setText("Check product photos")
            self.photos_button.setEnabled(True)
            self.notice.setText("Printful is still working on your photos.")
            return
        token, ticket = self.token_provider(), self.photo_ticket
        self.photo_worker.run("poll", lambda: BillingAPI().request(
            "POST", "/app/relicks/mockups/status", token, {"ticket": ticket}
        ))

    def photos_ready(self, operation, value):
        if operation == "submit":
            ticket = value.get("ticket")
            if not isinstance(ticket, str) or not re.fullmatch(r"[0-9a-f]{32}", ticket):
                self.photos_failed(operation, "Could not start Printful product photos.")
                return
            self.photo_ticket = ticket
        if value.get("status") == "pending" and self.photo_ticket:
            self.photo_timer.start()
            return
        self.photo_ticket = None
        self.photos_button.setText("Generate product photos")
        self.photos_button.setEnabled(True)
        rows = value.get("photos")
        if value.get("status") != "completed" or not isinstance(rows, list) or not self.set_photo_entries(rows):
            self.notice.setText("Printful did not return compatible photos for this design.")
            return
        self.notice.setText("Printful product photos are ready.")
        self.save_photo_cache(rows)

    def save_photo_cache(self, rows=None):
        target = self.photo_cache_path()
        if rows is not None:
            self.cached_photo_rows = rows
        if not target or not hasattr(self, "cached_photo_rows"):
            return
        pending = target.with_suffix(".tmp")
        try:
            pending.write_text(json.dumps(self.cached_photo_rows))
            pending.replace(target)
        except OSError:
            pass

    def photos_failed(self, _operation, message):
        self.photos_button.setText("Check product photos" if self.photo_ticket else "Generate product photos")
        self.photos_button.setEnabled(True)
        self.notice.setText(message)

    def delete(self):
        if not self.record or self.saving or not self.order_slider.isEnabled():
            return
        confirmed = QMessageBox.question(
            self, "Delete Relic", f'Are you sure you want to delete “{self.record["title"]}”?',
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel,
        )
        if confirmed != QMessageBox.Yes:
            return
        try:
            self.store.delete(self.record["id"])
        except (OSError, ValueError) as error:
            self.notice.setText(f"Could not delete the Relic: {error}")
            return
        self.deleted.emit(self.record)

    def order(self):
        if self.saving:
            return
        if self.record and self.title.text().strip() == self.saved_title:
            self.order_requested.emit(self.record)
        elif self.title.text().strip():
            self.order_pending = True
            self.save()
        else:
            self.notice.setText("Name your Relic before checkout.")
            self.title.setFocus()

    def save(self):
        title = self.title.text().strip()
        if not title:
            self.notice.setText("Name your Relic before saving.")
            return
        self.save_button.setEnabled(False)
        self.saving = True
        self.notice.setText("Saving…")
        design = self.design
        self.worker.run("save", lambda: self.store.save_exports(title, design["detail"],
            design["variant_id"], design["exports"], design.get("id"), design.get("atherium_asset")))

    def saved_record(self, kind, record):
        self.saving = False
        self.saved_title = record["title"]
        self.record = record
        self.delete_button.show()
        self.save_photo_cache()
        self.design["id"] = record["id"]
        self.save_button.setText("Saved")
        self.save_button.setEnabled(self.title.text().strip() != self.saved_title)
        self.notice.setText("Saved in Relicks → Your library and User Context → Relicks")
        self.saved.emit(record)
        if self.order_pending:
            self.order_pending = False
            self.order_requested.emit(record)

    def save_failed(self, kind, message):
        self.order_pending = False
        self.saving = False
        self.save_button.setEnabled(True)
        self.notice.setText("Could not save: " + message)


class SavedVaels(QWidget):
    edit_requested = Signal(object)
    preview_requested = Signal(object)
    library_changed = Signal()

    def __init__(self, store, parent=None, *, preview_first=False):
        super().__init__(parent)
        self.store = store
        self.query = ""
        self.preview_first = preview_first
        self.selected_id = None
        self.visible_records = []
        self.preview_pending = False
        self.preview_checked = set()
        self.worker = Worker(self)
        self.worker.completed.connect(self.previews_ready)
        self.worker.failed.connect(self.preview_failed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.grid = ProductGrid()
        self.grid.chosen.connect(self.choose_relic)
        layout.addWidget(self.grid, 1)
        self.empty = QLabel("Your saved Relics appear here", objectName="muted")
        self.empty.setAlignment(Qt.AlignCenter)
        empty = QVBoxLayout()
        empty.addWidget(self.empty)
        self.empty_panel = QWidget()
        self.empty_panel.setLayout(empty)
        layout.addWidget(self.empty_panel, 1)
        self.refresh()

    def choose_relic(self, product):
        record = product["record"]
        if not self.preview_first or self.selected_id == record["id"]:
            self.edit_requested.emit(record)
        else:
            self.set_selected(record["id"])
            self.preview_requested.emit(record)

    def set_selected(self, identifier):
        self.selected_id = identifier
        for card in self.grid.cards:
            selected = card.product["record"]["id"] == identifier
            if card.property("librarySelected") != selected:
                card.setProperty("librarySelected", selected)
                card.style().unpolish(card)
                card.style().polish(card)
                card.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.preview_checked.clear()
        self.refresh()

    def previews_ready(self, _name, results):
        self.preview_pending = False
        self.store.preview_cache.update(results)
        if self.isVisible():
            self.refresh()

    def preview_failed(self, _name, _message):
        self.preview_pending = False

    def refresh(self):
        rows = self.store.records()
        products, missing = [], []
        for record in rows:
            if self.query not in record["title"].casefold():
                continue
            pid = str(record.get("product", {}).get("product", {}).get("id", ""))
            preview = record.get("atherium_preview")
            try:
                image = (Path(record["folder"]) / preview).read_bytes() if preview else b""
            except OSError:
                image = b""
            if not image and pid in self.store.preview_cache:
                image, asset = self.store.preview_cache[pid]
                record = {**record, "atherium_asset": asset}
            if not image and pid and pid not in self.preview_checked:
                missing.append(record)
            products.append({"image": image, "detail": {"product": {"name": record["title"]}}, "record": record})
        bar = self.grid.verticalScrollBar()
        previous = bar.value()
        self.grid.populate(products)
        bar.setValue(previous)
        self.visible_records = [product["record"] for product in products]
        self.set_selected(self.selected_id)
        self.grid.setVisible(bool(products))
        self.empty_panel.setVisible(not products)
        self.empty.setText("No matching Relics" if self.query else "Your saved Relics appear here")
        self.library_changed.emit()
        if missing and self.isVisible() and not self.preview_pending:
            self.preview_pending = True
            self.preview_checked.update(str(record["product"]["product"]["id"]) for record in missing)
            self.worker.run("previews", lambda: self.store.load_previews(missing))

    def filter_library(self, query):
        query = query.strip().casefold()
        if self.query != query:
            self.query = query
            self.refresh()


"""CropSlot — one crop station: a CropCanvas plus load / rotate / reset controls,
zoom and angle sliders, and a live effective-DPI readout. Used by both the 4R
sheet tool and the collage tool (the only difference is the crop's output size)."""
from __future__ import annotations

import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

import instax_config as cfg
import ui_common
from crop_canvas import IMG_EXTS, CropCanvas, start_swap_drag
from ui_common import STYLE_MINI

_STYLE_MINI = (STYLE_MINI.replace("padding: 5px 10px", "padding: 5px 7px")
               + "QPushButton:disabled { color: #C9C1B6; background-color: #F1EDE6; }")
_STYLE_ICON = _STYLE_MINI.replace("padding: 5px 7px", "padding: 5px 0px")


def choose_images(parent, multi: bool = True) -> list[str]:
    """File dialog for one or several photos; remembers the last folder."""
    start = CropSlot._last_dir or os.path.expanduser("~")
    # Both cases listed: the native dialog matches globs case-sensitively, so
    # plain "*.jpg" would hide ".JPG" photos and make the folder look empty.
    patterns = " ".join(f"*.{e} *.{e.upper()}" for e in IMG_EXTS)
    filt = f"Images ({patterns});;All files (*)"
    if multi:
        paths, _ = QFileDialog.getOpenFileNames(parent, "Choose photos", start, filt)
    else:
        path, _ = QFileDialog.getOpenFileName(parent, "Choose a photo", start, filt)
        paths = [path] if path else []
    if paths:
        CropSlot._last_dir = os.path.dirname(paths[0])
    return paths


def fill_slots(slots: list, paths: list[str], start=None) -> tuple[int, int, int]:
    """Load `paths` into slots: the first into `start` (if given, replacing its
    photo), the rest into the empty slots after it, then any earlier empty ones.
    Returns (loaded, skipped_for_lack_of_room, unreadable)."""
    queue = list(paths)
    targets = []
    if start is not None and queue:
        targets.append(start)
    i0 = slots.index(start) + 1 if start is not None else 0
    order = slots[i0:] + slots[:i0]
    targets += [s for s in order if not s.is_ready() and s is not start]
    loaded = failed = 0
    for slot in targets:
        while queue:
            path = queue.pop(0)
            if slot.load_path(path, notify=False):
                loaded += 1
                break
            failed += 1
        if not queue:
            break
    for s in slots:
        s._on_change()
        break
    return loaded, len(queue), failed


class CropSlot(QWidget):
    """Image + load/rotate/reset + zoom/angle sliders + DPI hint."""

    _last_dir = ""   # remembered across every slot, both tools

    # Extensions we can decode; both cases are listed because the native (OS)
    # file dialog matches glob patterns case-sensitively, so plain "*.jpg" would
    # hide ".JPG" photos and make the folder look empty.
    _IMG_EXTS = ("jpg", "jpeg", "jpe", "jfif", "png", "tif", "tiff", "bmp", "webp")

    def __init__(self, index: int, on_change, out_w: int = cfg.INSTAX_W,
                 out_h: int = cfg.INSTAX_H, phys_w_mm: float = cfg.INSTAX_W_MM,
                 label: str | None = None, parent=None):
        super().__init__(parent)
        self._on_change = on_change
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        self.canvas = CropCanvas(out_w, out_h, phys_w_mm)
        self.canvas.changed.connect(self._sync_from_canvas)
        layout.addWidget(self.canvas, stretch=1)

        # Load / rotate / reset / swap / remove row
        row = QHBoxLayout()
        row.setSpacing(3)
        self._label = label or f"Load #{index + 1}"
        self._load_btn = QPushButton(self._label)
        self._load_btn.setStyleSheet(_STYLE_MINI)
        self._load_btn.setToolTip("Choose a photo for this slot (or drop one on it)")
        self._load_btn.clicked.connect(self._on_load)
        rot_l = QPushButton("⟲")
        rot_l.setStyleSheet(_STYLE_ICON)
        rot_l.setFixedWidth(26)
        rot_l.setToolTip("Rotate 90° left")
        rot_l.clicked.connect(lambda: self._rotate(-90))
        rot_r = QPushButton("⟳")
        rot_r.setStyleSheet(_STYLE_ICON)
        rot_r.setFixedWidth(26)
        rot_r.setToolTip("Rotate 90° right")
        rot_r.clicked.connect(lambda: self._rotate(90))
        reset = QPushButton("Reset")
        reset.setStyleSheet(_STYLE_MINI)
        reset.setToolTip("Reset the framing (zoom, angle, position)")
        reset.clicked.connect(self._reset)
        self._swap_btn = QPushButton("⇄")
        self._swap_btn.setStyleSheet(_STYLE_ICON)
        self._swap_btn.setFixedWidth(26)
        self._swap_btn.setToolTip("Drag onto another slot to swap the two photos")
        self._swap_btn.setCursor(Qt.CursorShape.OpenHandCursor)
        self._swap_btn.pressed.connect(lambda: start_swap_drag(self.canvas, self._swap_btn))
        self._remove_btn = QPushButton("✕")
        self._remove_btn.setStyleSheet(_STYLE_ICON)
        self._remove_btn.setFixedWidth(26)
        self._remove_btn.setToolTip("Remove this photo")
        self._remove_btn.clicked.connect(self.clear)
        self._needs_photo = (rot_l, rot_r, reset, self._swap_btn, self._remove_btn)
        for w in (self._load_btn, rot_l, rot_r, reset, self._swap_btn, self._remove_btn):
            row.addWidget(w)
        layout.addLayout(row)

        # Click an empty frame to load; drop photos from the file manager on it.
        # A page can set `on_files` to spread a multi-photo drop over its slots.
        self.on_files = None
        self.canvas.load_requested.connect(self._on_load)
        self.canvas.files_dropped.connect(self._on_files_dropped)

        # Zoom slider
        zrow = QHBoxLayout()
        zrow.addWidget(self._tag("Zoom"))
        self._zoom = QSlider(Qt.Orientation.Horizontal)
        self._zoom.setRange(100, 800)   # 1.00× … 8.00×
        self._zoom.setValue(100)
        self._zoom.valueChanged.connect(self._on_zoom_slider)
        zrow.addWidget(self._zoom)
        layout.addLayout(zrow)

        # Angle slider
        arow = QHBoxLayout()
        arow.addWidget(self._tag("Angle"))
        self._angle = QSlider(Qt.Orientation.Horizontal)
        self._angle.setRange(-180, 180)
        self._angle.setValue(0)
        self._angle.valueChanged.connect(self._on_angle_slider)
        arow.addWidget(self._angle)
        layout.addLayout(arow)

        self._dpi_lbl = QLabel("")
        self._dpi_lbl.setStyleSheet(f"color: {ui_common.MUTED}; font-size: 11px;")
        self._dpi_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._dpi_lbl)

        for b in self._needs_photo:          # nothing to rotate/remove until loaded
            b.setEnabled(False)

    @staticmethod
    def _tag(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(f"color: {ui_common.MUTED}; font-size: 11px;")
        lbl.setFixedWidth(40)
        return lbl

    # -- actions --
    def _on_load(self) -> None:
        paths = choose_images(self, multi=self.on_files is not None)
        if not paths:
            return
        if len(paths) > 1 and self.on_files is not None:
            self.on_files(paths, self)
        else:
            self.load_path(paths[0])

    def _on_files_dropped(self, paths: list) -> None:
        if self.on_files is not None:
            self.on_files(paths, self)
        else:
            self.load_path(paths[0])

    def load_path(self, path: str, notify: bool = True) -> bool:
        """Load a photo into this slot. False (with a warning when `notify`)
        if it can't be read."""
        if not self.canvas.set_image(path):
            if notify:
                QMessageBox.warning(self, "Load failed",
                                    f"Could not read {os.path.basename(path)}.")
            return False
        self._sync_from_canvas()
        self._on_change()
        return True

    def _rotate(self, delta: int) -> None:
        self.canvas.rotate_by(delta)

    def _reset(self) -> None:
        if self.canvas.is_ready():
            self.canvas.reset_view()

    def _on_zoom_slider(self, value: int) -> None:
        self.canvas.set_zoom(value / 100.0)

    def _on_angle_slider(self, value: int) -> None:
        self.canvas.set_angle(float(value))

    def _sync_from_canvas(self) -> None:
        """Reflect wheel/drag changes back into the sliders and DPI hint."""
        ready = self.canvas.is_ready()
        self._load_btn.setText("Replace" if ready else self._label)
        for b in self._needs_photo:
            b.setEnabled(ready)
        if not ready:
            self._dpi_lbl.setText("")
        for slider, val in ((self._zoom, round(self.canvas.zoom * 100)),
                            (self._angle, round(self.canvas.angle))):
            slider.blockSignals(True)
            slider.setValue(int(val))
            slider.blockSignals(False)
        if self.canvas.is_ready():
            dpi = self.canvas.source_dpi()
            warn = "  ⚠ low-res" if dpi < 180 else ""
            self._dpi_lbl.setText(f"≈ {dpi:.0f} DPI{warn}")
            self._dpi_lbl.setStyleSheet(
                f"color: {ui_common.WARN}; font-size: 11px; font-weight: 600;" if dpi < 180
                else f"color: {ui_common.MUTED}; font-size: 11px;"
            )
        self._on_change()

    def set_output_size(self, out_w: int, out_h: int, phys_w_mm: float) -> None:
        self.canvas.set_output_size(out_w, out_h, phys_w_mm)

    def set_card(self, fmt) -> None:
        """Show the white instax card (InstaxFormat) around the crop, or None."""
        self.canvas.set_card(fmt)

    def clear(self) -> None:
        """Unload this slot's photo and reset its controls."""
        self.canvas.clear()   # emits changed → sliders/buttons reset via _sync_from_canvas

    def is_ready(self) -> bool:
        return self.canvas.is_ready()

    def get_output(self, scale: int = 1):
        return self.canvas.get_output(scale)


class PhotoDropMixin:
    """Shared 'load many photos fast' behaviour for a page of CropSlots.

    The page provides `_all_slots()` and calls `_init_photo_drop()`; it then
    gets an "Add photos…" button (`self._add_btn`), drop-anywhere support, and
    a short confirmation message. Mix in BEFORE QWidget so the drag handlers win.
    """

    def _init_photo_drop(self) -> QPushButton:
        self.setAcceptDrops(True)
        self._add_btn = QPushButton("＋  Add photos…")
        self._add_btn.setStyleSheet(ui_common.STYLE_BTN)
        self._add_btn.setToolTip("Pick several photos at once — they fill the empty "
                                 "slots in order. You can also drop photos anywhere here.")
        self._add_btn.clicked.connect(self._on_add_photos)
        from PyQt6.QtWidgets import QLabel as _L
        self._flash_lbl = _L(self)
        self._flash_lbl.setStyleSheet(
            f"QLabel {{ background-color: {ui_common.INK}; color: #ffffff; border-radius: 9px;"
            " padding: 8px 16px; font-size: 12px; font-weight: 600; }")
        self._flash_lbl.hide()
        from PyQt6.QtCore import QTimer
        self._flash_timer = QTimer(self, singleShot=True)
        self._flash_timer.timeout.connect(self._flash_lbl.hide)
        return self._add_btn

    def _wire_slot(self, slot: "CropSlot") -> "CropSlot":
        slot.on_files = self._add_files
        return slot

    def _on_add_photos(self) -> None:
        paths = choose_images(self, multi=True)
        if paths:
            self._add_files(paths)

    def _add_files(self, paths: list, start=None) -> None:
        slots = self._all_slots()
        loaded, skipped, failed = fill_slots(slots, paths, start)
        parts = []
        if loaded:
            parts.append(f"Added {loaded} photo{'s' if loaded != 1 else ''}")
        if skipped:
            parts.append(f"{skipped} didn't fit — every slot is full")
        if failed:
            parts.append(f"{failed} couldn't be read")
        self._flash("  ·  ".join(parts) or "No photos added")

    def _flash(self, text: str, msecs: int = 3200) -> None:
        lbl = self._flash_lbl
        lbl.setText(text)
        lbl.adjustSize()
        lbl.move((self.width() - lbl.width()) // 2, self.height() - lbl.height() - 64)
        lbl.show()
        lbl.raise_()
        self._flash_timer.start(msecs)

    # drop photos anywhere on the page (not on a slot) → fill the empty slots
    def dragEnterEvent(self, event) -> None:
        from crop_canvas import image_paths_from_mime
        if image_paths_from_mime(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        from crop_canvas import image_paths_from_mime
        paths = image_paths_from_mime(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self._add_files(paths)

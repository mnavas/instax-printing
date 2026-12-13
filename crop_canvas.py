"""Interactive crop widget: the whole source is shown with a frame the user can
drag, zoom (mouse wheel) and rotate. The frame is always kept inside the image so
the crop can never contain blank edges.

The output rectangle is parameterised (``out_w`` × ``out_h``), so the same widget
drives both the instax-mini sheet crop and arbitrary-aspect collage cells."""
from __future__ import annotations

import cv2
import numpy as np
import os

from PyQt6.QtCore import QMimeData, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import QWidget

import imaging
import instax_config as cfg

_DEF_OUT_W, _DEF_OUT_H = cfg.INSTAX_W, cfg.INSTAX_H
_MAX_ZOOM = 8.0   # frame may shrink to 1/8 of the "fills the image" size

# Photo formats we can decode (matched case-insensitively for drops)
IMG_EXTS = ("jpg", "jpeg", "jpe", "jfif", "png", "tif", "tiff", "bmp", "webp")
SLOT_MIME = "application/x-instax-slot"   # internal drag: swap two slots' photos
_drag_source: "CropCanvas | None" = None    # canvas a ⇄ drag started from


def image_paths_from_mime(mime: QMimeData) -> list[str]:
    """Local image files in a drop (file-manager drag), in the dropped order."""
    out = []
    for url in mime.urls() if mime.hasUrls() else []:
        path = url.toLocalFile()
        if path and os.path.isfile(path) and path.rsplit(".", 1)[-1].lower() in IMG_EXTS:
            out.append(path)
    return out


def start_swap_drag(source: "CropCanvas", grip) -> None:
    """Begin dragging `source`'s photo (from its ⇄ grip) onto another slot."""
    global _drag_source
    from PyQt6.QtGui import QDrag
    if not source.is_ready():
        return
    _drag_source = source
    drag = QDrag(grip)
    mime = QMimeData()
    mime.setData(SLOT_MIME, b"1")
    drag.setMimeData(mime)
    if source._pix is not None:
        drag.setPixmap(source._pix.scaled(96, 96, Qt.AspectRatioMode.KeepAspectRatio,
                                          Qt.TransformationMode.SmoothTransformation))
    drag.exec(Qt.DropAction.MoveAction)
    _drag_source = None


class CropCanvas(QWidget):
    changed = pyqtSignal()
    load_requested = pyqtSignal()          # click on an empty slot
    files_dropped = pyqtSignal(list)       # image paths dropped from the file manager

    def __init__(self, out_w: int = _DEF_OUT_W, out_h: int = _DEF_OUT_H,
                 phys_w_mm: float = cfg.INSTAX_W_MM, parent=None):
        super().__init__(parent)
        self.setMinimumSize(150, 150)
        self.setMouseTracking(True)
        self.setStyleSheet("background-color: #201F23;")
        self.setCursor(Qt.CursorShape.PointingHandCursor)   # empty: click to load

        self._out_w = out_w
        self._out_h = out_h
        self._phys_w_mm = phys_w_mm   # physical width of the output, for the DPI hint

        self._img: np.ndarray | None = None
        self._pix: QPixmap | None = None
        self._w = self._h = 0

        self.angle = 0.0        # degrees
        self.zoom = 1.0         # ≥ 1; multiplies the minimum (fills-image) scale
        self.cx = self.cy = 0.0  # frame centre in source pixels

        self._view_scale = 1.0
        self._view_off = QPointF(0, 0)
        self._drag_last: QPointF | None = None
        self._drop_hover = False
        self.path: str | None = None
        self._card = None   # InstaxFormat when the crop is printed on a white instax card
        self.setAcceptDrops(True)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def is_ready(self) -> bool:
        return self._img is not None

    def set_output_size(self, out_w: int, out_h: int, phys_w_mm: float | None = None) -> None:
        """Change the crop's aspect ratio / target size (e.g. for a new collage
        layout). Keeps the loaded image but re-clamps the frame to stay valid."""
        self._out_w = out_w
        self._out_h = out_h
        if phys_w_mm is not None:
            self._phys_w_mm = phys_w_mm
        if self._img is not None:
            self._apply()
        else:
            self.update()   # refresh the empty target frame's aspect ratio

    def set_card(self, fmt) -> None:
        """Show the white instax card around the crop (thin top, thick bottom),
        as it will print. `fmt` is an InstaxFormat, or None for a borderless crop."""
        self._card = fmt
        self.update()

    def _card_borders(self) -> tuple[float, float, float] | None:
        """(side, top, bottom) border as fractions of the image width/height."""
        f = self._card
        if f is None:
            return None
        side = (f.card_w_mm - f.img_w_mm) / 2.0 / f.img_w_mm
        top = f.top_border_mm / f.img_h_mm
        bottom = (f.card_h_mm - f.img_h_mm - f.top_border_mm) / f.img_h_mm
        return side, top, bottom

    def set_image(self, path) -> bool:
        img = imaging.imread(path)
        if img is None:
            return False
        self._img = img
        self._h, self._w = img.shape[:2]
        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        qimg = QImage(rgb.data, self._w, self._h, 3 * self._w, QImage.Format.Format_RGB888)
        self._pix = QPixmap.fromImage(qimg.copy())
        self.path = str(path)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.reset_view()
        return True

    _STATE = ("_img", "_pix", "_w", "_h", "angle", "zoom", "cx", "cy", "path")

    def swap_with(self, other: "CropCanvas") -> None:
        """Exchange photos (and their framing) with another slot. Each frame is
        re-fitted to its new slot's shape, so different-shaped cells are fine."""
        if other is self:
            return
        mine = [getattr(self, k) for k in self._STATE]
        theirs = [getattr(other, k) for k in self._STATE]
        for canvas, values in ((self, theirs), (other, mine)):
            for k, v in zip(self._STATE, values):
                setattr(canvas, k, v)
            if canvas._img is None:
                canvas.clear()
            else:
                canvas.setCursor(Qt.CursorShape.OpenHandCursor)
                canvas._apply()

    def reset_view(self) -> None:
        self.angle = 0.0
        self.zoom = 1.0
        self.cx, self.cy = self._w / 2, self._h / 2
        self._apply()

    def clear(self) -> None:
        """Unload the image and return to the empty 'Click Load' state."""
        self._img = None
        self._pix = None
        self._w = self._h = 0
        self.angle = 0.0
        self.zoom = 1.0
        self.cx = self.cy = 0.0
        self._drag_last = None
        self.path = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update()
        self.changed.emit()

    def rotate_by(self, delta_deg: float) -> None:
        self.set_angle(self.angle + delta_deg)

    def set_angle(self, angle_deg: float) -> None:
        self.angle = ((angle_deg + 180) % 360) - 180   # wrap to (-180, 180]
        self._apply()

    def set_zoom(self, zoom: float) -> None:
        self.zoom = max(1.0, min(_MAX_ZOOM, zoom))
        self._apply()

    def scale(self) -> float:
        s_min = imaging.min_scale(self.angle, self._out_w, self._out_h, self._w, self._h)
        return s_min * self.zoom

    def get_output(self, scale: int = 1) -> np.ndarray | None:
        """The framed crop as a BGR image. `scale` renders the same crop at
        `scale`× resolution (sampled from the source, for higher-DPI output)."""
        if self._img is None:
            return None
        return imaging.render_crop(
            self._img, self.angle, self.scale() * scale, self.cx, self.cy,
            round(self._out_w * scale), round(self._out_h * scale)
        )

    def source_dpi(self) -> float:
        """Effective print resolution of the current crop, in DPI. Below ~180
        the print will look soft."""
        if self._img is None:
            return 0.0
        # Output width self._out_w spans self._phys_w_mm; source contributes
        # self._out_w / scale px across that width.
        src_px = self._out_w / self.scale()
        inches = self._phys_w_mm / 25.4
        return src_px / inches

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _apply(self) -> None:
        if self._img is None:
            return
        self.cx, self.cy = imaging.clamp_center(
            self.cx, self.cy, self.angle, self.scale(),
            self._out_w, self._out_h, self._w, self._h
        )
        self.update()
        self.changed.emit()

    def _empty_frame_rect(self) -> QRectF:
        """Rectangle with the crop's aspect ratio for the empty state. With a
        card, the whole card is fitted and centred and the photo area sits at its
        real place on it (higher up: thin top border, thick bottom border)."""
        margin = 14.0
        avail_w = max(1.0, self.width() - 2 * margin)
        avail_h = max(1.0, self.height() - 2 * margin)
        b = self._card_borders()
        sx, st, sb = b if b else (0.0, 0.0, 0.0)
        # Size of the whole thing (card, or just the photo) relative to the photo.
        kw, kh = 1 + 2 * sx, 1 + st + sb
        ar = (self._out_w * kw) / (self._out_h * kh)
        fw = avail_w
        fh = fw / ar
        if fh > avail_h:
            fh = avail_h
            fw = fh * ar
        x0, y0 = (self.width() - fw) / 2, (self.height() - fh) / 2
        pw, ph = fw / kw, fh / kh
        return QRectF(x0 + sx * pw, y0 + st * ph, pw, ph)

    def _card_polygon(self, poly: QPolygonF) -> QPolygonF | None:
        """The white card around a (possibly rotated) photo quad TL, TR, BR, BL."""
        b = self._card_borders()
        if b is None:
            return None
        sx, st, sb = b
        p0, p1, p3 = poly[0], poly[1], poly[3]
        u = p1 - p0          # along the photo's width
        v = p3 - p0          # along the photo's height
        return QPolygonF([
            p0 - u * sx - v * st,
            p1 + u * sx - v * st,
            poly[2] + u * sx + v * sb,
            p3 - u * sx + v * sb,
        ])

    def _compute_view(self) -> None:
        if self._img is None:
            return
        vw, vh = self.width(), self.height()
        # With a card, leave room around the photo for its white border, sized
        # from the largest possible crop so the view doesn't jump while framing.
        px = py = 0.0
        b = self._card_borders()
        if b is not None:
            s0 = imaging.min_scale(0.0, self._out_w, self._out_h, self._w, self._h)
            px = b[0] * self._out_w / s0
            py = max(b[1], b[2]) * self._out_h / s0
        tw, th = self._w + 2 * px, self._h + 2 * py
        self._view_scale = min(vw / tw, vh / th)
        dw, dh = self._w * self._view_scale, self._h * self._view_scale
        self._view_off = QPointF((vw - dw) / 2, (vh - dh) / 2)

    def _src_to_view(self, p) -> QPointF:
        return QPointF(p[0] * self._view_scale + self._view_off.x(),
                       p[1] * self._view_scale + self._view_off.y())

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#201F23"))
        if self._img is None or self._pix is None:
            # Draw the instax target frame (correct aspect/orientation) so the
            # empty slot reads as portrait/landscape before any photo is loaded.
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = self._empty_frame_rect()
            card = self._card_polygon(QPolygonF([rect.topLeft(), rect.topRight(),
                                                 rect.bottomRight(), rect.bottomLeft()]))
            if card is not None:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#F4F1EC"))
                painter.drawPolygon(card)
                painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.fillRect(rect, QColor("#27262C"))
            pen = QPen(QColor("#EC4C84"), 2)
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawRect(rect)
            painter.setPen(QColor("#A59C92"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter,
                             "Click to choose a photo\nor drop photos here")
            if self._drop_hover:
                painter.fillRect(rect, QColor(236, 76, 132, 70))
            return

        self._compute_view()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Source image, fit to widget
        dw = self._w * self._view_scale
        dh = self._h * self._view_scale
        painter.drawPixmap(
            int(self._view_off.x()), int(self._view_off.y()),
            int(round(dw)), int(round(dh)), self._pix
        )

        # Crop frame as a polygon in view space
        quad = imaging.crop_quad_src(self.angle, self.scale(), self.cx, self.cy,
                                     self._out_w, self._out_h)
        poly = QPolygonF([self._src_to_view(p) for p in quad])

        # Dim everything outside the frame
        outside = QPainterPath()
        outside.addRect(0.0, 0.0, float(self.width()), float(self.height()))
        inside = QPainterPath()
        inside.addPolygon(poly)
        inside.closeSubpath()
        card = self._card_polygon(poly)
        if card is None:
            painter.fillPath(outside.subtracted(inside), QColor(0, 0, 0, 130))
        else:
            # Dim outside the card, and paint the card's white border so the
            # photo shows where it really sits on the print (higher up).
            card_path = QPainterPath()
            card_path.addPolygon(card)
            card_path.closeSubpath()
            painter.fillPath(outside.subtracted(card_path), QColor(0, 0, 0, 130))
            painter.fillPath(card_path.subtracted(inside), QColor(244, 241, 236, 225))

        # Frame outline + rule-of-thirds guides
        painter.setPen(QPen(QColor("#EC4C84"), 2))
        painter.drawPolygon(poly)
        painter.setPen(QPen(QColor(255, 255, 255, 90), 1))
        for i in (1, 2):
            f = i / 3.0
            top = poly[0] + (poly[1] - poly[0]) * f
            bot = poly[3] + (poly[2] - poly[3]) * f
            painter.drawLine(top, bot)
            left = poly[0] + (poly[3] - poly[0]) * f
            right = poly[1] + (poly[2] - poly[1]) * f
            painter.drawLine(left, right)

        if self._drop_hover:                 # a photo is being dragged over this slot
            painter.fillRect(self.rect(), QColor(236, 76, 132, 60))
            painter.setPen(QPen(QColor("#EC4C84"), 3))
            painter.drawRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5))

    def wheelEvent(self, event) -> None:
        if self._img is None:
            return
        step = 1.0015 ** event.angleDelta().y()   # smooth zoom
        self.set_zoom(self.zoom * step)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._img is None:
            self.load_requested.emit()      # empty frame: click to choose a photo
            return
        self._drag_last = event.position()
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    # -- drag & drop: photos from the file manager, or ⇄ from another slot --
    def dragEnterEvent(self, event) -> None:
        mime = event.mimeData()
        if (mime.hasFormat(SLOT_MIME) and _drag_source is not None and _drag_source is not self) \
                or image_paths_from_mime(mime):
            event.acceptProposedAction()
            self._drop_hover = True
            self.update()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._drop_hover = False
        self.update()

    def dropEvent(self, event) -> None:
        self._drop_hover = False
        mime = event.mimeData()
        if mime.hasFormat(SLOT_MIME) and _drag_source is not None:
            self.swap_with(_drag_source)
            event.acceptProposedAction()
        else:
            paths = image_paths_from_mime(mime)
            if paths:
                event.acceptProposedAction()
                self.files_dropped.emit(paths)
        self.update()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_last is None or self._img is None:
            return
        pos = event.position()
        dx = (pos.x() - self._drag_last.x()) / self._view_scale
        dy = (pos.y() - self._drag_last.y()) / self._view_scale
        self._drag_last = pos
        # Dragging moves the frame in the drag direction.
        self.cx += dx
        self.cy += dy
        self._apply()

    def mouseReleaseEvent(self, event) -> None:
        self._drag_last = None
        if self._img is not None:
            self.setCursor(Qt.CursorShape.OpenHandCursor)

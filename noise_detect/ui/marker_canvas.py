from __future__ import annotations

import math

import cv2
import numpy as np

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView

from noise_detect.defects.document import HEIGHT, WIDTH, line_pixels
from noise_detect.defects.marking import MarkerProject


class MarkerCanvas(QGraphicsView):
    """Image-space scene; display transforms never enter the mark document."""
    changed = Signal()
    hovered = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setBackgroundBrush(QColor('#202020'))
        self.setMouseTracking(True)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        self.project: MarkerProject | None = None
        self.mark_type = 1
        self.mode = 'point'
        self.brush_radius = 3
        self._brush_pixels: set[tuple[int, int]] = set()
        self.marks_visible = True
        self._hover: tuple[int, int] | None = None
        self._stroke: list[tuple[int, int]] = []
        self._pan: QPoint | None = None

    def set_project(self, project: MarkerProject) -> None:
        self.project = project
        self._stroke.clear()
        self._brush_pixels.clear()
        self._hover = None
        self.scene().clear()
        image = QImage(project.frame.data, WIDTH, HEIGHT, WIDTH * 3, QImage.Format.Format_RGB888)
        self.scene().addPixmap(QPixmap.fromImage(image.copy()))
        self.setSceneRect(QRectF(0, 0, WIDTH, HEIGHT))
        self.fit_image()

    def fit_image(self) -> None:
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def actual_size(self) -> None:
        self.resetTransform()

    def pixel_at(self, position: QPoint) -> tuple[int, int] | None:
        point = self.mapToScene(position)
        if self.project is None or not (0 <= point.x() < WIDTH and 0 <= point.y() < HEIGHT):
            return None
        return math.floor(point.x()), math.floor(point.y())

    def refresh_marks(self) -> None:
        self.viewport().update()
        self.changed.emit()

    def _extend_stroke(self, point: tuple[int, int]) -> None:
        points = line_pixels(self._stroke[-1], point)[1:] if self._stroke else [point]
        self._stroke.extend(points)
        if self.mode == 'brush':
            radius = self.brush_radius
            for cx, cy in points:
                for y in range(max(0, cy - radius), min(HEIGHT, cy + radius + 1)):
                    span = math.isqrt(radius * radius - (y - cy) ** 2)
                    self._brush_pixels.update((x, y) for x in range(max(0, cx - span), min(WIDTH, cx + span + 1)))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton or self.mode == 'pan':
            self._pan = event.position().toPoint()
            event.accept()
            return
        point = self.pixel_at(event.position().toPoint())
        if point is None or self.project is None or event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        if self.mode == 'delete' or event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.project.document.delete(point)
            self.refresh_marks()
        elif self.mode in ('line', 'brush'):
            self._stroke.clear()
            self._brush_pixels.clear()
            self._extend_stroke(point)
            self.viewport().update()
        else:
            self.project.document.mark([point], self.mark_type)
            self.refresh_marks()
        event.accept()

    def mouseMoveEvent(self, event):
        position = event.position().toPoint()
        if self._pan is not None:
            delta = position - self._pan
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            self._pan = position
            return
        point = self.pixel_at(position)
        self._hover = point
        if point is not None and self.project is not None:
            x, y = point
            value = self.project.frame[y, x].tolist()
            self.hovered.emit(f'x={x}  y={y}  RGB={value}')
            if self._stroke:
                self._extend_stroke(point)
        else:
            self.hovered.emit('图像范围外')
        self.viewport().update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pan is not None:
            self._pan = None
        if event.button() == Qt.MouseButton.LeftButton and self._stroke and self.project is not None:
            point = self.pixel_at(event.position().toPoint())
            if point is not None:
                self._extend_stroke(point)
            self.project.document.mark(self._brush_pixels if self.mode == 'brush' else self._stroke, self.mark_type)
            self._stroke.clear()
            self._brush_pixels.clear()
            self.refresh_marks()
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        scale = self.transform().m11()
        factor = 1.25 if event.angleDelta().y() > 0 else 0.8
        if 0.05 <= scale * factor <= 64:
            self.scale(factor, factor)
        event.accept()

    def drawForeground(self, painter: QPainter, rect: QRectF):
        if self.project is None:
            return
        painter.save()
        painter.setClipRect(QRectF(0, 0, WIDTH, HEIGHT))
        scale = self.transform().m11()
        visible = rect.intersected(QRectF(0, 0, WIDTH, HEIGHT))
        if scale >= 8:
            pen = QPen(QColor(140, 140, 140, 100))
            pen.setCosmetic(True)
            painter.setPen(pen)
            for x in range(max(0, int(visible.left())), min(WIDTH, math.ceil(visible.right())) + 1):
                painter.drawLine(QPointF(x, visible.top()), QPointF(x, visible.bottom()))
            for y in range(max(0, int(visible.top())), min(HEIGHT, math.ceil(visible.bottom())) + 1):
                painter.drawLine(QPointF(visible.left(), y), QPointF(visible.right(), y))
        if self.marks_visible:
            marks = self.project.document.marks
            marks.update(dict.fromkeys(self._brush_pixels if self.mode == 'brush' else self._stroke, self.mark_type))
            for (x, y), kind in marks.items():
                if not visible.contains(QPointF(x + 0.5, y + 0.5)):
                    continue
                pen = QPen(QColor('red' if kind else 'cyan'))
                pen.setCosmetic(True)
                painter.setPen(pen)
                if scale >= 4:
                    painter.drawRect(QRectF(x, y, 1, 1))
                else:
                    radius = 3 / max(scale, 0.05)
                    painter.drawLine(QPointF(x + 0.5 - radius, y + 0.5), QPointF(x + 0.5 + radius, y + 0.5))
                    painter.drawLine(QPointF(x + 0.5, y + 0.5 - radius), QPointF(x + 0.5, y + 0.5 + radius))
        if self._hover is not None and self.mode == 'brush':
            x, y = self._hover
            pen = QPen(QColor('yellow'))
            pen.setCosmetic(True)
            painter.setPen(pen)
            radius = self.brush_radius + 0.5
            painter.drawEllipse(QPointF(x + 0.5, y + 0.5), radius, radius)
        if self._hover is not None and self.mode == 'delete':
            x, y = self._hover
            pen = QPen(QColor('yellow'), 2)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawRect(QRectF(x, y, 1, 1))
        painter.restore()


class ScanCanvas(MarkerCanvas):
    """Read-only review scene; no event can reach the editable mark document."""
    candidate_clicked = Signal(int)
    zoom_changed = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self._centers = np.empty((0, 2))
        self._press = QPoint()
        self._selected_item = None
        self._pixmap_item = None
        self._overlay_items: list = []
        self._original_rgb: np.ndarray | None = None
        self._corrected_rgb: np.ndarray | None = None
        self._result = None
        self._exact_points = False
        self._view_mode = 'overlay'
        self._fit_to_view = True
        self._checked_indices: set[int] | None = None
        self._has_highlight = False

    @staticmethod
    def _rgb_pixmap(rgb: np.ndarray) -> QPixmap:
        h, w = rgb.shape[:2]
        image = QImage(rgb.data, w, h, rgb.strides[0], QImage.Format.Format_RGB888)
        return QPixmap.fromImage(image.copy())

    @staticmethod
    def _add_contour_paths(mask: np.ndarray, path: QPainterPath) -> None:
        if not np.any(mask):
            return
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            points = contour[:, 0, :]
            path.moveTo(float(points[0, 0]) + .5, float(points[0, 1]) + .5)
            for px, py in points[1:]:
                path.lineTo(float(px) + .5, float(py) + .5)
            path.closeSubpath()

    def current_zoom(self) -> float:
        return float(self.transform().m11())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._fit_to_view and self._result is not None:
            self.fit_image()

    def fit_image(self) -> None:
        self._fit_to_view = True
        super().fit_image()
        self.zoom_changed.emit(self.current_zoom())

    def actual_size(self) -> None:
        self._fit_to_view = False
        super().actual_size()
        self.zoom_changed.emit(self.current_zoom())

    def zoom_by(self, factor: float) -> None:
        scale = self.current_zoom()
        if 0.05 <= scale * factor <= 64:
            self._fit_to_view = False
            self.scale(factor, factor)
            self.zoom_changed.emit(self.current_zoom())

    def wheelEvent(self, event):
        self.zoom_by(1.25 if event.angleDelta().y() > 0 else 0.8)
        event.accept()

    def clear_view(self) -> None:
        self._selected_item = None
        self._pixmap_item = None
        self._overlay_items.clear()
        self._original_rgb = None
        self._corrected_rgb = None
        self._result = None
        self._checked_indices = None
        self._has_highlight = False
        self._centers = np.empty((0, 2))
        self.scene().clear()
        self.zoom_changed.emit(self.current_zoom())

    def set_result(self, rgb, result, *, exact_points=False):
        scene = self.scene()
        self._selected_item = None
        self._overlay_items.clear()
        scene.clear()
        self._original_rgb = np.ascontiguousarray(rgb)
        self._corrected_rgb = None
        self._result = result
        self._exact_points = exact_points
        self._checked_indices = None
        self._has_highlight = False
        self._view_mode = 'overlay'

        h, w = self._original_rgb.shape[:2]
        self._pixmap_item = scene.addPixmap(self._rgb_pixmap(self._original_rgb))
        self.setSceneRect(0, 0, w, h)
        self._centers = np.array([(c.x + .5, c.y + .5) for c in result.candidates]).reshape(-1, 2)
        self._selected_item = scene.addEllipse(-7, -7, 14, 14, QPen(QColor('yellow'), 0))
        self._selected_item.setZValue(10)
        self._selected_item.hide()
        self._rebuild_overlays()
        self.fit_image()

    def _rebuild_overlays(self) -> None:
        scene = self.scene()
        for item in self._overlay_items:
            scene.removeItem(item)
        self._overlay_items.clear()
        if self._result is None or self._original_rgb is None:
            return

        h, w = self._original_rgb.shape[:2]
        result = self._result
        colors = {'bright': 'red', 'dark': 'cyan', 'soft': 'lime', 'review': 'orange'}
        checked_set = self._checked_indices
        unchecked_path = QPainterPath()
        checked_soft_rids: set[int] = set()
        unchecked_soft_rids: set[int] = set()

        for kind, color in colors.items():
            path = QPainterPath()
            for idx, c in enumerate(result.candidates):
                if c.kind != kind:
                    continue
                is_checked = checked_set is None or idx in checked_set
                target_path = path if is_checked else unchecked_path
                x, y = c.x + .5, c.y + .5
                target_path.moveTo(x - 5, y); target_path.lineTo(x + 5, y)
                target_path.moveTo(x, y - 5); target_path.lineTo(x, y + 5)
                if not self._exact_points and kind in ('bright', 'dark'):
                    # Firmware clips its centered 5×5 footprint at image boundaries.
                    target_path.addRect(QRectF(c.x - 2, c.y - 2, 5, 5).intersected(self.sceneRect()))
                if kind == 'soft':
                    rid = c.y * w + c.x
                    (checked_soft_rids if is_checked else unchecked_soft_rids).add(rid)
            if kind == 'soft' and result.asset is not None and len(result.asset.x):
                region_ids = getattr(result.asset, 'region', None)
                if region_ids is None or checked_set is None:
                    mask = np.zeros((h, w), np.uint8)
                    mask[result.asset.y, result.asset.x] = 255
                    self._add_contour_paths(mask, path)
                else:
                    if checked_soft_rids:
                        sel = np.isin(region_ids, list(checked_soft_rids))
                        if np.any(sel):
                            mask = np.zeros((h, w), np.uint8)
                            mask[result.asset.y[sel], result.asset.x[sel]] = 255
                            self._add_contour_paths(mask, path)
                    if unchecked_soft_rids:
                        sel = np.isin(region_ids, list(unchecked_soft_rids))
                        if np.any(sel):
                            mask = np.zeros((h, w), np.uint8)
                            mask[result.asset.y[sel], result.asset.x[sel]] = 255
                            self._add_contour_paths(mask, unchecked_path)
            if not path.isEmpty():
                item = scene.addPath(path, QPen(QColor(color), 0))
                item.setZValue(5)
                item.setVisible(self._view_mode == 'overlay')
                self._overlay_items.append(item)

        if not unchecked_path.isEmpty():
            dim_pen = QPen(QColor(160, 160, 160, 95), 0, Qt.PenStyle.DashLine)
            item = scene.addPath(unchecked_path, dim_pen)
            item.setZValue(4)
            item.setVisible(self._view_mode == 'overlay')
            self._overlay_items.append(item)

        if self._selected_item is not None and self._view_mode != 'overlay':
            self._selected_item.hide()

    def set_checked_indices(self, checked: set[int]) -> None:
        self._checked_indices = set(checked)
        self._rebuild_overlays()

    def set_view_mode(self, mode: str, corrected_rgb: np.ndarray | None = None) -> None:
        if mode not in ('overlay', 'original', 'corrected'):
            raise ValueError(f'Unsupported view mode: {mode}')
        self._view_mode = mode
        if corrected_rgb is not None:
            self._corrected_rgb = np.ascontiguousarray(corrected_rgb)
        if self._pixmap_item is not None and self._original_rgb is not None:
            rgb = self._corrected_rgb if (mode == 'corrected' and self._corrected_rgb is not None) else self._original_rgb
            self._pixmap_item.setPixmap(self._rgb_pixmap(rgb))
        show_overlay = mode == 'overlay'
        for item in self._overlay_items:
            item.setVisible(show_overlay)
        if self._selected_item is not None:
            self._selected_item.setVisible(show_overlay and self._has_highlight)

    def highlight(self, index):
        if self._selected_item is not None and 0 <= index < len(self._centers):
            x, y = self._centers[index]
            self._has_highlight = True
            self._selected_item.setPos(x, y)
            self._selected_item.setVisible(self._view_mode == 'overlay')
            self.ensureVisible(self._selected_item)

    def focus_candidate(self, index: int, min_scale: float = 4.0) -> None:
        if not (0 <= index < len(self._centers)):
            return
        self._fit_to_view = False
        x, y = self._centers[index]
        if self.current_zoom() < min_scale:
            self.resetTransform()
            self.scale(min_scale, min_scale)
            self.zoom_changed.emit(self.current_zoom())
        if self._selected_item is not None:
            self._has_highlight = True
            self._selected_item.setPos(x, y)
            self._selected_item.setVisible(self._view_mode == 'overlay')
        self.centerOn(x, y)

    def mousePressEvent(self, event):
        self._press = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        pos = event.position().toPoint()
        if (event.button() == Qt.MouseButton.LeftButton and (pos - self._press).manhattanLength() < 5
                and len(self._centers)):
            point = self.mapToScene(pos)
            distance = np.linalg.norm(self._centers - [point.x(), point.y()], axis=1)
            index = int(distance.argmin())
            if distance[index] * self.transform().m11() <= 10:
                self.candidate_clicked.emit(index)
        super().mouseReleaseEvent(event)

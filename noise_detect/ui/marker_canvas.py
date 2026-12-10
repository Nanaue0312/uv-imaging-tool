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

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self._centers = np.empty((0, 2))
        self._press = QPoint()
        self._selected_item = None

    def set_result(self, rgb, result, *, exact_points=False):
        scene = self.scene()
        self._selected_item = None
        scene.clear()
        h, w = rgb.shape[:2]
        image = QImage(rgb.data, w, h, rgb.strides[0], QImage.Format.Format_RGB888)
        scene.addPixmap(QPixmap.fromImage(image.copy()))
        self.setSceneRect(0, 0, w, h)
        self._centers = np.array([(c.x + .5, c.y + .5) for c in result.candidates]).reshape(-1, 2)
        colors = {'bright': 'red', 'dark': 'cyan', 'soft': 'lime', 'review': 'orange'}
        for kind, color in colors.items():
            path = QPainterPath()
            for c in result.candidates:
                if c.kind != kind:
                    continue
                x, y = c.x + .5, c.y + .5
                path.moveTo(x - 5, y); path.lineTo(x + 5, y)
                path.moveTo(x, y - 5); path.lineTo(x, y + 5)
                if not exact_points and kind in ('bright', 'dark'):
                    # Firmware clips its centered 5×5 footprint at image boundaries.
                    path.addRect(QRectF(c.x - 2, c.y - 2, 5, 5).intersected(self.sceneRect()))
            if kind == 'soft' and result.asset is not None:
                mask = np.zeros((h, w), np.uint8)
                mask[result.asset.y, result.asset.x] = 255
                contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
                for contour in contours:
                    points = contour[:, 0, :]
                    path.moveTo(float(points[0, 0]) + .5, float(points[0, 1]) + .5)
                    for px, py in points[1:]:
                        path.lineTo(float(px) + .5, float(py) + .5)
                    path.closeSubpath()
            scene.addPath(path, QPen(QColor(color), 0))
        self._selected_item = scene.addEllipse(-7, -7, 14, 14, QPen(QColor('yellow'), 0))
        self._selected_item.hide()
        self.fit_image()

    def highlight(self, index):
        if self._selected_item is not None and 0 <= index < len(self._centers):
            x, y = self._centers[index]
            self._selected_item.setPos(x, y)
            self._selected_item.show()
            self.ensureVisible(self._selected_item)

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

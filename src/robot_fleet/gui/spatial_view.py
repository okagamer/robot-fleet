"""Rotatable orthographic view of the same immutable simulation snapshots."""

import math
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget

from robot_fleet.models import Robot, RobotState, Task, TaskState
from robot_fleet.models.validation import Cell
from robot_fleet.simulation.engine import SimulationSnapshot

type Entity = tuple[str, str]
type Point3D = tuple[float, float, float]
type Bounds3D = tuple[float, float, float, float, float, float]

ROBOT_COLORS = {
    RobotState.IDLE: "#64748b",
    RobotState.MOVING: "#2563eb",
    RobotState.WORKING: "#7c3aed",
    RobotState.WAITING: "#d97706",
    RobotState.CHARGING: "#22b8e5",
    RobotState.FAILED: "#dc2626",
    RobotState.OFFLINE: "#475569",
}
TASK_COLORS = {
    TaskState.WAITING: "#ca8a04",
    TaskState.ASSIGNED: "#0284c7",
    TaskState.IN_PROGRESS: "#9333ea",
    TaskState.COMPLETED: "#a5b4fc",
    TaskState.FAILED: "#dc2626",
}


_SCENE_TOP = QColor("#1e3047")
_SCENE_BOTTOM = QColor("#101b2b")
_GRID = QColor("#3e556c")
_FLOOR = QColor("#283e54")
STATION_COLOR = "#2788b6"
_STATION = QColor(STATION_COLOR)
_WHEELS = QColor("#101c2a")
_LIGHT = QColor("#edf6fb")
_SELECTION = QColor("#dbeafe")


@dataclass(frozen=True, slots=True)
class Camera:
    yaw: float
    elevation: float

    def plane(self, x: float, y: float) -> tuple[float, float]:
        cosine, sine = math.cos(self.yaw), math.sin(self.yaw)
        return cosine * x - sine * y, sine * x + cosine * y

    def project(self, x: float, y: float, z: float) -> QPointF:
        u, v = self.plane(x, y)
        return QPointF(u, v * math.sin(self.elevation) - z * math.cos(self.elevation))

    def ground(self, point: QPointF) -> Cell:
        u, v = point.x(), point.y() / math.sin(self.elevation)
        cosine, sine = math.cos(self.yaw), math.sin(self.yaw)
        return math.floor(cosine * u + sine * v), math.floor(-sine * u + cosine * v)


@dataclass(frozen=True, slots=True)
class _Hit:
    shape: QPolygonF
    cell: Cell
    entity: Entity | None = None


class SpatialView(QWidget):
    selected = Signal(str, str)
    cell_clicked = Signal(int, int)
    selection_cleared = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setAccessibleName("Об’ємна карта руху")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.camera = Camera(math.radians(36), math.radians(46))
        self.snapshot: SimulationSnapshot | None = None
        self.entity: Entity | None = None
        self.edit_mode = False
        self.routes_visible = True
        self.reservations_visible = False
        self._zoom = 1.0
        self._pan = QPointF()
        self._press: QPointF | None = None
        self._last = QPointF()
        self._dragged = False
        self._hits: list[_Hit] = []

    def render_snapshot(self, snapshot: SimulationSnapshot) -> None:
        if self.snapshot is None or snapshot.run_id != self.snapshot.run_id:
            self.entity = None
            self.fit_map()
        self.snapshot = snapshot
        self.update()

    def select_entity(self, kind: str, entity_id: str) -> None:
        self.entity = (kind, entity_id)
        self.update()

    def clear_selection(self) -> None:
        self.entity = None
        self.update()

    def clear_snapshot(self) -> None:
        self.snapshot = None
        self.clear_selection()

    def fit_map(self) -> None:
        self._zoom = 1.0
        self._pan = QPointF()
        self.update()

    def zoom_by(self, factor: float) -> None:
        if self.snapshot is not None:
            self._zoom = max(0.4, min(12.0, self._zoom * factor))
            self.update()

    def _viewport(self, snapshot: SimulationSnapshot) -> tuple[QPointF, float]:
        bounds = QPolygonF(
            [
                self.camera.project(x, y, z)
                for x in (0, snapshot.grid.width)
                for y in (0, snapshot.grid.height)
                for z in (-0.22, 1.1)
            ]
        ).boundingRect()
        scale = self._zoom * min(
            max(1, self.width() - 42) / bounds.width(),
            max(1, self.height() - 46) / bounds.height(),
        )
        origin = QPointF(self.width() / 2, self.height() / 2)
        return origin + self._pan - bounds.center() * scale, scale

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        try:
            background = QLinearGradient(0, 0, 0, self.height())
            background.setColorAt(0, _SCENE_TOP)
            background.setColorAt(1, _SCENE_BOTTOM)
            painter.fillRect(self.rect(), background)
            self._hits.clear()
            snapshot = self.snapshot
            if snapshot is None:
                return
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            origin, scale = self._viewport(snapshot)
            scene = _ScenePainter(painter, self.camera, origin, scale, self.entity)
            scene.draw(snapshot, self.routes_visible, self.reservations_visible)
            self._hits = scene.hits
        finally:
            painter.end()

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self.snapshot is None or not (delta := event.angleDelta().y()):
            super().wheelEvent(event)
            return
        anchor = event.position()
        base = QPointF(self.width() / 2, self.height() / 2) + self._pan
        previous_zoom = self._zoom
        self.zoom_by(1.15 if delta > 0 else 1 / 1.15)
        self._pan += (anchor - base) * (1 - self._zoom / previous_zoom)
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            self._press = self._last = event.position()
            self._dragged = False
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self.snapshot is None or self._press is None:
            return
        pos = event.position()
        if not self._dragged and (pos - self._press).manhattanLength() < (
            QApplication.startDragDistance()
        ):
            return
        self._dragged = True
        delta = pos - self._last
        self._last = pos
        if event.buttons() & Qt.MouseButton.RightButton:
            self.camera = Camera(
                (self.camera.yaw + delta.x() * 0.009) % math.tau,
                max(
                    math.radians(24),
                    min(math.radians(76), self.camera.elevation + delta.y() * 0.008),
                ),
            )
        elif event.buttons() & Qt.MouseButton.LeftButton:
            self._pan += delta
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._press is not None
            and not self._dragged
            and self.snapshot is not None
        ):
            self._click(event.position(), self.snapshot)
        self._press = None
        event.accept()

    def _click(self, point: QPointF, snapshot: SimulationSnapshot) -> None:
        hit = next(
            (
                item
                for item in reversed(self._hits)
                if item.shape.containsPoint(point, Qt.FillRule.OddEvenFill)
            ),
            None,
        )
        if self.edit_mode:
            origin, scale = self._viewport(snapshot)
            cell = hit.cell if hit else self.camera.ground((point - origin) / scale)
            if 0 <= cell[0] < snapshot.grid.width and 0 <= cell[1] < snapshot.grid.height:
                self.cell_clicked.emit(*cell)
        elif hit is not None and hit.entity is not None:
            self.selected.emit(*hit.entity)
        else:
            self.clear_selection()
            self.selection_cleared.emit()


class _ScenePainter:
    def __init__(
        self,
        painter: QPainter,
        camera: Camera,
        origin: QPointF,
        scale: float,
        selection: Entity | None,
    ) -> None:
        self.painter = painter
        self.camera = camera
        self.origin = origin
        self.scale = scale
        self.selection = selection
        self.hits: list[_Hit] = []
        self.outline = QPen(QColor("#152333"), 0.85)
        self.names: list[tuple[str, Point3D, QColor, Entity, Cell]] = []
        self.labels: list[QRectF] = []

    def point(self, xyz: Point3D) -> QPointF:
        return self.origin + self.camera.project(*xyz) * self.scale

    def polygon(self, points: tuple[Point3D, ...], fill: QColor, pen: QPen) -> QPolygonF:
        polygon = QPolygonF([self.point(p) for p in points])
        self.painter.setPen(pen)
        self.painter.setBrush(fill)
        self.painter.drawPolygon(polygon)
        return polygon

    def box(
        self,
        bounds: Bounds3D,
        color: QColor,
        cell: Cell | None = None,
        entity: Entity | None = None,
    ) -> None:
        x0, y0, x1, y1, bottom, top = bounds
        near_x = x1 if math.sin(self.camera.yaw) >= 0 else x0
        near_y = y1 if math.cos(self.camera.yaw) >= 0 else y0
        faces = (
            (
                ((near_x, y0, bottom), (near_x, y1, bottom), (near_x, y1, top), (near_x, y0, top)),
                color.darker(170),
            ),
            (
                ((x0, near_y, bottom), (x1, near_y, bottom), (x1, near_y, top), (x0, near_y, top)),
                color.darker(135),
            ),
            (((x0, y0, top), (x1, y0, top), (x1, y1, top), (x0, y1, top)), color.lighter(112)),
        )
        border = QPen(_SELECTION, 1.6) if entity and self.selection == entity else self.outline
        for points, fill in faces:
            polygon = self.polygon(points, fill, border)
            if cell is not None:
                self.hits.append(_Hit(polygon, cell, entity))

    def draw(self, snapshot: SimulationSnapshot, routes: bool, reservations: bool) -> None:
        grid = snapshot.grid
        self.box((0, 0, grid.width, grid.height, -0.20, 0), _FLOOR)
        self.painter.setPen(QPen(_GRID, 0.8))
        for x in range(1, grid.width):
            self.painter.drawLine(self.point((x, 0, 0)), self.point((x, grid.height, 0)))
        for y in range(1, grid.height):
            self.painter.drawLine(self.point((0, y, 0)), self.point((grid.width, y, 0)))

        occupied = {cell: rid for rid, cell in snapshot.occupancy}
        robots = [
            r
            for r in snapshot.robots
            if not snapshot.collision_safe or occupied.get(r.position) == r.id
        ]
        robot_cells = {r.position for r in robots}
        for x, y in sorted(grid.chargers):
            self.box((x + 0.06, y + 0.06, x + 0.94, y + 0.94, 0, 0.08), _STATION)
        for view in snapshot.stations:
            station = view.station
            x, y = station.position
            entity = ("station", station.station_id)
            self.box(
                (x + 0.13, y + 0.13, x + 0.87, y + 0.87, 0.08, 0.12),
                _STATION,
                station.position,
                entity,
            )
            count = sum(slot in occupied for slot in station.slots)
            self.names.append(
                (
                    f"{station.station_id}  {count}/{station.capacity}",
                    (x + 0.5, y + 0.5, 0.15),
                    QColor("#b9e6ff"),
                    entity,
                    station.position,
                )
            )

        if routes:
            self._routes(robots)
        if reservations:
            self.painter.setPen(QPen(QColor("#fb7185"), 1.4, Qt.PenStyle.DashLine))
            self.painter.setBrush(Qt.BrushStyle.NoBrush)
            for intent in snapshot.reservations:
                x, y = intent.target_cell
                self.painter.drawPolygon(
                    QPolygonF(
                        [
                            self.point((x + a, y + b, 0.15))
                            for a, b in ((0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9))
                        ]
                    )
                )

        objects: list[tuple[Cell, Cell | Robot | Task]] = [
            (cell, cell) for cell in sorted(grid.obstacles)
        ]
        objects.extend((t.position, t) for t in snapshot.tasks)
        objects.extend((r.position, r) for r in robots)
        objects.sort(key=lambda item: self.camera.plane(*item[0])[1])
        for (x, y), obj in objects:
            if isinstance(obj, Robot):
                self._robot(obj, 0.12 if obj.position in grid.chargers else 0)
            elif isinstance(obj, Task):
                self._task(obj, obj.position in robot_cells)
            else:
                self.box(
                    (x + 0.025, y + 0.025, x + 0.975, y + 0.975, 0, 0.73), QColor("#53677b"), (x, y)
                )
        order = {"robot": 0, "station": 1, "task": 2}
        self.names.sort(key=lambda item: (item[3] != self.selection, order[item[3][0]]))
        for name, point, color, entity, cell in self.names:
            self._label(name, self.point(point), color, entity, cell)

    def _routes(self, robots: list[Robot]) -> None:
        self.painter.setBrush(Qt.BrushStyle.NoBrush)
        for robot in robots:
            if not robot.route:
                continue
            selected = self.selection == ("robot", robot.id)
            path = QPainterPath()
            x, y = robot.position
            path.moveTo(self.point((x + 0.5, y + 0.5, 0.13)))
            for x, y in robot.route:
                path.lineTo(self.point((x + 0.5, y + 0.5, 0.13)))
            self.painter.setPen(
                QPen(QColor("#bae6fd" if selected else "#60a5fa"), 2.5 if selected else 1.3)
            )
            self.painter.drawPath(path)

    def _robot(self, robot: Robot, base: float) -> None:
        x, y = robot.position
        entity = ("robot", robot.id)
        color = QColor(ROBOT_COLORS[robot.state])
        self.box(
            (x + 0.19, y + 0.23, x + 0.81, y + 0.77, base, base + 0.18),
            _WHEELS,
            robot.position,
            entity,
        )
        self.box(
            (x + 0.22, y + 0.26, x + 0.78, y + 0.74, base + 0.18, base + 0.42),
            color,
            robot.position,
            entity,
        )
        self.box(
            (x + 0.42, y + 0.40, x + 0.58, y + 0.55, base + 0.42, base + 0.56),
            _WHEELS,
            robot.position,
            entity,
        )
        self.painter.setPen(QPen(QColor("#0d1c2d"), 2.7))
        battery_start = self.point((x + 0.28, y + 0.65, base + 0.43))
        self.painter.drawLine(battery_start, self.point((x + 0.72, y + 0.65, base + 0.43)))
        self.painter.setPen(QPen(QColor("#7dd3fc" if robot.battery >= 25 else "#fb7185"), 1.5))
        self.painter.drawLine(
            battery_start,
            self.point((x + 0.28 + 0.44 * robot.battery / 100, y + 0.65, base + 0.43)),
        )
        self.names.append(
            (robot.id, (x + 0.5, y + 0.5, base + 0.58), _LIGHT, entity, robot.position)
        )

    def _task(self, task: Task, shared: bool) -> None:
        x, y = task.position
        if shared:
            a, b = (
                0.12 if math.sin(self.camera.yaw) < 0 else 0.88,
                0.12 if math.cos(self.camera.yaw) < 0 else 0.88,
            )
        else:
            a = b = 0.50
        edge = 0.11 if shared else 0.16
        entity = ("task", task.id)
        color = QColor(TASK_COLORS[task.status])
        self.box(
            (x + a - edge, y + b - edge, x + a + edge, y + b + edge, 0, 0.24),
            color,
            task.position,
            entity,
        )
        self.names.append(
            (task.id, (x + a, y + b, 0.28), color.lighter(175), entity, task.position)
        )

    def _label(self, text: str, anchor: QPointF, color: QColor, entity: Entity, cell: Cell) -> None:
        selected = self.selection == entity
        minimum_scale = 12 if entity[0] == "robot" else 16
        if self.scale < minimum_scale and not selected:
            return
        font = QFont("Noto Sans")
        font.setPixelSize(max(9, min(13, round(self.scale * 0.24))))
        font.setBold(entity[0] == "robot")
        self.painter.setFont(font)
        metrics = self.painter.fontMetrics()
        text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, 132)
        width = metrics.horizontalAdvance(text) + 10
        height = metrics.height() + 2
        x, y = anchor.x(), anchor.y()
        positions = (
            QRectF(x - width / 2, y - height - 2, width, height),
            QRectF(x + 9, y - height / 2, width, height),
            QRectF(x - width - 9, y - height / 2, width, height),
            QRectF(x - width / 2, y - 2 * height - 5, width, height),
        )
        clip = QRectF(self.painter.viewport()).adjusted(3, 3, -3, -3)
        rect = next(
            (
                position
                for position in positions
                if clip.contains(position)
                and not any(
                    claimed.intersects(position.adjusted(-2, -2, 2, 2)) for claimed in self.labels
                )
            ),
            None,
        )
        if rect is None:
            return
        self.labels.append(rect)
        if rect != positions[0]:
            self.painter.setPen(QPen(color.darker(180), 0.8))
            self.painter.drawLine(anchor, rect.center())
        self.painter.setPen(QPen(_SELECTION, 1) if selected else Qt.PenStyle.NoPen)
        self.painter.setBrush(QColor("#102131"))
        self.painter.drawRoundedRect(rect, 3, 3)
        self.painter.setPen(color)
        self.painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        self.hits.append(_Hit(QPolygonF(rect), cell, entity))

"""A4 rendering of the validated report using Qt's PDF paint device."""

from collections import defaultdict

from PySide6.QtCore import QFileDevice, QIODevice, QMarginsF, QPointF, QRectF, QSaveFile, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QPageLayout,
    QPageSize,
    QPainter,
    QPdfWriter,
    QTextLayout,
    QTextOption,
)

from robot_fleet.analytics.evidence import Fact, Section
from robot_fleet.analytics.report import Report, number

TITLE = "Аналітичний звіт симуляції"
NAVY = QColor("#132b41")
INK = QColor("#203449")
MUTED = QColor("#426173")
ACCENT = QColor("#2454a6")
RULE = QColor("#c8d9e3")
PALE = QColor("#f1f6f8")
WHITE = QColor("#ffffff")


def save_pdf(report: Report, path: str) -> bool:
    output = QSaveFile(path)
    if not output.open(QIODevice.OpenModeFlag.WriteOnly):
        return False
    writer = QPdfWriter(output)
    rendered = _render(report, writer)
    del writer
    if not rendered or output.error() != QFileDevice.FileError.NoError:
        output.cancelWriting()
        return False
    return output.commit()


def _render(report: Report, writer: QPdfWriter) -> bool:
    writer.setTitle(TITLE)
    writer.setCreator("Симулятор флоту роботів")
    writer.setResolution(72)
    writer.setPageLayout(
        QPageLayout(
            QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait, QMarginsF()
        )
    )
    painter = QPainter()
    if not painter.begin(writer):
        return False
    try:
        layout = _PageLayout(painter, writer)
        layout.render(report)
        layout.footer()
        return True
    except OSError:
        return False
    finally:
        painter.end()


def _font(size: int, *, bold: bool = False) -> QFont:
    font = QFont("Noto Sans")
    font.setPixelSize(size)
    font.setBold(bold)
    return font


def _wrapped(text: str, font: QFont, width: float) -> QTextLayout:
    layout = QTextLayout(" ".join(text.split()), font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    layout.beginLayout()
    while (line := layout.createLine()).isValid():
        line.setLineWidth(width)
    layout.endLayout()
    return layout


def _height(layout: QTextLayout) -> float:
    return sum(layout.lineAt(i).height() for i in range(layout.lineCount()))


class _PageLayout:
    def __init__(self, painter: QPainter, writer: QPdfWriter) -> None:
        self.painter = painter
        self.writer = writer
        paper = writer.pageLayout().fullRectPoints()
        self.x = 42.0
        self.width = paper.width() - 2 * self.x
        self.bottom = paper.height() - 48.0
        self.y = 40.0
        self.page = 1
        self.body_font = _font(10)
        self.meta_font = _font(8)
        self.value_font = _font(10, bold=True)

    def box(self, x: float, y: float, width: float, height: float, color: QColor) -> None:
        self.painter.fillRect(QRectF(x, y, width, height), color)

    def text(self, text: str, x: float, baseline: float, font: QFont, color: QColor) -> None:
        self.painter.setFont(font)
        self.painter.setPen(color)
        self.painter.drawText(QPointF(x, baseline), text)

    def footer(self) -> None:
        self.box(self.x, self.bottom + 14, self.width, 0.7, RULE)
        baseline = self.bottom + 30
        self.text("Симулятор флоту роботів", self.x, baseline, self.meta_font, MUTED)
        self.painter.setFont(self.meta_font)
        self.painter.drawText(
            QRectF(self.x, baseline - 11, self.width, 14),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"Сторінка {self.page}",
        )

    def ensure_space(self, height: float) -> None:
        if self.y + height <= self.bottom:
            return
        self.footer()
        if not self.writer.newPage():
            raise OSError("PDF page allocation failed")
        self.page += 1
        self.y = 44

    def header(self, report: Report) -> None:
        self.box(0, 0, self.width + 2 * self.x, 122, NAVY)
        self.box(self.x, 29, 26, 3, QColor("#93c5fd"))
        self.text("СИМУЛЯТОР ФЛОТУ РОБОТІВ", self.x, 52, _font(10, bold=True), QColor("#c5d9f3"))
        self.text(TITLE, self.x, 88, _font(27, bold=True), WHITE)
        facts = report.evidence.values()
        cards = (
            ("Виконано завдань", f"{facts['completed']} / {facts['tasks']}"),
            ("Модельний час", number(facts["elapsed"], "с")),
            ("Завантаженість", number(facts["utilization"], "%")),
        )
        gap = 10.0
        card_width = (self.width - 2 * gap) / 3
        for index, (label, value) in enumerate(cards):
            left = self.x + index * (card_width + gap)
            self.box(left, 138, card_width, 64, PALE)
            self.box(left, 138, 2, 64, ACCENT)
            self.text(label, left + 12, 158, _font(9), MUTED)
            self.text(value, left + 12, 185, _font(19, bold=True), NAVY)
        self.y = 222

    def heading(self, title: str, lead_height: float) -> None:
        self.ensure_space(31 + lead_height)
        self.text(title, self.x, self.y + 15, _font(14, bold=True), ACCENT)
        self.box(self.x, self.y + 23, self.width, 0.7, RULE)
        self.y += 31

    def paragraph(self, text: str) -> None:
        layout = _wrapped(text, self.body_font, self.width)
        height = _height(layout)
        if height <= self.bottom - 44:
            self.ensure_space(height)
        for index in range(layout.lineCount()):
            line = layout.lineAt(index)
            self.ensure_space(line.height())
            self.painter.setPen(INK)
            line.draw(self.painter, QPointF(self.x, self.y))
            self.y += line.height()
        self.y += 6

    def metric(self, fact: Fact, index: int) -> None:
        padding = 8.0
        value_column = 128.0
        label = _wrapped(fact.label, self.body_font, self.width - value_column - 2 * padding)
        height = 9 + _height(label)
        self.ensure_space(height)
        if index % 2 == 0:
            self.box(self.x, self.y, self.width, height, PALE)
        self.painter.setPen(INK)
        line_y = self.y + 4
        for i in range(label.lineCount()):
            line = label.lineAt(i)
            line.draw(self.painter, QPointF(self.x + padding, line_y))
            line_y += line.height()
        self.text(
            number(fact.value, fact.unit),
            self.x + self.width - value_column,
            self.y + 15,
            self.value_font,
            NAVY,
        )
        self.y += height + 1

    def render(self, report: Report) -> None:
        self.header(report)
        metrics: defaultdict[str, list[Fact]] = defaultdict(list)
        for fact in report.highlights():
            if fact.id not in {"elapsed", "tasks", "completed", "utilization"} and (
                fact.id != "completion_rate" or fact.value != 100
            ):
                metrics[fact.section].append(fact)
        for title, paragraphs in report.sections(include_facts=False, include_notice=False):
            if not (paragraphs or metrics[title]):
                continue
            starts_with_paragraph = bool(paragraphs) and (
                title == Section.OVERVIEW or not metrics[title]
            )
            lead_height = 33.0
            if starts_with_paragraph:
                height = _height(_wrapped(paragraphs[0], self.body_font, self.width))
                if height <= self.bottom - 44 - 31:
                    lead_height = height
            self.heading(title, lead_height)
            if starts_with_paragraph:
                for text in paragraphs:
                    self.paragraph(text)
            for index, fact in enumerate(metrics[title]):
                self.metric(fact, index)
            if metrics[title]:
                self.y += 5
            if not starts_with_paragraph:
                for text in paragraphs:
                    self.paragraph(text)
            self.y += 14

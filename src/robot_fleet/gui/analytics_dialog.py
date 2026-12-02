"""Modeless report view with cancellable, loopback-only Ollama requests."""

import json
from collections.abc import Callable
from time import perf_counter
from typing import Any

from PySide6.QtCore import QIODevice, QObject, QSaveFile, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtNetwork import (
    QNetworkAccessManager,
    QNetworkProxy,
    QNetworkReply,
    QNetworkRequest,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from robot_fleet.analytics.evidence import Evidence
from robot_fleet.analytics.interpretation import Statement, candidates
from robot_fleet.analytics.ollama import (
    BASE_URL,
    GENERATION_MS,
    OPTIONS,
    PROBE_MS,
    REQUEST_LIMIT,
    Model,
    chat_payload,
    chat_result,
    installed_models,
)
from robot_fleet.analytics.report import Generation, Report, number
from robot_fleet.gui.report_pdf import save_pdf


class OllamaHttp(QObject):
    result = Signal(object)
    failed = Signal(str)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.manager = QNetworkAccessManager(self)
        self.manager.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self.reply: QNetworkReply | None = None
        self.body = bytearray()

    def request(self, path: str, payload: dict[str, Any] | None = None) -> None:
        request = QNetworkRequest(QUrl(BASE_URL + path))
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        if payload is None:
            reply = self.manager.get(request)
        else:
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
            reply = self.manager.post(
                request, json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
            )
        self.reply = reply
        self.body.clear()
        reply.setReadBufferSize(64 * 1024)
        reply.readyRead.connect(self._read)
        reply.finished.connect(self._finished)

    @Slot()
    def _read(self) -> None:
        reply = self.reply
        if reply is None or self.sender() is not reply:
            return
        self.body.extend(reply.readAll().data())
        if len(self.body) > REQUEST_LIMIT:
            self.cancel()
            self.failed.emit("Відповідь Ollama перевищила допустимий розмір.")

    @Slot()
    def _finished(self) -> None:
        reply = self.reply
        if reply is None or self.sender() is not reply:
            return
        self._read()
        if self.reply is None:
            return
        self.reply = None
        reply.deleteLater()
        if reply.error() != QNetworkReply.NetworkError.NoError:
            code = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            self.failed.emit(
                f"Ollama повернула помилку HTTP {code}."
                if isinstance(code, int)
                else "Локальна Ollama недоступна за адресою 127.0.0.1:11434."
            )
            return
        if reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) != 200:
            self.failed.emit("Локальна Ollama повернула неочікуваний статус HTTP.")
            return
        try:
            data = json.loads(self.body)
            if not isinstance(data, dict):
                raise ValueError()
        except (ValueError, RecursionError):
            self.failed.emit("Ollama повернула некоректний JSON.")
        else:
            self.result.emit(data)

    def cancel(self) -> None:
        reply, self.reply = self.reply, None
        self.body.clear()
        if reply is not None:
            reply.abort()
            reply.deleteLater()


class AnalyticsDialog(QDialog):
    def __init__(self, evidence: Evidence, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Аналітичний звіт симуляції")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(880, 680)
        self.report = Report(evidence)
        self.options = candidates(evidence)
        self.runtime = ""
        self._started: float | None = None
        self._next: Callable[[dict[str, Any]], None] | None = None
        self.http = OllamaHttp(self)
        self.http.result.connect(self._response)
        self.http.failed.connect(self._fallback)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self._timeout)
        self.finished.connect(self._stop)

        self.models = QComboBox()
        model_label = QLabel("Локальна модель")
        model_label.setBuddy(self.models)
        self.probe_button = QPushButton("Перевірити Ollama")
        self.generate = QPushButton("Сформувати звіт")
        self.generate.setObjectName("primaryButton")
        self.cancel_button = QPushButton("Скасувати")
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(7)
        self.progress.setTextVisible(False)
        self.viewer = QTextBrowser()
        copy = QPushButton("Копіювати текст")
        markdown = QPushButton("Зберегти Markdown…")
        html = QPushButton("Зберегти HTML…")
        pdf = QPushButton("Зберегти PDF…")
        pdf.setObjectName("primaryButton")
        close = QPushButton("Закрити")

        top, bottom = QHBoxLayout(), QHBoxLayout()
        controls = (model_label, self.models, self.probe_button, self.generate, self.cancel_button)
        for widget in controls:
            top.addWidget(widget, 1 if widget is self.models else 0)
        for widget in (pdf, copy, markdown, html):
            bottom.addWidget(widget)
        bottom.addStretch()
        bottom.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        layout.addWidget(self.viewer)
        layout.addLayout(bottom)

        self.probe_button.clicked.connect(self.probe)
        self.generate.clicked.connect(self.start)
        self.cancel_button.clicked.connect(lambda: self._fallback("Запит скасовано."))
        close.clicked.connect(self.close)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.viewer.toPlainText()))
        markdown.clicked.connect(lambda: self.save("md"))
        html.clicked.connect(lambda: self.save("html"))
        pdf.clicked.connect(lambda: self.save("pdf"))
        self._display(self.report)
        self.probe()

    def _display(self, report: Report) -> None:
        self.report = report
        self.viewer.setHtml(report.html())

    def _busy(self, busy: bool) -> None:
        self.progress.setVisible(busy)
        self.probe_button.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        self.models.setEnabled(not busy and self.models.count() > 0)
        self.generate.setEnabled(not busy and self.models.count() > 0)

    def _request(
        self,
        path: str,
        then: Callable[[dict[str, Any]], None],
        payload: dict[str, Any] | None = None,
    ) -> None:
        self._next = then
        self.http.request(path, payload)

    @Slot(object)
    def _response(self, data: dict[str, Any]) -> None:
        callback = self._next
        self._next = None
        if callback is not None:
            try:
                callback(data)
            except (ValueError, RecursionError):
                self._fallback("Ollama або модель повернула некоректні дані.")

    @Slot()
    def probe(self) -> None:
        self._stop()
        self.models.clear()
        self.runtime = ""
        self._busy(True)
        self.status.setText("Перевіряємо доступність локальної Ollama…")
        self.timer.start(PROBE_MS)
        self._request("/api/version", self._version)

    def _version(self, data: dict[str, Any]) -> None:
        version = data.get("version")
        if not isinstance(version, str) or not version.strip():
            raise ValueError()
        self.runtime = version
        self._request("/api/tags", self._models)

    def _models(self, data: dict[str, Any]) -> None:
        for model in installed_models(data):
            self.models.addItem(model.name, model)
        if not self.models.count():
            self._fallback("В Ollama немає встановлених локальних моделей.")
            return
        self._stop()
        self.status.setText(f"Ollama {self.runtime} доступна. Оберіть модель та сформуйте звіт.")
        if self.report.notice:
            self._display(Report(self.report.evidence))

    @Slot()
    def start(self) -> None:
        model = self.models.currentData()
        if self._next is not None or not isinstance(model, Model):
            return
        self._started = perf_counter()
        self._display(Report(self.report.evidence))
        self._busy(True)
        self.status.setText(f"Формуємо звіт. Локальна модель {model.name}…")
        self.timer.start(GENERATION_MS)
        # Recheck that the selected installed tag still identifies this exact artifact.
        self._request("/api/tags", lambda data: self._confirm(model, data))

    def _confirm(self, model: Model, data: dict[str, Any]) -> None:
        if model not in installed_models(data):
            self._fallback("Вибрана модель зникла або змінилася. Перевірте список моделей.")
            return
        self._request("/api/show", lambda show: self._chat(model, show), {"model": model.name})

    def _chat(self, model: Model, show: dict[str, Any]) -> None:
        payload = chat_payload(self.report.evidence, model, self.options, show)
        params = dict(OPTIONS)
        if "think" in payload:
            params["think"] = False
        self._request("/api/chat", lambda data: self._complete(model, params, data), payload)

    def _complete(
        self,
        model: Model,
        params: dict[str, int | float],
        data: dict[str, Any],
    ) -> None:
        try:
            statements: tuple[Statement, ...] = chat_result(data, model, self.options)
        except json.JSONDecodeError:
            self._fallback("Модель повернула некоректні дані. Помилка синтаксису JSON.")
            return
        except ValueError as error:
            self._fallback(f"Відповідь моделі відхилено — {error}.")
            return
        assert self._started is not None
        seconds = perf_counter() - self._started
        self._stop()
        self._display(
            Report(
                self.report.evidence,
                statements,
                Generation(self.runtime, model, seconds, tuple(params.items())),
            )
        )
        self.status.setText(f"AI-звіт готовий за {number(seconds, 'с')}.")

    def _timeout(self) -> None:
        self._fallback("Перевищено час очікування відповіді Ollama.")

    @Slot(str)
    def _fallback(self, message: str) -> None:
        if self._started is not None:
            message += f" Час запиту {number(perf_counter() - self._started, 'с')}."
        self._stop()
        self._display(Report(self.report.evidence, notice=message))
        self.status.setText(message + " Статистичний звіт доступний для перегляду й експорту.")

    @Slot()
    def _stop(self) -> None:
        self._next = None
        self._started = None
        self.timer.stop()
        self.http.cancel()
        self._busy(False)

    def save(self, extension: str) -> None:
        filters = {"html": "HTML (*.html)", "md": "Markdown (*.md)", "pdf": "PDF (*.pdf)"}
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Зберегти аналітичний звіт",
            f"fleet-report.{extension}",
            filters[extension],
        )
        if not path:
            return
        target = path if path.lower().endswith(f".{extension}") else f"{path}.{extension}"
        if extension == "pdf":
            self.status.setText(
                "Звіт PDF збережено."
                if save_pdf(self.report, target)
                else "Не вдалося зберегти звіт PDF."
            )
            return
        output = QSaveFile(target)
        data = (self.report.html() if extension == "html" else self.report.markdown()).encode()
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            self.status.setText("Не вдалося відкрити файл звіту для запису.")
        elif output.write(data) != len(data):
            output.cancelWriting()
            self.status.setText("Не вдалося записати звіт у файл.")
        elif not output.commit():
            self.status.setText("Не вдалося зберегти файл звіту.")
        else:
            self.status.setText("Звіт збережено.")

"""Ollama message contracts. Transport is supplied by the caller."""

from dataclasses import dataclass
from typing import Any

from robot_fleet.analytics.evidence import Evidence
from robot_fleet.analytics.interpretation import SYSTEM, Statement, prompt, schema, validate

BASE_URL = "http://127.0.0.1:11434"
PREFERRED_MODELS = ("qwen3.5:9b", "qwen3:14b")
OPTIONS = {"temperature": 0.1, "num_ctx": 8192, "num_predict": 2048}
REQUEST_LIMIT = 1024 * 1024
PROBE_MS = 4000
GENERATION_MS = 180_000


@dataclass(frozen=True, slots=True)
class Model:
    name: str
    digest: str
    quantization: str


def _remote(entry: dict[str, Any]) -> bool:
    return bool(entry.get("remote_model") or entry.get("remote_host"))


def installed_models(data: dict[str, Any]) -> tuple[Model, ...]:
    raw = data.get("models")
    if not isinstance(raw, list):
        raise ValueError("Ollama не повернула перелік моделей")
    models: dict[str, Model] = {}
    for entry in raw:
        if not isinstance(entry, dict) or _remote(entry):
            continue
        name, digest, size = entry.get("name"), entry.get("digest"), entry.get("size")
        if (
            not isinstance(name, str)
            or not name
            or "cloud" in name.lower()
            or not isinstance(digest, str)
            or not digest
            or type(size) is not int
            or size <= 0
        ):
            continue
        details = entry.get("details")
        quant = details.get("quantization_level") if isinstance(details, dict) else None
        models[name] = Model(name, digest, quant if isinstance(quant, str) else "—")
    return tuple(
        sorted(
            models.values(),
            key=lambda m: (
                m.name not in PREFERRED_MODELS,
                PREFERRED_MODELS.index(m.name) if m.name in PREFERRED_MODELS else 0,
                m.name,
            ),
        )
    )


def chat_payload(
    evidence: Evidence,
    model: Model,
    statements: tuple[Statement, ...],
    show: dict[str, Any],
) -> dict[str, Any]:
    capabilities = show.get("capabilities")
    if _remote(show) or not isinstance(capabilities, list) or "completion" not in capabilities:
        raise ValueError("Ollama не підтвердила локальну модель генерації тексту")
    result: dict[str, Any] = {
        "model": model.name,
        "stream": False,
        "format": schema(statements),
        "options": OPTIONS.copy(),
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": prompt(evidence, statements)},
        ],
    }
    if "thinking" in capabilities:
        result["think"] = False
    return result


def chat_result(
    data: dict[str, Any],
    model: Model,
    statements: tuple[Statement, ...],
) -> tuple[Statement, ...]:
    message = data.get("message")
    if data.get("model") != model.name or data.get("done") is not True:
        raise ValueError("Ollama не підтвердила завершення вибраною моделлю")
    if data.get("done_reason") not in (None, "stop"):
        raise ValueError("модель достроково припинила відповідь")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise ValueError("відповідь Ollama не містить тексту")
    return validate(message["content"], statements)

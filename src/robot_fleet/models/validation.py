"""Shared strict validation at domain and configuration boundaries."""

import math

type Cell = tuple[int, int]
type Vector = tuple[float, float]


def integer(name: str, value: int, *, minimum: int = 0) -> None:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")


def finite_number(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError(f"{name} must be a finite number")


def number(name: str, value: float, *, minimum: float = 0.0, positive: bool = False) -> None:
    finite_number(name, value)
    if value < minimum or (positive and value == minimum):
        relation = ">" if positive else ">="
        raise ValueError(f"{name} must be {relation} {minimum}")


def identifier(name: str, value: str) -> None:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")


def cell(name: str, value: Cell) -> None:
    if not isinstance(value, tuple) or len(value) != 2:
        raise ValueError(f"{name} must be an (x, y) tuple")
    for coordinate in value:
        integer(name, coordinate)

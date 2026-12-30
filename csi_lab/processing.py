"""HTTP-facing recipes and error contracts for the shared CSI transforms."""

from typing import Literal

from pydantic import Field

from .http import Body, Problem
from .signal import processing as core
from .signal.processing import VERSION, axis, decode, metrics, quality, summary, trend

__all__ = [
    "VERSION",
    "Options",
    "Recipe",
    "axis",
    "decode",
    "metrics",
    "process",
    "quality",
    "represent",
    "summary",
    "trend",
]


class Options(Body):
    align: bool = False
    slope: bool = False
    template: bool = False
    normalize: bool = False


class Recipe(Body):
    processing: Options = Field(default_factory=Options)
    strategy: Literal["auto", "manual", "sequence", "mean"] = "auto"
    first: int = Field(default=1, ge=1)
    last: int | None = Field(default=None, ge=1)
    packet: int | None = Field(default=None, ge=1)


def process(h, k, opts, factor=None, *, amplitude_floor=1):
    try:
        return core.process(h, k, opts, factor, amplitude_floor=amplitude_floor)
    except core.SignalError as exc:
        raise Problem(422, exc.code, str(exc)) from exc


def represent(data, recipe):
    try:
        return core.represent(data, recipe)
    except core.SignalError as exc:
        raise Problem(422, exc.code, str(exc)) from exc

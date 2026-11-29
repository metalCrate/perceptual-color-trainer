"""Load the versioned protocol file and expose it with its content hash."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path

from ctrainer.staircase import StaircaseParams

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "protocol" / "protocol_v1.json"


def lch_to_lab(l: float, c: float, h: float) -> tuple[float, float, float]:
    r = math.radians(h)
    a = round(c * math.cos(r), 10) + 0.0
    b = round(c * math.sin(r), 10) + 0.0
    return (float(l), a, b)


@dataclass(frozen=True)
class Region:
    region_id: str
    axis: str
    lab: tuple[float, float, float]
    direction: int
    practice: bool


@dataclass(frozen=True)
class Protocol:
    raw: dict
    sha256: str

    @classmethod
    def load(cls, path: str | Path = DEFAULT_PATH) -> "Protocol":
        data = Path(path).read_bytes()
        return cls(raw=json.loads(data), sha256=hashlib.sha256(data).hexdigest())

    @property
    def staircase(self) -> StaircaseParams:
        return StaircaseParams.from_protocol(self.raw["staircase"])

    @property
    def timing(self) -> dict:
        return dict(self.raw["timing_ms"])

    def region(self, region_id: str) -> Region:
        if region_id in self.raw["regions"]:
            r = self.raw["regions"][region_id]
            return Region(region_id, r["axis"], lch_to_lab(*r["lch"]), self.raw["directions"][r["axis"]], False)
        if region_id in self.raw["practice_regions"]:
            r = self.raw["practice_regions"][region_id]
            return Region(region_id, r["axis"], lch_to_lab(*r["lch"]), int(r["direction"]), True)
        raise KeyError(f"unknown region_id: {region_id!r}")

    def all_region_ids(self) -> list[str]:
        return list(self.raw["regions"]) + list(self.raw["practice_regions"])

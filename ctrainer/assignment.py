"""Seeded holdout / matched-training assignment (algorithm v1).

Amendment A1 (2026-11-29): the original seed and frozen assignment were lost
before any participant data existed. A new seed and assignment are generated
prospectively with this algorithm, before baseline.

Rules (from the charter):
* 2 hue, 1 lightness and 1 chroma holdout, all from the MIDDLE stratum.
* Each holdout has one distinct matched-training region with the same axis,
  stratum and registered direction sign.
* Coordinate-distance criterion (the original wording was lost; this is the
  reconstruction): every pair must be at the minimum CIELAB Euclidean
  distance found between any two MIDDLE regions of that axis, i.e. nearest
  neighbours.
* Tie-break: all configurations that satisfy the rules are listed in a
  canonical (sorted) order and one is picked with a PRNG seeded from
  SHA-256(seed + ":assignment:v1"). Re-deriving from the stored seed must
  reproduce the stored assignment exactly.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import random

from ctrainer.protocol import Protocol

ALGORITHM = "assignment-v1"
HOLDOUTS_PER_AXIS = {"hue": 2, "lightness": 1, "chroma": 1}


def _dist(a, b) -> float:
    return math.dist(a, b)


def valid_configurations(protocol: Protocol, axis: str) -> list[tuple[tuple[str, str], ...]]:
    """All (holdout, training) pairings for one axis that satisfy the rules."""
    k = HOLDOUTS_PER_AXIS[axis]
    middle = sorted(
        rid for rid, r in protocol.raw["regions"].items() if r["axis"] == axis and r["stratum"] == "MIDDLE"
    )
    labs = {rid: protocol.region(rid).lab for rid in middle}
    d_min = min(_dist(labs[a], labs[b]) for a, b in itertools.combinations(middle, 2))
    configs = set()
    for holdouts in itertools.combinations(middle, k):
        rest = [r for r in middle if r not in holdouts]
        for trained in itertools.permutations(rest, k):
            pairs = tuple(sorted(zip(holdouts, trained)))
            if len({t for _, t in pairs}) != k:
                continue
            if all(math.isclose(_dist(labs[h], labs[t]), d_min, rel_tol=1e-9) for h, t in pairs):
                configs.add(pairs)
    return sorted(configs)


def derive(protocol: Protocol, seed: str) -> dict:
    digest = hashlib.sha256(f"{seed}:assignment:v1".encode()).digest()
    rng = random.Random(int.from_bytes(digest, "big"))
    pairs = []
    for axis in ("hue", "lightness", "chroma"):
        configs = valid_configurations(protocol, axis)
        if not configs:
            raise ValueError(f"no valid configuration for {axis}")
        for h, t in rng.choice(configs):
            pairs.append({"axis": axis, "holdout": h, "training": t})
    return {"algorithm": ALGORITHM, "pairs": pairs}


def canonical(assignment: dict) -> str:
    return json.dumps(assignment, sort_keys=True, separators=(",", ":"))


def sha(assignment: dict) -> str:
    return hashlib.sha256(canonical(assignment).encode()).hexdigest()

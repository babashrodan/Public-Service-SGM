"""Rotational kinematics for portfolios.

The research rotates 3-D points (`rotate_3d`) and scales distances by elapsed
time. Here a portfolio *is* a point that rotates:

* Allocation weights w (non-negative, sum 1) map to the unit vector v = sqrt(w).
  Every valid portfolio lies on the unit sphere, and every point on its
  positive part is a valid portfolio.
* The angle between two portfolios, theta = arccos(sum sqrt(w1*w2)), measures
  how far apart they are (it is the Bhattacharyya angle).
* Drift is theta between where you are and your target; angular velocity is how
  fast that drift is changing (radians per day).
* Rebalancing is a rotation along the great circle (slerp) toward the target,
  capped at a maximum angle per step. Each intermediate step is still a valid
  portfolio, and the cap stops a nervous model from whipsawing the fund.
"""
from __future__ import annotations

from typing import Dict, List, Sequence

import numpy as np


def rotate_3d(point: Sequence[float], angle_x: float, angle_y: float, angle_z: float) -> np.ndarray:
    """The research's rotation matrix (an X-Y-Z Euler rotation), unchanged."""
    cx, sx = np.cos(angle_x), np.sin(angle_x)
    cy, sy = np.cos(angle_y), np.sin(angle_y)
    cz, sz = np.cos(angle_z), np.sin(angle_z)
    m = np.array([
        [cy * cz, -cy * sz, sy],
        [cx * sz + cz * sx * sy, cx * cz - sx * sy * sz, -cy * sx],
        [sx * sz - cx * cz * sy, cz * sx + cx * sy * sz, cx * cy],
    ])
    return m @ np.asarray(point, dtype=float)


def _align(a: Dict[str, float], b: Dict[str, float]):
    keys = sorted(set(a) | set(b))
    wa = np.array([max(a.get(k, 0.0), 0.0) for k in keys])
    wb = np.array([max(b.get(k, 0.0), 0.0) for k in keys])
    wa = wa / wa.sum() if wa.sum() > 0 else wa
    wb = wb / wb.sum() if wb.sum() > 0 else wb
    return keys, wa, wb


def to_sphere(w: np.ndarray) -> np.ndarray:
    return np.sqrt(np.clip(w, 0, None))


def angle(a: Dict[str, float], b: Dict[str, float]) -> float:
    """Angle in radians between two allocations (0 = identical, pi/2 = no overlap)."""
    _, wa, wb = _align(a, b)
    return float(np.arccos(np.clip(np.dot(to_sphere(wa), to_sphere(wb)), -1.0, 1.0)))


def angular_velocity(history: List[Dict[str, float]], days: List[float]) -> float:
    """Average radians/day the allocation has rotated over the recorded history."""
    if len(history) < 2:
        return 0.0
    total = sum(angle(history[i], history[i + 1]) for i in range(len(history) - 1))
    span = days[-1] - days[0]
    return total / span if span > 0 else 0.0


def slerp(a: Dict[str, float], b: Dict[str, float], t: float) -> Dict[str, float]:
    keys, wa, wb = _align(a, b)
    va, vb = to_sphere(wa), to_sphere(wb)
    theta = np.arccos(np.clip(np.dot(va, vb), -1.0, 1.0))
    if theta < 1e-9:
        v = vb
    else:
        v = (np.sin((1 - t) * theta) * va + np.sin(t * theta) * vb) / np.sin(theta)
    w = v ** 2
    w = w / w.sum()
    return {k: float(x) for k, x in zip(keys, w)}


def rebalance_path(current: Dict[str, float], target: Dict[str, float],
                   max_step_rad: float = 0.08) -> List[Dict[str, float]]:
    """Intermediate allocations from current to target, each step at most max_step_rad."""
    theta = angle(current, target)
    if theta < 1e-9:
        return [dict(target)]
    n = max(1, int(np.ceil(theta / max_step_rad)))
    return [slerp(current, target, (i + 1) / n) for i in range(n)]


def next_step(current: Dict[str, float], target: Dict[str, float],
              max_step_rad: float = 0.08) -> Dict[str, float]:
    return rebalance_path(current, target, max_step_rad)[0]


def apply_regime(targets: Dict[str, float], exposure: float, cash_key: str = "CASH") -> Dict[str, float]:
    """Scale risk-asset targets by the regime's exposure; the rest goes to cash."""
    risk = {k: v * exposure for k, v in targets.items() if k != cash_key}
    out = dict(risk)
    out[cash_key] = max(0.0, 1.0 - sum(risk.values()))
    return out

"""Whether a box can be moved along a way past a mesh without touching it. Needs only numpy.

The way is a list of places, each the middle of the box and its tilt around y. Between two places both
change evenly. It is not sampled: for the pose in the middle of a stretch, the free space beside every
triangle is compared with the furthest the box can move towards it on the whole stretch. Triangles that
are out of reach are settled, for the others the stretch is cut in half. So nothing can hide between two
poses, however thin it is.

The free space is measured by the separating axis theorem. For a box and a triangle it is exact about
whether they touch. The distance it gives is never larger than the real one.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise

import numpy as np
from meshes import Mesh, Vector, X, Y, Z, rotation
from numpy.typing import NDArray

Place = tuple[float, float, float, float]  # middle x, y, z in mm, tilt around y in degrees, right-handed
CONTACT = 0.01  # mm by which each side of the box may reach into the mesh, so that it may lie on a shelf
PLENTY = 1.0  # mm; more free space than this is not measured
CLOSE = 0.02  # mm; the free space is not underestimated by more than this against the pose measured
WORK = 20_000_000  # triangles looked at, all poses together, before giving up; about half a minute
_POSE = 1_000  # what one pose costs besides its triangles, in triangles
_CHUNK = 50_000  # triangles looked at together, limits the memory to about 100 MB

Values = NDArray[np.float64]


class TooMuchWork(Exception):
    """The way could not be decided within the limit. That says nothing about whether it is free."""


@dataclass(frozen=True)
class Hit:
    stretch: int  # 0 is the way from the first to the second place
    place: Place
    depth: float  # mm the box reaches into the mesh there, along the shortest way out for one triangle


@dataclass(frozen=True)
class Way:
    air: list[float]  # for each stretch, at least this much room on all sides, in mm and up to PLENTY
    hit: Hit | None  # the first contact found; the stretches before it are free


def half_extent(size: Vector, tilt: float) -> Values:
    """Half the size of the box that stands straight around the tilted one."""
    return np.asarray(np.abs(rotation(Y, tilt)) @ (np.array(size) / 2))


def follow(mesh: Mesh, size: Vector, places: list[Place]) -> Way:
    """Move a box of this size through all places.

    No hit means that a box smaller by CONTACT on each side touches nothing anywhere on the way. A box
    that only touches the mesh, without reaching into it, is never reported as a hit. Whether the first
    place is outside the mesh is up to the caller.
    """
    air: list[float] = []
    work = 0
    for index, (start, end) in enumerate(pairwise(places)):
        first, move = np.array(start), np.array(end) - np.array(start)
        room = PLENTY
        waiting = [(0.0, 1.0, mesh)]
        while waiting:
            low, high, near = waiting.pop()
            work += len(near) + _POSE
            if work > WORK:
                raise TooMuchWork
            pose, half = first + move * (low + high) / 2, move * (high - low) / 2
            free, kept = _room(near, size, pose, half, room)
            deepest = float(free.min(initial=math.inf))
            if deepest < -CONTACT:
                x, y, z, tilt = pose.tolist()
                return Way(air, Hit(index, (x, y, z, tilt), -deepest))
            left = kept < room
            if not left.any():
                continue
            least = float(kept.min())
            if least >= -CONTACT and least >= deepest - CLOSE:
                room = least
                continue
            middle = (low + high) / 2
            waiting += [(middle, high, near[left]), (low, middle, near[left])]
        air.append(max(room, 0.0))
    return Way(air, None)


def _room(near: Mesh, size: Vector, pose: Values, half: Values, enough: float) -> tuple[Values, Values]:
    """For each triangle the free space at this pose, and what is left of it up to ``half`` a move away.

    The free space counts only where less than ``enough`` is left. Elsewhere it may be too small, but
    never by so much that it looks like a contact.
    """
    parts = [
        _chunk(near[start : start + _CHUNK], size, pose, half, enough)
        for start in range(0, len(near), _CHUNK)
    ]
    free, kept = zip(*parts, strict=True)
    return np.concatenate(free), np.concatenate(kept)


def _chunk(near: Mesh, size: Vector, pose: Values, half: Values, enough: float) -> tuple[Values, Values]:
    own = rotation(Y, float(pose[3])).T  # the three directions of the box, one in each row
    extent = np.array(size) / 2
    reach = math.hypot(extent[X], extent[Z]) * math.radians(abs(float(half[3])))  # of a corner, by tilting

    def along(triangles: Mesh, axes: Values) -> tuple[Values, Values]:
        """Free space along unit vectors, of shape (triangles or 1, axes, 3), and what a move leaves."""
        depth = np.einsum("tcx,tax->tac", triangles, np.broadcast_to(axes, (len(triangles), *axes.shape[1:])))
        width = np.abs(axes @ own.T) @ extent
        free = np.maximum(depth.min(axis=2) - width, -width - depth.max(axis=2))
        moved = np.abs(axes @ half[:3]) + reach * np.hypot(axes[..., X], axes[..., Z])
        return free, free - moved

    triangles = near - pose[:3]
    straight = np.concatenate([own, np.eye(3)[[X, Z]]])[None]
    by_axis = along(triangles, straight)
    free, kept = by_axis[0].max(axis=1), by_axis[1].max(axis=1)
    rest = np.flatnonzero(kept < enough)
    if len(rest):
        some = triangles[rest]
        sides = np.roll(some, -1, axis=1) - some
        axes = np.concatenate(
            [np.cross(sides[:, 0], sides[:, 1])[:, None], *(np.cross(sides, one) for one in own)], axis=1
        )
        length = np.linalg.norm(axes, axis=2, keepdims=True)
        # A side along an edge of the box, or a collapsed triangle, gives no direction. Take a known one.
        axes = np.where(length > 1e-9, axes / np.maximum(length, 1e-9), own[0])
        by_axis = along(some, axes)
        free[rest] = np.maximum(free[rest], by_axis[0].max(axis=1))
        kept[rest] = np.maximum(kept[rest], by_axis[1].max(axis=1))
    return np.asarray(free), np.asarray(kept)

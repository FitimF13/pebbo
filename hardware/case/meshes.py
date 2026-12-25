"""Closed triangle meshes: reading STL files and measuring them with rays. Needs only numpy.

A mesh is an array of shape (triangles, 3 corners, 3 coordinates) in millimetres. Parallel rays on a
grid enter and leave a closed solid; from the depths where they do, overlaps and gaps between two solids
follow directly. Along a ray the result is exact for the mesh. Between the rays, details smaller than the
grid can be missed, so every caller chooses the step.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

Mesh = NDArray[np.float64]
Vector = tuple[float, float, float]
X, Y, Z = 0, 1, 2
_ROW = 1 << 21  # rays are numbered row * _ROW + column
_SHIFT = np.array([0.4137, 0.2871])
_CHUNK = 2_000_000  # triangle and ray pairs looked at together, limits the memory to a few 100 MB


def read_stl(path: Path) -> Mesh:
    """The triangles of a binary STL file. Raises ValueError for anything else or a cut-off file."""
    data = path.read_bytes()
    if len(data) < 84 or len(data) != 84 + 50 * int.from_bytes(data[80:84], "little"):
        raise ValueError(f"{path.name} is not a complete binary STL file")
    record = np.dtype([("normal", "<f4", 3), ("corners", "<f4", (3, 3)), ("attribute", "<u2")])
    corners = np.frombuffer(data, dtype=record, offset=84)["corners"].astype(np.float64)
    if not len(corners) or not np.isfinite(corners).all():
        raise ValueError(f"{path.name} has no triangles or numbers that are not finite")
    return corners


def box(centre: Vector, size: Vector) -> Mesh:
    signs = np.array([[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], dtype=np.float64)
    faces = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1)]
    faces += [(2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]
    return np.asarray((signs * np.array(size) / 2 + np.array(centre))[np.array(faces)])


def cylinder(centre: Vector, radius: float, length: float, axis: int = 2, sides: int = 48) -> Mesh:
    angle = np.arange(sides) * 2 * math.pi / sides
    rim = np.zeros((2, sides, 3))
    rim[:, :, (axis + 1) % 3] = radius * np.cos(angle)
    rim[:, :, (axis + 2) % 3] = radius * np.sin(angle)
    rim[0, :, axis], rim[1, :, axis] = -length / 2, length / 2
    low, high = rim
    middle = np.zeros((2, sides, 3))
    middle[0, :, axis], middle[1, :, axis] = -length / 2, length / 2
    after_low, after_high = np.roll(low, -1, axis=0), np.roll(high, -1, axis=0)
    triangles = [(low, after_low, after_high), (low, after_high, high)]
    triangles += [(middle[0], after_low, low), (middle[1], high, after_high)]
    return np.asarray(np.concatenate([np.stack(corners, axis=1) for corners in triangles]) + np.array(centre))


def bounds(mesh: Mesh) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    return mesh.min(axis=(0, 1)), mesh.max(axis=(0, 1))


def mirrored_x(mesh: Mesh) -> Mesh:
    return np.asarray((mesh * np.array([-1.0, 1.0, 1.0]))[:, ::-1])


def turned(mesh: Mesh, matrix: NDArray[np.float64]) -> Mesh:
    return np.asarray(mesh @ matrix.T)


def rotation(axis: int, degrees: float) -> NDArray[np.float64]:
    """A right-handed rotation about x (0), y (1) or z (2)."""
    cos, sin = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    matrix = np.eye(3)
    a, b = (axis + 1) % 3, (axis + 2) % 3
    matrix[a, a] = matrix[b, b] = cos
    matrix[a, b], matrix[b, a] = -sin, sin
    return matrix


@dataclass(frozen=True)
class Surface:
    """How well a mesh describes solids. Corners count as the same point only if they are equal."""

    border: int  # edges that belong to one triangle only: the rim of a hole
    disordered: int  # edges of three or more triangles, or of two that face opposite ways
    collapsed: int  # triangles with zero area
    shells: list[Mesh]  # connected surfaces, the largest volume first
    volumes: list[float]  # signed volume of each shell in mm3; a closed void inside a solid is negative

    @property
    def closed(self) -> bool:
        return (
            self.border == 0
            and self.disordered == 0
            and sum(self.volumes) > 0
            and all(math.isfinite(v) and v != 0 for v in self.volumes)
        )

    @property
    def pieces(self) -> list[tuple[Mesh, float]]:
        """The shells that are solids of their own, without the walls of closed voids."""
        return [(shell, size) for shell, size in zip(self.shells, self.volumes, strict=True) if size > 0]

    @property
    def body(self) -> Mesh:
        """The largest piece with all voids, without the smaller pieces that hang loose."""
        voids = [shell for shell, size in zip(self.shells, self.volumes, strict=True) if size <= 0]
        return np.concatenate([*(shell for shell, _ in self.pieces[:1]), *voids])


def surface(mesh: Mesh) -> Surface:
    points, corner = np.unique(mesh.reshape(-1, 3), axis=0, return_inverse=True)
    faces = corner.reshape(-1, 3)
    normal = np.cross(mesh[:, 1] - mesh[:, 0], mesh[:, 2] - mesh[:, 0])
    solid = (normal != 0).any(axis=1)
    collapsed = int((~solid).sum())
    faces, mesh = faces[solid], mesh[solid]
    edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    low, high = edges.min(axis=1), edges.max(axis=1)
    edge, uses = np.unique(low * len(points) + high, return_inverse=True)
    count = np.bincount(uses, minlength=len(edge))
    balance = np.bincount(uses, weights=np.where(edges[:, 0] == low, 1, -1), minlength=len(edge))
    border = int((count == 1).sum())
    disordered = int(((count > 2) | ((count == 2) & (balance != 0))).sum())

    # Join the three edges of each face. A vertex shared by two shells cannot hold them together.
    face_edges = uses.reshape(3, -1).T
    label = np.arange(len(edge))
    while True:
        smaller = label.copy()
        lowest = label[face_edges].min(axis=1)
        for index in range(3):
            np.minimum.at(smaller, face_edges[:, index], lowest)
        smaller = smaller[smaller]
        if (smaller == label).all():
            break
        label = smaller
    of_face = label[face_edges[:, 0]]
    shells = [mesh[of_face == name] for name in np.unique(of_face)]
    volumes = [volume(shell) for shell in shells]
    order = sorted(range(len(shells)), key=lambda index: -abs(volumes[index]))
    return Surface(border, disordered, collapsed, [shells[i] for i in order], [volumes[i] for i in order])


def volume(mesh: Mesh) -> float:
    return float(np.einsum("ij,ij->", mesh[:, 0], np.cross(mesh[:, 1], mesh[:, 2])) / 6)


@dataclass(frozen=True)
class Crossings:
    """Where rays along one axis enter (+1) and leave (-1) a mesh, sorted by ray and depth."""

    ray: NDArray[np.int64]
    depth: NDArray[np.float64]
    turn: NDArray[np.float64]


def crossings(mesh: Mesh, axis: int, step: float, window: tuple[Mesh, Mesh] | None = None) -> Crossings:
    """Rays along ``axis`` on a grid, only those inside ``window`` (lowest and highest corner)."""
    u, v = (i for i in range(3) if i != axis)
    # The grid is shifted by an uneven amount, so that rays do not run exactly along edges.
    shift = _SHIFT * step
    flat = mesh[:, :, [u, v]]
    low, high = flat.min(axis=1), flat.max(axis=1)
    if window is not None:
        low = np.maximum(low, window[0][[u, v]])
        high = np.minimum(high, window[1][[u, v]])
    first = np.ceil((low - shift) / step).astype(np.int64)
    size = np.maximum(np.floor((high - shift) / step).astype(np.int64) - first + 1, 0)
    keep = (size > 0).all(axis=1)
    mesh, flat, first, size = mesh[keep], flat[keep], first[keep], size[keep]
    facing = _cross(flat[:, 1] - flat[:, 0], flat[:, 2] - flat[:, 0])
    facing = -facing if axis == Y else facing  # x and z are not a right-handed pair around y
    keep = np.abs(facing) > 1e-12
    flat, depths, first, size, facing = (
        flat[keep],
        mesh[keep][:, :, axis],
        first[keep],
        size[keep],
        facing[keep],
    )
    pairs = size[:, 0] * size[:, 1]
    total = np.cumsum(pairs)
    after, last = flat[:, [1, 2, 0]], flat[:, [2, 0, 1]]
    offset = after[:, :, 0] * last[:, :, 1] - after[:, :, 1] * last[:, :, 0]
    slope_x, slope_y = after[:, :, 1] - last[:, :, 1], last[:, :, 0] - after[:, :, 0]
    found: list[tuple[NDArray[np.int64], NDArray[np.float64], NDArray[np.float64]]] = []
    start = 0
    while start < len(pairs):
        done = total[start - 1] if start else 0
        end = max(start + 1, int(np.searchsorted(total, done + _CHUNK)))
        count = pairs[start:end]
        which = np.repeat(np.arange(start, end), count)
        index = np.arange(len(which)) - np.repeat(np.cumsum(count) - count, count)
        row = first[which, 0] + index % size[which, 0]
        column = first[which, 1] + index // size[which, 0]
        x, y = row * step + shift[0], column * step + shift[1]
        # For each side of the triangle: positive on one side of it, negative on the other. Two triangles
        # that share a side get exactly opposite numbers, so no ray slips through between them.
        a, b, c = (
            np.repeat(offset[start:end, side], count)
            + x * np.repeat(slope_x[start:end, side], count)
            + y * np.repeat(slope_y[start:end, side], count)
            for side in range(3)
        )
        hit = np.flatnonzero(((a >= 0) & (b >= 0) & (c >= 0)) | ((a <= 0) & (b <= 0) & (c <= 0)))
        weight, which = np.stack([a[hit], b[hit], c[hit]], axis=1), which[hit]
        depth = (weight * depths[which]).sum(axis=1) / weight.sum(axis=1)
        found.append((row[hit] * _ROW + column[hit], depth, -np.sign(facing[which])))
        start = end
    if not found:
        return Crossings(np.zeros(0, np.int64), np.zeros(0), np.zeros(0))
    ray, depth, turn = (np.concatenate(values) for values in zip(*found, strict=True))
    order = np.lexsort((-turn, depth, ray))
    return Crossings(ray[order], depth[order], turn[order])


def _cross(a: NDArray[np.float64], b: NDArray[np.float64]) -> NDArray[np.float64]:
    return np.asarray(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0])


Rays = tuple[Crossings, Crossings, Crossings]


def all_rays(mesh: Mesh, step: float) -> Rays:
    """The crossings along x, y and z, to be used for more than one question."""
    return (crossings(mesh, X, step), crossings(mesh, Y, step), crossings(mesh, Z, step))


def folded_rays(rays: Rays) -> int:
    """Rays that do not simply enter and leave: the surface cuts itself, faces inwards or is open."""
    wrong = 0
    for found in rays:
        inside = np.cumsum(found.turn)
        last = np.append(found.ray[1:] != found.ray[:-1], True)
        bad = (inside < 0) | (inside > 1) | (last & (inside != 0))
        wrong += len(np.unique(found.ray[bad]))
    return wrong


def shared_length(a: Rays, b: Rays) -> float:
    """The longest way that rays along one axis run through both solids together, summed up in mm."""
    longest = 0.0
    for first, second in zip(a, b, strict=True):
        ray, depth, turns = _merged(first, second)
        inside = np.cumsum(turns, axis=0)
        length = np.where(ray[1:] == ray[:-1], depth[1:] - depth[:-1], 0.0)
        longest = max(longest, float(length[(inside[:-1] > 0).all(axis=1)].sum()))
    return longest


@dataclass(frozen=True)
class Meeting:
    """How two solids lie next to each other."""

    overlap: float  # shared volume in mm3
    gap: float  # smallest free distance along x, y or z in mm, infinite if they never face each other
    where: Vector | None  # the place of the smallest gap


def meeting(
    a: Mesh, b: Mesh, step: float = 0.25, reach: float = 2.0, axes: tuple[int, ...] = (X, Y, Z)
) -> Meeting:
    """Overlap and smallest gap of two closed solids, looking at gaps of up to ``reach``.

    The gap is measured along the axes. On a surface that is tilted against all of them the shortest
    distance is smaller, by a factor of 0.58 at worst. Turn the meshes first to measure along a fit, and
    choose the ``axes`` across it, so that another pair of faces cannot stand in for it.
    """
    (a_low, a_high), (b_low, b_high) = bounds(a), bounds(b)
    window = (np.maximum(a_low, b_low) - reach, np.minimum(a_high, b_high) + reach)
    if (window[0] >= window[1]).any():
        return Meeting(0.0, math.inf, None)
    overlap, gap, where = 0.0, math.inf, None
    for axis in axes:
        first, second = crossings(a, axis, step, window), crossings(b, axis, step, window)
        ray, depth, turns = _merged(first, second)
        if len(ray) < 2:
            continue
        inside = np.cumsum(turns, axis=0)
        length = np.where(ray[1:] == ray[:-1], depth[1:] - depth[:-1], 0.0)
        overlap = max(overlap, float(length[(inside[:-1] > 0).all(axis=1)].sum()) * step**2)
        left, entered = turns[:-1] < 0, turns[1:] > 0
        facing = (left[:, 0] & entered[:, 1]) | (left[:, 1] & entered[:, 0])
        free = facing & (ray[1:] == ray[:-1]) & (inside[:-1] == 0).all(axis=1)
        if free.any():
            index = int(np.where(free, length, math.inf).argmin())
            if length[index] < gap:
                gap = float(length[index])
                where = _place(int(ray[index]), float(depth[index]), axis, step)
    return Meeting(overlap, gap, where)


def sides(
    a: Mesh, b: Mesh, axis: int, step: float, reach: float, within: tuple[Mesh, Mesh] | None = None
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """The free distances from ``a`` to ``b`` along an axis, one for each ray, below ``a`` and above it.

    ``within`` (lowest and highest corner) limits them to one place, such as one of two pins.
    """
    (a_low, a_high), (b_low, b_high) = bounds(a), bounds(b)
    window = (np.maximum(a_low, b_low) - reach, np.minimum(a_high, b_high) + reach)
    ray, depth, turns = _merged(crossings(a, axis, step, window), crossings(b, axis, step, window))
    inside, length = np.cumsum(turns, axis=0), depth[1:] - depth[:-1]
    same = ray[1:] == ray[:-1]
    if np.any(same & (inside[:-1] > 0).all(axis=1) & (length > 1e-9)):
        raise ValueError("the two parts overlap on the clearance grid")
    empty = same & (inside[:-1] == 0).all(axis=1) & (length <= reach)
    if within is not None:
        place = np.insert(ray_places(ray[:-1], step), axis, depth[:-1], axis=1)
        empty &= ((place >= within[0]) & (place <= within[1])).all(axis=1)
    left, entered = turns[:-1] < 0, turns[1:] > 0
    return length[empty & left[:, 1] & entered[:, 0]], length[empty & left[:, 0] & entered[:, 1]]


def _merged(a: Crossings, b: Crossings) -> tuple[NDArray[np.int64], NDArray[np.float64], NDArray[np.float64]]:
    ray, depth = np.concatenate([a.ray, b.ray]), np.concatenate([a.depth, b.depth])
    turns = np.zeros((len(ray), 2))
    turns[: len(a.ray), 0], turns[len(a.ray) :, 1] = a.turn, b.turn
    # Faces that touch: leave the one solid before entering the other. Rounding in 32 bits is ignored.
    order = np.lexsort((turns.sum(axis=1), np.round(depth, 4), ray))
    return ray[order], depth[order], turns[order]


def ray_places(rays: NDArray[np.int64], step: float) -> NDArray[np.float64]:
    """The two coordinates across the axis for rays from ``crossings``, to within one step."""
    row = (rays + _ROW // 2) // _ROW
    return np.stack([row, rays - row * _ROW], axis=1) * step


def material_ends(
    mesh: Mesh, axis: int, step: float, window: tuple[Mesh, Mesh]
) -> tuple[NDArray[np.int64], NDArray[np.float64]]:
    """Ray and end depth of each interval of material, clipped to the measurement window."""
    low, high = window[0][axis], window[1][axis]
    if high <= low:
        raise ValueError("the passage has no depth")
    found = crossings(mesh, axis, step, window)
    same = found.ray[:-1] == found.ray[1:]
    inside = np.cumsum(found.turn)
    if len(inside) and np.any(inside[np.append(~same, True)]):
        raise ValueError("a ray does not leave the solid")
    ends = np.minimum(found.depth[1:], high)
    length = ends - np.maximum(found.depth[:-1], low)
    # A cut ending exactly on the surface can leave two coincident crossings in synthetic solids.
    material = same & (inside[:-1] != 0) & (length > 1e-9)
    return found.ray[:-1][material], ends[material]


def blocked_rays(mesh: Mesh, axis: int, step: float, window: tuple[Mesh, Mesh]) -> NDArray[np.int64]:
    """Rays that cross material anywhere in the window, including solids spanning both ends."""
    return np.unique(material_ends(mesh, axis, step, window)[0])


def blocked_places(mesh: Mesh, axis: int, step: float, window: tuple[Mesh, Mesh]) -> Mesh:
    """Coordinates across the passage of the blocked rays, including the grid offset."""
    return np.asarray(ray_places(blocked_rays(mesh, axis, step, window), step) + _SHIFT * step)


def _place(ray: int, depth: float, axis: int, step: float) -> Vector:
    row = (ray + _ROW // 2) // _ROW
    place = [row * step, (ray - row * _ROW) * step]
    place.insert(axis, depth)
    return (round(place[0], 1), round(place[1], 1), round(place[2], 1))


def obstruction(moving: Mesh, fixed: Mesh, axis: int, sign: int, step: float = 0.5) -> float:
    """Area in mm2 of ``fixed`` that is in the way when ``moving`` leaves straight along an axis."""
    (a_low, a_high), (b_low, b_high) = bounds(moving), bounds(fixed)
    window = (np.maximum(a_low, b_low), np.minimum(a_high, b_high))
    ahead, start = crossings(fixed, axis, step, window), crossings(moving, axis, step, window)
    if not len(ahead.ray) or not len(start.ray):
        return 0.0
    rays = np.intersect1d(ahead.ray, start.ray)
    furthest = np.full(len(rays), -math.inf)
    nearest = np.full(len(rays), math.inf)
    known = np.isin(ahead.ray, rays)
    np.maximum.at(furthest, np.searchsorted(rays, ahead.ray[known]), sign * ahead.depth[known])
    known = np.isin(start.ray, rays)
    np.minimum.at(nearest, np.searchsorted(rays, start.ray[known]), sign * start.depth[known])
    return float((furthest > nearest + 0.01).sum()) * step**2


def hits(mesh: Mesh, point: Vector, axis: int) -> list[float]:
    """The depths where one line along ``axis`` through ``point`` crosses the surface."""
    u, v = (i for i in range(3) if i != axis)
    # A hair off the point, so that the line does not run along an edge of a symmetric part.
    at = np.array([point[u] + 0.0137, point[v] + 0.0071])
    flat = mesh[:, :, [u, v]] - at
    a, b, c = flat[:, 0], flat[:, 1], flat[:, 2]
    weight = np.stack([_cross(b, c), _cross(c, a), _cross(a, b)], axis=1)
    hit = ((weight > 0).all(axis=1)) | ((weight < 0).all(axis=1))
    weight = weight[hit]
    depth = (weight * mesh[hit][:, :, axis]).sum(axis=1) / weight.sum(axis=1)
    return [float(value) for value in np.sort(depth)]


def free_span(mesh: Mesh, point: Vector, axis: int) -> tuple[float, float]:
    """How far the free space around ``point`` reaches along ``axis``, up to the next surface."""
    depths = hits(mesh, point, axis)
    below = [depth for depth in depths if depth < point[axis]]
    above = [depth for depth in depths if depth >= point[axis]]
    return (below[-1] if below else -math.inf, above[0] if above else math.inf)


def bore_depth(mesh: Mesh, start: Vector, axis: int, sign: int, widest: float, step: float = 0.1) -> float:
    """How far a hole goes on from ``start``, as long as its wall is all around and it stays narrow."""
    across = [other for other in range(3) if other != axis]
    near = np.ones(len(mesh), dtype=bool)
    for other in across:
        near &= mesh[:, :, other].min(axis=1) < start[other] + widest
        near &= mesh[:, :, other].max(axis=1) > start[other] - widest
    mesh = mesh[near]
    ends = free_span(mesh, start, axis)
    end = min(60.0, abs(ends[1 if sign > 0 else 0] - start[axis]))
    depth = 0.0
    while depth < end:
        at = list(start)
        at[axis] += sign * (depth + min(step, end - depth) / 2)
        spans = [free_span(mesh, (at[0], at[1], at[2]), other) for other in across]
        if any(high - low > widest for low, high in spans):
            return depth
        depth += step
    return end

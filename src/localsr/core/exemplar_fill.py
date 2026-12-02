"""Exemplar fill: complete a hole with patches copied from the rest of the picture.

This is the published method of Wexler, Shechtman and Irani ("Space-Time Completion of Video",
IEEE TPAMI 29(3), 2007), restricted to one picture, with the nearest-neighbour search of Barnes,
Shechtman, Finkelstein and Goldman ("PatchMatch", ACM SIGGRAPH 2009). It is written here from
those papers in NumPy and OpenCV; no code of another implementation is used.

- The picture and its hole are reduced by halves until the hole is a few patches across. On the
  smallest level the hole starts from OpenCV's Telea fill.
- Each level alternates two steps. Search: for every patch that touches the hole, find the most
  similar patch that lies wholly in the known part of the picture (PatchMatch: start from the
  coarser level's answer, take a neighbour's match shifted by one pixel when it is closer, and
  try random matches in shrinking circles). Vote: every hole pixel becomes the weighted mean of
  the pixels that the matches of all patches covering it put there; a close match weighs more,
  and so does a patch near the known edge (Wexler's confidence, ``CONFIDENCE ** -distance``).
- The matches are carried to the next finer level (twice the offset), where the vote first
  builds the finer picture and then the two steps run again.

Only hole pixels change. Patches are 7 x 7 pixels; the search compares 16 of their pixels (every
other row and column), the vote uses all 49.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

RADIUS = 3  # 7 x 7 patches
# The pixels of a patch the search compares: every other row and column, 16 of the 49.
SEARCH_OFFSETS = (-3, -1, 1, 3)
# Wexler's confidence of a hole pixel, CONFIDENCE ** -(its distance to the known pixels).
CONFIDENCE = 1.3
# The smallest level: the hole is about this many pixels thick at most, or the picture this small.
COARSE_HOLE = 6.0
COARSE_SIDE = 48
# Search-and-vote rounds and PatchMatch iterations per round, on the coarsest level and on the
# others (the finer levels start from good matches).
COARSE_ROUNDS = 8
FINE_ROUNDS = 3
FINEST_ROUNDS = 2
SEARCH_ITERATIONS = 3
FINE_SEARCH_ITERATIONS = 2
# The coarsest level's first fill compares each edge pixel with at most this many known patches,
# this many edge pixels at a time.
INITIAL_SOURCES = 20000
INITIAL_BATCH = 256
# Each vote takes, per hole pixel, the pixel of the covering patch with the largest weight
# instead of the weighted mean of all of them: the mean smooths the photo's grain away. On a sky
# with sensor noise (cc0_15, 512 px window) the fill kept 78 % of the known part's fine
# detail (high-pass standard deviation) with "best", 69 % with "best_final" (only the last vote)
# and 64 % with "mean".
VOTE = "best"
# The weight of the gradient features in the search (_features).
TEXTURE_WEIGHT = 1.0
# Random search radius on the finer levels, as a fraction of the picture's longer side.
FINE_SEARCH_RADIUS = 0.08


@dataclass(frozen=True, slots=True)
class _Level:
    picture: np.ndarray  # float32, height x width x channels
    hole: np.ndarray  # bool


def _reduce(level: _Level) -> _Level:
    import cv2

    height, width = level.hole.shape
    size = (max(1, width // 2), max(1, height // 2))
    picture = cv2.resize(level.picture, size, interpolation=cv2.INTER_AREA)
    if picture.ndim == 2:
        picture = picture[..., None]
    # A coarse pixel is in the hole when any of its fine pixels is.
    hole = cv2.resize(level.hole.astype(np.float32), size, interpolation=cv2.INTER_AREA) > 0
    return _Level(picture.astype(np.float32), hole)


def hole_thickness(hole: np.ndarray) -> float:
    """Twice the largest distance from a hole pixel to the known pixels: how far a fill has to
    reach into the hole."""
    import cv2

    if not hole.any():
        return 0.0
    padded = np.pad(hole.astype(np.uint8), 1, constant_values=0)
    distance = cv2.distanceTransform(padded, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    return 2.0 * float(distance.max())


def _pyramid(picture: np.ndarray, hole: np.ndarray) -> list[_Level]:
    levels = [_Level(picture.astype(np.float32), hole.copy())]
    while True:
        last = levels[-1]
        height, width = last.hole.shape
        if min(height, width) // 2 < COARSE_SIDE or hole_thickness(last.hole) <= COARSE_HOLE:
            break
        reduced = _reduce(last)
        if not reduced.hole.any() or reduced.hole.all():
            break
        levels.append(reduced)
    return levels


def _sources(hole: np.ndarray) -> np.ndarray:
    """Centres of the patches that lie wholly inside the picture and outside the hole."""
    import cv2

    height, width = hole.shape
    size = 2 * RADIUS + 1
    near = cv2.dilate(hole.astype(np.uint8), np.ones((size, size), np.uint8)) > 0
    valid = ~near
    valid[:RADIUS] = False
    valid[height - RADIUS :] = False
    valid[:, :RADIUS] = False
    valid[:, width - RADIUS :] = False
    return valid


def _targets(hole: np.ndarray) -> np.ndarray:
    """Centres of the patches that touch the hole."""
    import cv2

    size = 2 * RADIUS + 1
    return cv2.dilate(hole.astype(np.uint8), np.ones((size, size), np.uint8)) > 0


def _features(picture: np.ndarray) -> np.ndarray:
    """What the search compares: the colours and, weighted by TEXTURE_WEIGHT, the mean size of
    the horizontal and vertical gradients around each pixel (Newson et al., "Video Inpainting
    of Complex Scenes", SIAM J. Imaging Sciences 7(4), 2014). Without them a smooth estimate
    matches smooth patches best and the fill drifts towards flat areas."""
    import cv2

    if TEXTURE_WEIGHT <= 0:
        return picture
    grey = picture.mean(axis=2).astype(np.float32)
    size = (2 * RADIUS + 1, 2 * RADIUS + 1)
    gx = cv2.blur(np.abs(cv2.Sobel(grey, cv2.CV_32F, 1, 0, ksize=1)), size)
    gy = cv2.blur(np.abs(cv2.Sobel(grey, cv2.CV_32F, 0, 1, ksize=1)), size)
    return np.concatenate(
        [picture, TEXTURE_WEIGHT * gx[..., None], TEXTURE_WEIGHT * gy[..., None]], axis=2
    ).astype(np.float32)


class _Search:
    """Patch distances on the padded features of one level, flattened for gathering."""

    def __init__(self, picture: np.ndarray) -> None:
        import cv2

        picture = _features(picture)
        self.height, self.width = picture.shape[:2]
        padded = cv2.copyMakeBorder(picture, RADIUS, RADIUS, RADIUS, RADIUS, cv2.BORDER_REFLECT_101)
        if padded.ndim == 2:
            padded = padded[..., None]
        self.stride = self.width + 2 * RADIUS
        self.flat = np.ascontiguousarray(padded.reshape(-1, padded.shape[-1]))

    def index(self, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        return (ys + RADIUS) * self.stride + (xs + RADIUS)

    def distance(self, targets: np.ndarray, sources: np.ndarray) -> np.ndarray:
        """Sum of squared differences of the search pixels of the patches at the flat padded
        indices ``targets`` and ``sources``."""
        total = np.zeros(len(targets), dtype=np.float32)
        for dy in SEARCH_OFFSETS:
            for dx in SEARCH_OFFSETS:
                offset = dy * self.stride + dx
                difference = self.flat[targets + offset] - self.flat[sources + offset]
                total += np.einsum("ij,ij->i", difference, difference)
        return total


def _random_sources(valid_ys, valid_xs, count, rng):
    pick = rng.integers(0, len(valid_ys), size=count)
    return valid_ys[pick].copy(), valid_xs[pick].copy()


def _lines(keys: np.ndarray) -> list[np.ndarray]:
    """The positions of ``keys`` grouped by value, in increasing order of the value."""
    order = np.argsort(keys, kind="stable")
    sorted_keys = keys[order]
    cuts = np.flatnonzero(np.diff(sorted_keys)) + 1
    return np.split(order, cuts)


def _patchmatch(
    search: _Search,
    ty: np.ndarray,
    tx: np.ndarray,
    sy: np.ndarray,
    sx: np.ndarray,
    valid: np.ndarray,
    iterations: int,
    radius: int,
    rng: np.random.Generator,
    check_cancelled: Callable[[], None],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Improve the matches (sy, sx) of the target patches (ty, tx); returns them and their
    distances.

    Propagation sweeps the targets row by row and column by column, each line at once, so a
    good match travels the whole hole in one sweep as in PatchMatch's scan order: the even
    iterations go down and right (a target tries the match of the target above or to its
    left, shifted by one pixel), the odd ones up and left. A random search in circles that
    halve from ``radius`` follows each iteration.
    """
    height, width = valid.shape
    owner = np.full((height, width), -1, dtype=np.int64)
    owner[ty, tx] = np.arange(len(ty))
    target_index = search.index(ty, tx)
    best = search.distance(target_index, search.index(sy, sx))
    rows, columns = _lines(ty), _lines(tx)

    def improve(members: np.ndarray, dy: int, dx: int) -> None:
        ny, nx = ty[members] - dy, tx[members] - dx
        inside = (ny >= 0) & (ny < height) & (nx >= 0) & (nx < width)
        neighbour = np.full(len(members), -1, dtype=np.int64)
        neighbour[inside] = owner[ny[inside], nx[inside]]
        has = neighbour >= 0
        if not has.any():
            return
        members, neighbour = members[has], neighbour[has]
        cy, cx = sy[neighbour] + dy, sx[neighbour] + dx
        ok = (cy >= 0) & (cy < height) & (cx >= 0) & (cx < width)
        ok[ok] = valid[cy[ok], cx[ok]]
        if not ok.any():
            return
        members, cy, cx = members[ok], cy[ok], cx[ok]
        candidate = search.distance(target_index[members], search.index(cy, cx))
        better = candidate < best[members]
        chosen = members[better]
        sy[chosen], sx[chosen], best[chosen] = cy[better], cx[better], candidate[better]

    for iteration in range(iterations):
        check_cancelled()
        forward = iteration % 2 == 0
        step = 1 if forward else -1
        for line_index, line in enumerate(rows if forward else rows[::-1]):
            if line_index % 16 == 15:
                check_cancelled()
            improve(line, step, 0)
        for line_index, line in enumerate(columns if forward else columns[::-1]):
            if line_index % 16 == 15:
                check_cancelled()
            improve(line, 0, step)
        reach = radius
        while reach >= 1:
            check_cancelled()
            cy = np.clip(sy + rng.integers(-reach, reach + 1, size=len(sy)), 0, height - 1)
            cx = np.clip(sx + rng.integers(-reach, reach + 1, size=len(sx)), 0, width - 1)
            members = np.flatnonzero(valid[cy, cx])
            if len(members):
                candidate = search.distance(
                    target_index[members], search.index(cy[members], cx[members])
                )
                better = candidate < best[members]
                chosen = members[better]
                sy[chosen], sx[chosen] = cy[chosen], cx[chosen]
                best[chosen] = candidate[better]
            reach //= 2
    return sy, sx, best


def _confidence(hole: np.ndarray) -> np.ndarray:
    import cv2

    distance = cv2.distanceTransform(hole.astype(np.uint8), cv2.DIST_L2, 3)
    return np.power(CONFIDENCE, -distance).astype(np.float32)


def _vote(
    picture: np.ndarray,
    hole: np.ndarray,
    ty: np.ndarray,
    tx: np.ndarray,
    sy: np.ndarray,
    sx: np.ndarray,
    weights: np.ndarray,
    best: bool = False,
    check_cancelled: Callable[[], None] = lambda: None,
) -> np.ndarray:
    """Every hole pixel as the weighted mean of what the matched patches put there, or with
    ``best`` what the patch of the largest weight puts there."""
    height, width, channels = picture.shape
    if best:
        top = np.full(height * width, -1.0, dtype=np.float64)
        out = picture.copy()
        flat_out = out.reshape(-1, channels)
        flat_in = picture.reshape(-1, channels)
        for dy in range(-RADIUS, RADIUS + 1):
            check_cancelled()
            for dx in range(-RADIUS, RADIUS + 1):
                py, px = ty + dy, tx + dx
                inside = (py >= 0) & (py < height) & (px >= 0) & (px < width)
                inside[inside] = hole[py[inside], px[inside]]
                where = py[inside] * width + px[inside]
                weight = weights[inside]
                better = weight > top[where]
                where = where[better]
                top[where] = weight[better]
                source = (sy[inside][better] + dy) * width + (sx[inside][better] + dx)
                flat_out[where] = flat_in[source]
        return out
    sums = np.zeros((height * width, channels), dtype=np.float64)
    totals = np.zeros(height * width, dtype=np.float64)
    flat = picture.reshape(-1, channels)
    for dy in range(-RADIUS, RADIUS + 1):
        check_cancelled()
        for dx in range(-RADIUS, RADIUS + 1):
            py, px = ty + dy, tx + dx
            inside = (py >= 0) & (py < height) & (px >= 0) & (px < width)
            inside[inside] = hole[py[inside], px[inside]]
            if not inside.any():
                continue
            where = py[inside] * width + px[inside]
            values = flat[(sy[inside] + dy) * width + (sx[inside] + dx)]
            weight = weights[inside]
            totals += np.bincount(where, weights=weight, minlength=height * width)
            for channel in range(channels):
                sums[:, channel] += np.bincount(
                    where, weights=weight * values[:, channel], minlength=height * width
                )
    out = picture.copy()
    filled = hole.reshape(-1) & (totals > 0)
    out.reshape(-1, channels)[filled] = (sums[filled] / totals[filled, None]).astype(np.float32)
    return out


def _weights(distances: np.ndarray, confidence: np.ndarray, ty, tx) -> np.ndarray:
    scale = float(np.percentile(distances, 75)) if len(distances) else 1.0
    scale = max(scale, 1e-6)
    return np.exp(-distances / (2.0 * scale)) * confidence[ty, tx]


def _patch_vectors(padded: np.ndarray, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
    """The 7 x 7 patches around (ys, xs) of a picture padded by RADIUS, one row each."""
    size = 2 * RADIUS + 1
    rows = [padded[ys + dy, xs + dx] for dy in range(size) for dx in range(size)]
    return np.stack(rows, axis=1).reshape(len(ys), -1)


def _initial_fill(
    level: _Level, rng: np.random.Generator, check_cancelled: Callable[[], None]
) -> np.ndarray:
    """The coarsest level filled from its edge inwards, one ring of hole pixels at a time
    (Criminisi, Pérez and Toyama's onion-peel order): each pixel of a ring takes the centre of
    the known patch closest to its own known pixels, searched over every known patch."""
    import cv2

    picture = level.picture.astype(np.float32)
    known = ~level.hole
    height, width, channels = picture.shape
    valid_ys, valid_xs = np.nonzero(_sources(level.hole))
    if not len(valid_ys):
        mask = level.hole.astype(np.uint8) * 255
        out = np.empty_like(picture)
        for channel in range(channels):
            plane = np.rint(np.clip(picture[..., channel], 0.0, 1.0) * 65535).astype(np.uint16)
            out[..., channel] = cv2.inpaint(plane, mask, 3, cv2.INPAINT_TELEA) / 65535.0
        return out
    if len(valid_ys) > INITIAL_SOURCES:
        keep = np.sort(rng.choice(len(valid_ys), INITIAL_SOURCES, replace=False))
        valid_ys, valid_xs = valid_ys[keep], valid_xs[keep]
    padded_sources = np.pad(picture, ((RADIUS, RADIUS), (RADIUS, RADIUS), (0, 0)), mode="edge")
    sources = _patch_vectors(padded_sources, valid_ys, valid_xs)
    sources_squared = (sources * sources).T
    out = picture.copy()
    cross = np.ones((3, 3), np.uint8)
    while not known.all():
        ring = level.hole & ~known & (cv2.dilate(known.astype(np.uint8), cross) > 0)
        if not ring.any():
            break
        ring_ys, ring_xs = np.nonzero(ring)
        padded = np.pad(out, ((RADIUS, RADIUS), (RADIUS, RADIUS), (0, 0)), mode="edge")
        padded_known = np.pad(known, RADIUS, mode="constant", constant_values=False)[..., None]
        for start in range(0, len(ring_ys), INITIAL_BATCH):
            check_cancelled()
            ys = ring_ys[start : start + INITIAL_BATCH]
            xs = ring_xs[start : start + INITIAL_BATCH]
            patches = _patch_vectors(padded, ys, xs)
            weights = np.repeat(
                _patch_vectors(padded_known.astype(np.float32), ys, xs), channels, axis=1
            )
            # The sum over known pixels of (t - s)^2: sum(w t^2) - 2 (w t) . s + w . s^2.
            distance = (
                (weights * patches * patches).sum(axis=1, keepdims=True)
                - 2.0 * (weights * patches) @ sources.T
                + weights @ sources_squared
            )
            best = np.argmin(distance, axis=1)
            out[ys, xs] = picture[valid_ys[best], valid_xs[best]]
        known[ring_ys, ring_xs] = True
    return out


def exemplar_fill(
    picture: np.ndarray,
    hole: np.ndarray,
    *,
    seed: int = 0,
    start: np.ndarray | None = None,
    check_cancelled: Callable[[], None] = lambda: None,
) -> np.ndarray:
    """``picture`` (float 0..1, height x width x channels) with ``hole`` (bool) filled from the
    rest of it; pixels outside the hole are returned unchanged.

    ``start``, a first guess of the whole picture (the picture of a model's fill), replaces the
    coarse-to-fine build-up: the matches are searched on it at full size only, so the fill keeps
    its layout and takes the picture's own texture.
    """
    if picture.ndim != 3:
        raise ValueError("The picture must be height x width x channels.")
    hole = hole.astype(bool)
    if not hole.any():
        return picture.copy()
    if hole.all():
        raise ValueError("Classic fill needs some unmasked pixels in the window.")
    rng = np.random.default_rng(seed)
    if start is not None:
        levels = [_Level(np.where(hole[..., None], start, picture).astype(np.float32), hole)]
        estimate = levels[0].picture
    else:
        levels = _pyramid(picture, hole)
        estimate = _initial_fill(levels[-1], rng, check_cancelled)
    matches: tuple[np.ndarray, np.ndarray] | None = None
    for depth in range(len(levels) - 1, -1, -1):
        check_cancelled()
        level = levels[depth]
        height, width = level.hole.shape
        if estimate.shape[:2] != (height, width):
            import cv2

            estimate = cv2.resize(estimate, (width, height), interpolation=cv2.INTER_LINEAR)
            if estimate.ndim == 2:
                estimate = estimate[..., None]
        estimate = np.where(level.hole[..., None], estimate, level.picture).astype(np.float32)
        valid = _sources(level.hole)
        valid_ys, valid_xs = np.nonzero(valid)
        if not len(valid_ys):
            # Nothing known to copy from: the Telea fill (or the given start) stands.
            estimate = np.where(level.hole[..., None], estimate, level.picture)
            continue
        ty, tx = np.nonzero(_targets(level.hole))
        if matches is None:
            sy, sx = _random_sources(valid_ys, valid_xs, len(ty), rng)
            coarse = depth == len(levels) - 1 and start is None
        else:
            # The coarser level's matches, twice the offset, where they are still valid.
            coarse_owner, coarse_sy, coarse_sx = matches
            parent = coarse_owner[
                np.minimum(ty // 2, coarse_owner.shape[0] - 1),
                np.minimum(tx // 2, coarse_owner.shape[1] - 1),
            ]
            has = parent >= 0
            sy = np.where(has, 2 * coarse_sy[np.maximum(parent, 0)] + ty % 2, 0)
            sx = np.where(has, 2 * coarse_sx[np.maximum(parent, 0)] + tx % 2, 0)
            sy, sx = np.clip(sy, 0, height - 1), np.clip(sx, 0, width - 1)
            bad = ~(has & valid[sy, sx])
            if bad.any():
                sy[bad], sx[bad] = _random_sources(valid_ys, valid_xs, int(bad.sum()), rng)
            coarse = False
            # The finer picture: known pixels, the coarser estimate enlarged in the hole, then
            # one vote with the carried matches.
            import cv2

            enlarged = cv2.resize(estimate, (width, height), interpolation=cv2.INTER_LINEAR)
            if enlarged.ndim == 2:
                enlarged = enlarged[..., None]
            estimate = np.where(level.hole[..., None], enlarged, level.picture).astype(np.float32)
            search = _Search(estimate)
            distances = search.distance(search.index(ty, tx), search.index(sy, sx))
            confidence = _confidence(level.hole)
            estimate = _vote(
                estimate,
                level.hole,
                ty,
                tx,
                sy,
                sx,
                _weights(distances, confidence, ty, tx),
                check_cancelled=check_cancelled,
            )
        if depth == len(levels) - 1 and matches is None:
            estimate = np.where(level.hole[..., None], estimate, level.picture).astype(np.float32)
        if coarse:
            rounds, iterations, radius = COARSE_ROUNDS, SEARCH_ITERATIONS, max(height, width)
        else:
            rounds = FINEST_ROUNDS if depth == 0 else FINE_ROUNDS
            iterations = FINE_SEARCH_ITERATIONS
            radius = max(4, int(FINE_SEARCH_RADIUS * max(height, width)))
            if start is not None:
                rounds, iterations, radius = FINE_ROUNDS, SEARCH_ITERATIONS, max(height, width)
        confidence = _confidence(level.hole)
        if rounds == 0:
            # The matches of the estimate as it stands, for the next level to start from.
            sy, sx, _distances = _patchmatch(
                _Search(estimate), ty, tx, sy, sx, valid, iterations, radius, rng, check_cancelled
            )
        for _ in range(rounds):
            search = _Search(estimate)
            sy, sx, distances = _patchmatch(
                search, ty, tx, sy, sx, valid, iterations, radius, rng, check_cancelled
            )
            estimate = _vote(
                estimate,
                level.hole,
                ty,
                tx,
                sy,
                sx,
                _weights(distances, confidence, ty, tx),
                best=VOTE == "best" or (VOTE == "best_final" and _ == rounds - 1 and depth == 0),
                check_cancelled=check_cancelled,
            )
        owner = np.full((height, width), -1, dtype=np.int64)
        owner[ty, tx] = np.arange(len(ty))
        matches = (owner, sy, sx)
    return np.where(hole[..., None], estimate, picture).astype(picture.dtype, copy=False)

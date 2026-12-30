"""The few functions of OpenCV that pdf2docx calls, in place of the whole library: that one took 90 MB of the 215 MB that the app
unpacks at every start. tools/file_converter_engine.py puts this module in its place.

The results are the same, only a picture that is turned by an odd angle can differ by a shade.
"""

from __future__ import annotations

import io
import math

from PIL import Image

from tools.later import load

np = load("numpy")  # before pdf2docx loads it in its own way

COLOR_BGR2GRAY = THRESH_BINARY_INV = IMREAD_COLOR = RETR_TREE = CHAIN_APPROX_SIMPLE = 0  # pdf2docx uses no others


def imdecode(data: np.ndarray, _mode: int) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(data.tobytes())).convert("RGB"))[:, :, ::-1]


def imencode(_kind: str, picture: np.ndarray) -> tuple[bool, np.ndarray]:
    box = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(picture[:, :, ::-1])).save(box, "PNG")
    return True, np.frombuffer(box.getvalue(), np.uint8)


def cvtColor(picture: np.ndarray, _way: int) -> np.ndarray:
    blue, green, red = (picture[:, :, i].astype(np.int32) for i in range(3))
    return ((blue * 3735 + green * 19235 + red * 9798 + 16384) >> 15).astype(np.uint8)


def threshold(picture: np.ndarray, limit: float, high: int, _way: int) -> tuple[float, np.ndarray]:
    return limit, np.where(picture > limit, 0, high).astype(np.uint8)


def getRotationMatrix2D(centre: tuple[float, float], degrees: float, scale: float) -> np.ndarray:
    a, b = scale * math.cos(math.radians(degrees)), scale * math.sin(math.radians(degrees))
    x, y = centre
    return np.array([[a, b, (1 - a) * x - b * y], [-b, a, b * x + (1 - a) * y]])


def warpAffine(picture: np.ndarray, matrix: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    (a, b, c), (d, e, f) = np.linalg.inv(np.vstack([matrix, [0, 0, 1]]))[:2]  # from where each point of the new picture comes
    centred = (a, b, c + 0.5 - (a + b) / 2, d, e, f + 0.5 - (d + e) / 2)  # Pillow counts from the corner of a pixel, OpenCV from its middle
    image = Image.fromarray(np.ascontiguousarray(picture))
    return np.asarray(image.transform(size, Image.Transform.AFFINE, centred, Image.Resampling.BILINEAR))


def _regions(rows: list[list[tuple[int, int]]], touch: int) -> tuple[list[list[int]], list[list[int]]]:
    """Runs (from, to) in every row -> the region that each run belongs to, and the box (x0, y0, x1, y1) of each region.

    touch = 1: runs that meet only at a corner belong together, too.
    """
    parent: list[int] = []

    def top(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    names, above, above_names = [], [], []
    for row in rows:
        mine, start = [], 0
        for a, b in row:
            name = -1
            while start < len(above) and above[start][1] + touch <= a:
                start += 1
            i = start
            while i < len(above) and above[i][0] < b + touch:
                other = top(above_names[i])
                if name < 0:
                    name = other
                elif other != name:
                    name, old = min(name, other), max(name, other)
                    parent[old] = name
                i += 1
            if name < 0:
                name = len(parent)
                parent.append(name)
            mine.append(name)
        names.append(mine)
        above, above_names = row, mine

    number: dict[int, int] = {}
    boxes: list[list[int]] = []
    for y, (row, mine) in enumerate(zip(rows, names)):
        for i, (a, b) in enumerate(row):
            root = top(mine[i])
            if root not in number:
                number[root] = len(boxes)
                boxes.append([a, y, b, y + 1])
            mine[i] = number[root]
            box = boxes[mine[i]]
            box[0], box[2], box[3] = min(box[0], a), max(box[2], b), y + 1
    return names, boxes


def findContours(picture: np.ndarray, _mode: int, _way: int) -> tuple[list[np.ndarray], np.ndarray]:
    """Shapes and the holes in them. A contour is given by two corners of its box, all that pdf2docx asks for.

    The fourth number in the hierarchy says inside which other contour it lies, -1: in none.
    """
    height, width = picture.shape
    full = np.zeros((height + 2, width + 2), np.int8)  # an empty edge all around: whatever is linked with it is no hole
    full[1:-1, 1:-1] = picture != 0
    shapes, gaps = [], []
    for row in np.diff(full, axis=1, prepend=0):
        at = np.flatnonzero(row).tolist()
        shapes.append(list(zip(at[::2], at[1::2])))
        ends = [0, *at, width + 2]
        gaps.append([(a, b) for a, b in zip(ends[::2], ends[1::2]) if a < b])
    in_shape, shape_boxes = _regions(shapes, 1)
    in_gap, gap_boxes = _regions(gaps, 0)

    # What lies to the left of its first run is what a shape or a hole lies in. Gap 0 is the outside
    around_shape, around_gap = {}, {}
    for row, names, holes, hole_names in zip(shapes, in_shape, gaps, in_gap):
        left_gap = {b: name for (_, b), name in zip(holes, hole_names)}
        left_shape = {b: name for (_, b), name in zip(row, names)}
        for (a, _), name in zip(row, names):
            around_shape.setdefault(name, left_gap[a])
        for (a, _), name in zip(holes, hole_names):
            if name:
                around_gap.setdefault(name, left_shape[a])

    count = len(shape_boxes)
    contours = [np.array([[[x0 - 1, y0 - 1]], [[x1 - 2, y1 - 2]]]) for x0, y0, x1, y1 in shape_boxes]
    contours += [np.array([[[x0 - 2, y0 - 2]], [[x1 - 1, y1 - 1]]]) for x0, y0, x1, y1 in gap_boxes[1:]]  # the edge of a hole is the shape around it
    parents = [around_shape[i] and count + around_shape[i] - 1 or -1 for i in range(count)] + [around_gap[i] for i in range(1, len(gap_boxes))]
    return contours, np.array([[[-1, -1, -1, parent] for parent in parents]]).reshape(1, -1, 4)


def boundingRect(contour: np.ndarray) -> tuple[int, int, int, int]:
    (x0, y0), (x1, y1) = contour.reshape(-1, 2).min(axis=0).tolist(), contour.reshape(-1, 2).max(axis=0).tolist()
    return x0, y0, x1 - x0 + 1, y1 - y0 + 1

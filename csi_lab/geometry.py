"""Static planning in project metres. Engine axes never enter the point generator."""

import csv
import json
import math
import struct
from decimal import Decimal
from io import StringIO
from typing import Annotated, Literal

import numpy as np
from pydantic import Field, FiniteFloat

from .http import Body, Label, require
from .store import digest, encode

XYZ = Annotated[list[FiniteFloat], Field(min_length=3, max_length=3)]
MAX_POINTS = 10000
UNITS = {"m": 1.0, "cm": 0.01, "mm": 0.001}


class Grid(Body):
    kind: Literal["grid"]
    corner_a_m: XYZ
    corner_b_m: XYZ
    step_xyz_m: Annotated[list[FiniteFloat | None], Field(min_length=3, max_length=3)]


class Polyline(Body):
    kind: Literal["polyline"]
    vertices_m: Annotated[list[XYZ], Field(min_length=2, max_length=MAX_POINTS)]
    step_m: FiniteFloat = Field(gt=0)


class Point(Body):
    code: Label
    xyz_m: XYZ
    station_code: Label | None = None
    role: Label | None = None
    note: str = ""


class Points(Body):
    kind: Literal["points"]
    points: Annotated[list[Point], Field(min_length=1, max_length=MAX_POINTS)]


class CSV(Body):
    kind: Literal["csv"]
    content: str = Field(max_length=4000000)
    unit: Literal["m", "cm", "mm"]


Plan = Annotated[Grid | Polyline | Points | CSV, Field(discriminator="kind")]


def grid(plan):
    corners = [
        tuple(Decimal(str(v)) for v in p) for p in (plan.corner_a_m, plan.corner_b_m)
    ]
    start, end = sorted(corners, key=lambda p: (sum(v * v for v in p), p))
    axes = []
    total = 1
    for i, (a, b, h) in enumerate(zip(start, end, plan.step_xyz_m, strict=True)):
        if a == b:
            axes.append([float(a)])
            continue
        require(h is not None and h > 0, 422, "BAD_STEP", "非零跨度要求正步长", axis=i)
        step = Decimal(str(h))
        delta = abs(b - a)
        require(
            delta < step * MAX_POINTS, 422, "LIMIT_EXCEEDED", "单轴超过一万点", axis=i
        )
        count = int(delta // step) + 1
        total *= count
        require(
            total <= MAX_POINTS, 422, "LIMIT_EXCEEDED", "网格超过一万点", count=total
        )
        direction = step if b > a else -step
        axes.append([float(a + j * direction) for j in range(count)])
    xs, ys, zs = axes
    return [[x, y, z] for z in zs for y in ys for x in xs], list(map(len, axes))


def path(plan):
    result = [plan.vertices_m[0]]
    position = 0.0
    for i, (a, b) in enumerate(zip(plan.vertices_m, plan.vertices_m[1:], strict=False)):
        length = math.dist(a, b)
        require(length > 0, 422, "BAD_SEGMENT", "相邻折点重合", row=i + 2)
        end = position + length
        require(
            math.isfinite(end) and end / plan.step_m < MAX_POINTS,
            422,
            "LIMIT_EXCEEDED",
            "轨迹超过一万点",
        )
        while True:
            t = len(result) * plan.step_m
            if t > end and not math.isclose(t, end, rel_tol=1e-14):
                break
            require(len(result) < MAX_POINTS, 422, "LIMIT_EXCEEDED", "轨迹超过一万点")
            fraction = min(1, (t - position) / length)
            result.append([x + (y - x) * fraction for x, y in zip(a, b, strict=True)])
        position = end
    return result


def parse_csv(plan):
    reader = csv.DictReader(StringIO(plan.content.lstrip("\ufeff")), strict=True)
    points = []
    try:
        header = reader.fieldnames or []
        require(
            {"code", "x", "y", "z"} <= set(header)
            and len(header) == len(set(header))
            and set(header) <= {"code", "x", "y", "z", "station_code", "role", "note"},
            422,
            "BAD_CSV",
            "表头应含 code,x,y,z 和可选 station_code,role,note",
            row=1,
        )
        for row in reader:
            require(len(points) < MAX_POINTS, 422, "LIMIT_EXCEEDED", "点列超过一万点")
            require(
                None not in row and None not in row.values(),
                422,
                "BAD_CSV",
                "列数不匹配",
                row=reader.line_num,
            )
            xyz = [float(row.pop(k)) * UNITS[plan.unit] for k in "xyz"]
            points.append(Point(**{k: v for k, v in row.items() if v}, xyz_m=xyz))
    except (csv.Error, ValueError, TypeError):
        require(False, 422, "BAD_CSV", "坐标缺失或不是有限数", row=reader.line_num)
    require(points, 422, "BAD_CSV", "没有坐标行")
    return points


def preview(plan):
    counts = None
    if isinstance(plan, (Grid, Polyline)):
        coords, counts = grid(plan) if isinstance(plan, Grid) else (path(plan), None)
        points = [Point(code=f"R{i:05d}", xyz_m=xyz) for i, xyz in enumerate(coords, 1)]
    else:
        points = plan.points if isinstance(plan, Points) else parse_csv(plan)
    names = {}
    warnings = []
    for i, p in enumerate(points):
        row = i + (2 if isinstance(plan, CSV) else 1)
        if p.code in names:
            require(
                names[p.code] == p.xyz_m,
                422,
                "DUPLICATE_CODE",
                "同一编号对应不同位置",
                row=row,
            )
            warnings.append({"row": row, "code": "REVISIT"})
        if i and p.xyz_m == points[i - 1].xyz_m:
            warnings.append({"row": row, "code": "ADJACENT_REPEAT"})
        names[p.code] = p.xyz_m
    return {
        "points": [p.model_dump() for p in points],
        "warnings": warnings,
        "counts_xyz": counts,
        "count": len(points),
        "first": points[0].xyz_m,
        "last": points[-1].xyz_m,
        "generator": 1,
        "preview_hash": digest(encode([1, plan.model_dump()])),
    }


class FrameOfReference(Body):
    origin: Label
    axis_directions: Annotated[list[Label], Field(min_length=3, max_length=3)]
    handedness: Literal["left", "right"]
    ground_z_m: FiniteFloat
    reference: Label


class Registration(Body):
    source_unit: Literal["m", "cm", "mm"]
    up_axis: Literal["X", "Y", "Z"]
    model_to_project: Annotated[
        list[Annotated[list[FiniteFloat], Field(min_length=4, max_length=4)]],
        Field(min_length=4, max_length=4),
    ]
    # Accept legacy registration metadata without requiring manual checks.
    check_lengths_m: (
        Annotated[list[Annotated[FiniteFloat, Field(gt=0)]], Field(min_length=2)] | None
    ) = None
    direction_check: Label | None = None

    def checked(self):
        mat = np.asarray(self.model_to_project)
        basis = mat[:3, :3] / UNITS[self.source_unit]
        require(
            np.array_equal(mat[3], [0, 0, 0, 1])
            and np.allclose(basis.T @ basis, np.eye(3), rtol=1e-6, atol=1e-6),
            422,
            "REGISTRATION_INVALID",
            "配准矩阵必须可逆，轴正交且缩放符合源单位",
        )
        return {
            **self.model_dump(exclude_none=True),
            "project_to_model": np.linalg.inv(mat).tolist(),
            "mirrored": bool(np.linalg.det(basis) < 0),
        }


def validate_model(data, suffix):
    if suffix == ".glb":
        require(
            len(data) > 20
            and struct.unpack_from("<4sII", data) == (b"glTF", 2, len(data)),
            422,
            "BAD_MODEL",
            "GLB 文件头无效",
        )
        size, kind = struct.unpack_from("<I4s", data, 12)
        require(
            kind == b"JSON" and size % 4 == 0 and size <= len(data) - 20,
            422,
            "BAD_MODEL",
            "GLB JSON 块无效",
        )
        try:
            doc = json.loads(data[20 : 20 + size])
            resources = doc.get("buffers", []) + doc.get("images", [])
            require(
                doc["asset"]["version"] == "2.0"
                and doc.get("meshes")
                and not any("uri" in entry for entry in resources),
                422,
                "BAD_MODEL",
                "模型必须自包含且有网格",
            )
            pos = 20 + size
            require(pos + 8 <= len(data), 422, "BAD_MODEL", "GLB 缺少二进制数据")
            n, tag = struct.unpack_from("<I4s", data, pos)
            require(
                tag == b"BIN\x00"
                and pos + 8 + n == len(data)
                and n >= doc["buffers"][0]["byteLength"],
                422,
                "BAD_MODEL",
                "GLB 数据长度不符",
            )
        except (
            TypeError,
            ValueError,
            KeyError,
            IndexError,
            AttributeError,
            RecursionError,
        ):
            require(False, 422, "BAD_MODEL", "GLB 结构损坏")
        return "model/gltf-binary"
    require(suffix == ".stl", 415, "FORMAT_UNSUPPORTED", "请选择 GLB 或 STL")
    if len(data) >= 134 and 84 + 50 * struct.unpack_from("<I", data, 80)[0] == len(
        data
    ):
        facets = np.frombuffer(
            data, dtype=[("vertices", "<f4", 12), ("unused", "<u2")], offset=84
        )
        valid = np.isfinite(facets["vertices"]).all()
    else:
        valid = data.lstrip().startswith(b"solid") and b"endsolid" in data
        count = 0
        for line in data.splitlines():
            if line.lstrip().startswith(b"vertex "):
                try:
                    xyz = line.split()[1:]
                    valid = (
                        valid
                        and len(xyz) == 3
                        and all(math.isfinite(float(v)) for v in xyz)
                    )
                except ValueError:
                    valid = False
                count += 1
        valid = valid and count >= 3 and count % 3 == 0
    require(valid, 422, "BAD_MODEL", "STL 结构或顶点异常")
    return "model/stl"

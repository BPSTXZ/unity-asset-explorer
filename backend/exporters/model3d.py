"""GLB → 世界空间网格 → 3MF / OBJ（无第三方依赖）。

统一处理静态网格、角色组装与烘焙姿态帧：解析 glTF 节点变换与蒙皮，
把每个 primitive 的顶点变换到世界空间，再写成目标格式。
导出尺寸单位统一以毫米为准（Unity 世界单位按 1 = 1 米，故 ×1000）：
- OBJ：Y-up右手系，数值按毫米写入，文件头 `# units: millimeters` 声明（OBJ 无单位字段）。
- 3MF：OPC ZIP 包，Z-up右手系，毫米（Y-up→Z-up 旋转 + ×1000，<model unit="millimeter">）。
- GLB：glTF 规范规定线性单位为米，保持米值不缩放，单位在 `asset.extras` 中标注。
"""
from __future__ import annotations

import io
import json
import math
import struct
import zipfile

# Unity 1 世界单位 = 1 米 → 毫米换算系数
UNITY_UNIT_MM = 1000.0
OBJ_UNIT_HEADER = "# units: millimeters (1 unit = 1 mm)"
# 细分后的三角面上限（纯 Python 逐面处理，防止打印用大模型把内存打爆）
MAX_EXPORT_TRIS = 800_000

_COMP = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2),
         5123: ("H", 2), 5125: ("I", 4), 5126: ("f", 4)}
_NUM = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
_IDENTITY = ((1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1))


def _parse_glb(glb: bytes):
    off = 12
    jlen, _ = struct.unpack_from("<II", glb, off)
    off += 8
    j = json.loads(glb[off:off + jlen])
    off += jlen
    bin_data = b""
    if off + 8 <= len(glb):
        blen, btype = struct.unpack_from("<II", glb, off)
        off += 8
        if btype == 0x004E4942:
            bin_data = glb[off:off + blen]
    return j, bin_data


def _accessor(j, bin_data, idx):
    acc = j["accessors"][idx]
    bv = j["bufferViews"][acc["bufferView"]]
    base = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    fmt, size = _COMP[acc["componentType"]]
    n = _NUM[acc["type"]]
    count = acc["count"]
    stride = bv.get("byteStride") or n * size
    out = []
    for i in range(count):
        out.append(struct.unpack_from("<" + fmt * n, bin_data, base + i * stride))
    return out


def _quat_mat(x, y, z, w):
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return (
        (1 - 2 * (yy + zz), 2 * (xy - wz), 2 * (xz + wy)),
        (2 * (xy + wz), 1 - 2 * (xx + zz), 2 * (yz - wx)),
        (2 * (xz - wy), 2 * (yz + wx), 1 - 2 * (xx + yy)),
    )


def _local_matrix(node):
    if "matrix" in node:
        m = node["matrix"]  # 列主序
        return tuple(tuple(m[c * 4 + r] for c in range(4)) for r in range(4))
    t = node.get("translation", (0, 0, 0))
    r = node.get("rotation", (0, 0, 0, 1))
    s = node.get("scale", (1, 1, 1))
    rot = _quat_mat(*r)
    return (
        (rot[0][0] * s[0], rot[0][1] * s[1], rot[0][2] * s[2], t[0]),
        (rot[1][0] * s[0], rot[1][1] * s[1], rot[1][2] * s[2], t[1]),
        (rot[2][0] * s[0], rot[2][1] * s[1], rot[2][2] * s[2], t[2]),
        (0, 0, 0, 1),
    )


def _mul(a, b):
    return tuple(tuple(sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4))
                 for r in range(4))


def _point(m, v):
    x, y, z = v
    return (
        m[0][0] * x + m[0][1] * y + m[0][2] * z + m[0][3],
        m[1][0] * x + m[1][1] * y + m[1][2] * z + m[1][3],
        m[2][0] * x + m[2][1] * y + m[2][2] * z + m[2][3],
    )


def glb_world_meshes(glb: bytes) -> list[dict]:
    """返回 [{name, verts:[(x,y,z)], tris:[(i,j,k)]}]，顶点已变换到世界空间。"""
    j, bin_data = _parse_glb(glb)
    nodes = j.get("nodes", [])
    world = [None] * len(nodes)

    def visit(i, parent):
        if world[i] is not None:
            return
        world[i] = _mul(parent, _local_matrix(nodes[i]))
        for c in nodes[i].get("children", []):
            visit(c, world[i])

    scene = j.get("scenes", [{}])[j.get("scene", 0)]
    for r in scene.get("nodes", []):
        visit(r, _IDENTITY)
    for i in range(len(nodes)):
        if world[i] is None:
            visit(i, _IDENTITY)

    meshes_out = []
    for ni, node in enumerate(nodes):
        if "mesh" not in node:
            continue
        mesh = j["meshes"][node["mesh"]]
        base_name = mesh.get("name") or node.get("name") or f"mesh_{ni}"
        skin = None
        if "skin" in node:
            s = j["skins"][node["skin"]]
            ibm = _accessor(j, bin_data, s["inverseBindMatrices"])
            jmats = []
            for k, jn in enumerate(s["joints"]):
                ibm_row = tuple(tuple(ibm[k][c * 4 + r] for c in range(4)) for r in range(4))
                jmats.append(_mul(world[jn], ibm_row))
            skin = jmats
        for pi, prim in enumerate(mesh.get("primitives", [])):
            attrs = prim.get("attributes", {})
            if "POSITION" not in attrs:
                continue
            pos = _accessor(j, bin_data, attrs["POSITION"])
            if skin is not None and "JOINTS_0" in attrs and "WEIGHTS_0" in attrs:
                jj = _accessor(j, bin_data, attrs["JOINTS_0"])
                ww = _accessor(j, bin_data, attrs["WEIGHTS_0"])
                verts = []
                for v, j4, w4 in zip(pos, jj, ww):
                    ax = ay = az = 0.0
                    for k in range(4):
                        w = w4[k]
                        if not w:
                            continue
                        p = _point(skin[j4[k]], v)
                        ax += w * p[0]; ay += w * p[1]; az += w * p[2]
                    verts.append((ax, ay, az))
            else:
                wm = world[ni]
                verts = [_point(wm, v) for v in pos]
            if "indices" in prim:
                idx = [t[0] for t in _accessor(j, bin_data, prim["indices"])]
            else:
                idx = list(range(len(pos)))
            tris = list(zip(idx[0::3], idx[1::3], idx[2::3]))
            if not tris:
                continue
            name = base_name if len(mesh["primitives"]) == 1 else f"{base_name}_{pi}"
            part = (mesh.get("extras") or {}).get("part")
            meshes_out.append({"name": name, "verts": verts, "tris": tris, "part": part})
    return meshes_out


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "_-." else "_" for c in name) or "mesh"


# ---------- 细分（导出时提高面数，改善打印 / 雕刻软件的曲面精度） ----------

WELD_EPS = 1e-5  # 顶点焊接容差（米）：合并 UV 缝、硬边处被拆开的重复顶点


def _weld(verts, tris, eps=WELD_EPS):
    """按位置合并重复顶点 → (顶点表, 三角形索引)；顺带剔除退化面。

    Unity 网格为渲染性能会在 UV 缝 / 硬边处拆分顶点，不先焊接，
    细分后接缝会裂开，打印出来就是一条缝。
    """
    q = 1.0 / eps
    lut: dict[tuple[int, int, int], int] = {}
    out, remap = [], []
    for v in verts:
        k = (int(round(v[0] * q)), int(round(v[1] * q)), int(round(v[2] * q)))
        idx = lut.get(k)
        if idx is None:
            idx = len(out)
            lut[k] = idx
            out.append((float(v[0]), float(v[1]), float(v[2])))
        remap.append(idx)
    nt = []
    for a, b, c in tris:
        if a >= len(remap) or b >= len(remap) or c >= len(remap):
            continue
        a, b, c = remap[a], remap[b], remap[c]
        if a != b and b != c and a != c:
            nt.append((a, b, c))
    return out, nt


def _is_corner(v, p, q, angle=150.0):
    """边界点两侧夹角小于 angle 度视为拐角 → 细分时保持原位，避免整体收缩。"""
    ax, ay, az = p[0] - v[0], p[1] - v[1], p[2] - v[2]
    bx, by, bz = q[0] - v[0], q[1] - v[1], q[2] - v[2]
    la = math.sqrt(ax * ax + ay * ay + az * az)
    lb = math.sqrt(bx * bx + by * by + bz * bz)
    if la < 1e-12 or lb < 1e-12:
        return True
    cos = (ax * bx + ay * by + az * bz) / (la * lb)
    # 夹角 < angle（更尖）→ 余弦更大 → 拐角
    return cos > math.cos(math.radians(angle))


def _subdivide_once(verts, tris, smooth=True):
    """1→4 细分：共享边只算一个中点，内部点用 Loop 权重，边界点/边保持轮廓。"""
    n = len(verts)
    neigh = [set() for _ in range(n)]
    edge_opp: dict[tuple[int, int], list[int]] = {}
    for a, b, c in tris:
        neigh[a].update((b, c))
        neigh[b].update((a, c))
        neigh[c].update((a, b))
        for x, y, z in ((a, b, c), (b, c, a), (c, a, b)):
            k = (x, y) if x < y else (y, x)
            lst = edge_opp.get(k)
            if lst is None:
                edge_opp[k] = [z]
            else:
                lst.append(z)

    boundary: list[list[int] | None] = [None] * n
    for (x, y), opp in edge_opp.items():
        if len(opp) == 1:  # 只被一个面引用 → 开口边界
            for v, w in ((x, y), (y, x)):
                if boundary[v] is None:
                    boundary[v] = [w]
                elif w not in boundary[v]:
                    boundary[v].append(w)

    out = []
    if smooth:
        for i, v in enumerate(verts):
            nb = neigh[i]
            k = len(nb)
            bd = boundary[i]
            if bd and len(bd) == 2:
                p, q2 = verts[bd[0]], verts[bd[1]]
                if _is_corner(v, p, q2):
                    out.append(v)  # 拐角钉住
                else:
                    out.append(((v[0] * 6 + p[0] + q2[0]) / 8,
                                (v[1] * 6 + p[1] + q2[1]) / 8,
                                (v[2] * 6 + p[2] + q2[2]) / 8))
            elif k:
                beta = (5 / 8 - (3 / 8 + math.cos(2 * math.pi / k) / 4) ** 2) / k
                sx = sy = sz = 0.0
                for j in nb:
                    w = verts[j]
                    sx += w[0]; sy += w[1]; sz += w[2]
                a = 1 - k * beta
                out.append((a * v[0] + beta * sx, a * v[1] + beta * sy, a * v[2] + beta * sz))
            else:
                out.append(v)
    else:
        out.extend(verts)

    eidx: dict[tuple[int, int], int] = {}
    for (x, y), opp in edge_opp.items():
        p, q2 = verts[x], verts[y]
        if smooth and len(opp) == 2:
            c, d = verts[opp[0]], verts[opp[1]]
            e = ((3 * (p[0] + q2[0]) + c[0] + d[0]) / 8,
                 (3 * (p[1] + q2[1]) + c[1] + d[1]) / 8,
                 (3 * (p[2] + q2[2]) + c[2] + d[2]) / 8)
        else:
            e = ((p[0] + q2[0]) / 2, (p[1] + q2[1]) / 2, (p[2] + q2[2]) / 2)
        eidx[(x, y)] = len(out)
        out.append(e)

    new_tris = []
    for a, b, c in tris:
        ab = eidx[(a, b) if a < b else (b, a)]
        bc = eidx[(b, c) if b < c else (c, b)]
        ca = eidx[(c, a) if c < a else (a, c)]
        new_tris.append((a, ab, ca))
        new_tris.append((b, bc, ab))
        new_tris.append((c, ca, bc))
        new_tris.append((ab, bc, ca))
    return out, new_tris


def plan_subdiv(meshes, levels=0, part_levels=None, key=None):
    """为每块网格确定细分等级：部件映射优先，其余用默认等级。

    无部件标识的整体模型（单网格 Mesh / 未拆分角色）用 `key`（如 "a137"）查表，
    这样交互区可以直接给单个模型设细分，而不必依赖部件。
    超出总面数上限时从「等级最高、面数最多」的块开始逐级降，保证整体不炸内存。
    """
    levels = max(0, min(3, int(levels or 0)))
    part_levels = part_levels or {}
    plan = []
    for m in meshes:
        part = m.get("part")
        if part:
            lv = part_levels.get(part, levels)
        elif key:
            lv = part_levels.get(key, levels)
        else:
            lv = levels
        plan.append(max(0, min(3, int(lv or 0))))
    if not any(plan):
        return plan

    def projected():
        return sum(len(m["tris"]) * (4 ** lv) for m, lv in zip(meshes, plan))

    while projected() > MAX_EXPORT_TRIS and any(plan):
        i = max(range(len(plan)), key=lambda k: (plan[k], len(meshes[k]["tris"])))
        plan[i] -= 1
    return plan


def subdivide_meshes(meshes, levels=0, smooth=True, part_levels=None, key=None):
    """按 plan_subdiv 的逐块等级细分（0 级原样保留，不做焊接）。"""
    plan = plan_subdiv(meshes, levels, part_levels, key)
    if not any(plan):
        return meshes
    out = []
    for m, lv in zip(meshes, plan):
        if lv <= 0:
            out.append(m)
            continue
        verts, tris = _weld(m["verts"], m["tris"])
        for _ in range(lv):
            verts, tris = _subdivide_once(verts, tris, smooth)
        out.append({**m, "verts": verts, "tris": tris})
    return out


def to_obj(meshes: list[dict], to_mm: bool = True, extra_headers=()) -> str:
    """世界空间网格（米）→ OBJ；默认数值换算为毫米并在文件头声明单位。"""
    k = UNITY_UNIT_MM if to_mm else 1.0
    lines = ["# Asset Explorer export",
             OBJ_UNIT_HEADER if to_mm else "# units: meters"]
    lines.extend(extra_headers)
    voff = 1
    for m in meshes:
        lines.append("o " + _safe(m["name"]))
        for v in m["verts"]:
            lines.append("v %.6f %.6f %.6f" % (v[0] * k, v[1] * k, v[2] * k))
        for t in m["tris"]:
            lines.append("f %d %d %d" % (t[0] + voff, t[1] + voff, t[2] + voff))
        voff += len(m["verts"])
    return "\n".join(lines) + "\n"


def obj_text_to_mm(text: str, factor: float = UNITY_UNIT_MM) -> str:
    """UnityPy 直出 OBJ（Unity 单位 = 米）→ 顶点换算为毫米并声明单位。

    只改 `v` 行数值（保留可能存在的顶点色等额外分量），
    法线 / UV / 面索引原样保留（它们与单位无关）。
    """
    lines = ["# Asset Explorer export", OBJ_UNIT_HEADER]
    for line in str(text).splitlines():
        if line.startswith("v "):
            parts = line.split()
            if len(parts) >= 4:
                try:
                    xyz = [float(parts[i]) * factor for i in (1, 2, 3)]
                except ValueError:
                    lines.append(line)
                    continue
                rest = (" " + " ".join(parts[4:])) if len(parts) > 4 else ""
                lines.append("v %.6f %.6f %.6f%s" % (xyz[0], xyz[1], xyz[2], rest))
                continue
        lines.append(line)
    return "\n".join(lines) + "\n"


_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
    '</Types>'
)
_RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
    'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
    '</Relationships>'
)


def to_3mf(meshes: list[dict], metadata=()) -> bytes:
    if not meshes:
        raise ValueError("无可导出的网格")
    meta_xml = "".join(
        '<metadata name="%s">%s</metadata>' % (str(k).replace('"', "&quot;"),
                                               str(v).replace("&", "&amp;").replace("<", "&lt;"))
        for k, v in metadata)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
        + meta_xml +
        '<resources>'
    ]
    build = []
    for oid, m in enumerate(meshes, start=1):
        parts.append(f'<object id="{oid}" type="model"><mesh><vertices>')
        for x, y, z in m["verts"]:
            # glTF Y-up米 → 3MF Z-up毫米：(x, y, z) → (x, -z, y) × 1000
            parts.append('<vertex x="%.5f" y="%.5f" z="%.5f"/>' % (x * 1000, -z * 1000, y * 1000))
        parts.append('</vertices><triangles>')
        for a, b, c in m["tris"]:
            parts.append(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>')
        parts.append('</triangles></mesh></object>')
        build.append(f'<item objectid="{oid}"/>')
    parts.append('</resources><build>')
    parts.extend(build)
    parts.append('</build></model>')
    model_xml = "".join(parts)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _CONTENT_TYPES)
        z.writestr("_rels/.rels", _RELS)
        z.writestr("3D/3dmodel.model", model_xml)
    return buf.getvalue()


def _vertex_normals(verts, tris):
    """按面积加权累计面法线 → 逐顶点平滑法线（细分网格预览用）。"""
    nx = [0.0] * len(verts)
    ny = [0.0] * len(verts)
    nz = [0.0] * len(verts)
    for a, b, c in tris:
        ax, ay, az = verts[a]
        bx, by, bz = verts[b]
        cx, cy, cz = verts[c]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        fx = uy * vz - uz * vy
        fy = uz * vx - ux * vz
        fz = ux * vy - uy * vx
        for i in (a, b, c):
            nx[i] += fx
            ny[i] += fy
            nz[i] += fz
    out = []
    for i in range(len(verts)):
        ln = math.sqrt(nx[i] * nx[i] + ny[i] * ny[i] + nz[i] * nz[i])
        if ln < 1e-12:
            out.append((0.0, 1.0, 0.0))
        else:
            out.append((nx[i] / ln, ny[i] / ln, nz[i] / ln))
    return out


def meshes_to_glb(meshes):
    """世界空间网格 → 轻量 GLB（位置 + 平滑法线 + 三角面），用于「细分后重新渲染」的预览。

    细分与部件排除都已经在世界空间烘焙好，不再带骨骼 / 贴图，只保证几何与导出一致。
    """
    from .gltf import _BinBuilder, build_glb

    bb = _BinBuilder()
    nodes, gl_meshes, prims_by_mesh = [], [], []
    for m in meshes:
        pos = [(float(v[0]), float(v[1]), float(v[2])) for v in m["verts"]]
        nrm = _vertex_normals(pos, m["tris"])
        acc_pos = bb.add_accessor(
            struct.pack(f"<{len(pos) * 3}f", *(c for v in pos for c in v)),
            5126, "VEC3", len(pos), _minmax(pos), 34962)
        acc_nrm = bb.add_accessor(
            struct.pack(f"<{len(nrm) * 3}f", *(c for v in nrm for c in v)),
            5126, "VEC3", len(nrm), target=34962)
        use32 = len(pos) > 65535
        idx = [i for t in m["tris"] for i in t]
        acc_idx = bb.add_accessor(
            struct.pack(f"<{len(idx)}{'I' if use32 else 'H'}", *idx),
            5125 if use32 else 5123, "SCALAR", len(idx), target=34963)
        prims_by_mesh.append([{"attributes": {"POSITION": acc_pos, "NORMAL": acc_nrm},
                               "indices": acc_idx, "mode": 4, "material": 0}])

    for i, m in enumerate(meshes):
        nodes.append({"mesh": i, "name": _safe(m["name"])})
        gl_meshes.append({"primitives": prims_by_mesh[i], "name": m["name"]})

    gltf = {
        "asset": {"version": "2.0", "generator": "asset-explorer"},
        "scene": 0, "scenes": [{"nodes": list(range(len(nodes)))}],
        "nodes": nodes, "meshes": gl_meshes,
        "materials": [{
            "name": "subdiv-preview",
            "pbrMetallicRoughness": {
                "baseColorFactor": [0.72, 0.76, 0.82, 1.0],
                "metallicFactor": 0.0,
                "roughnessFactor": 0.62,
            },
            "doubleSided": True,
        }],
        "buffers": [{"byteLength": len(bb.buf)}],
        "bufferViews": bb.views, "accessors": bb.accessors,
    }
    return build_glb(gltf, bytes(bb.buf))


def _minmax(vals):
    return ([min(v[i] for v in vals) for i in range(3)],
            [max(v[i] for v in vals) for i in range(3)])


def _subdiv_desc(plan):
    """细分说明：全部同级 → level N；混合 → per-part levels a-b。"""
    applied = sorted(set(plan))
    if not applied:
        return "off"
    if len(applied) == 1:
        return f"level {applied[0]}"
    return f"per-part levels {applied[0]}-{applied[-1]}"


def glb_to_obj(glb: bytes, subdiv: int = 0, smooth: bool = True,
               part_levels: dict | None = None, key: str | None = None) -> str:
    meshes = glb_world_meshes(glb)
    plan = plan_subdiv(meshes, subdiv, part_levels, key)
    hdr = []
    if any(plan):
        meshes = subdivide_meshes(meshes, subdiv, smooth, part_levels, key)
        total = sum(len(m["tris"]) for m in meshes)
        hdr.append(f"# subdivision: {_subdiv_desc(plan)} "
                   f"({'smooth' if smooth else 'linear'}), triangles {total}")
    return to_obj(meshes, extra_headers=hdr)


def glb_to_3mf(glb: bytes, subdiv: int = 0, smooth: bool = True,
               part_levels: dict | None = None, key: str | None = None) -> bytes:
    meshes = glb_world_meshes(glb)
    plan = plan_subdiv(meshes, subdiv, part_levels, key)
    meta = []
    if any(plan):
        meshes = subdivide_meshes(meshes, subdiv, smooth, part_levels, key)
        total = sum(len(m["tris"]) for m in meshes)
        meta.append(("AssetExplorer.Subdivision",
                     f"{_subdiv_desc(plan)};mode={'smooth' if smooth else 'linear'};"
                     f"triangles={total};subdivided_parts={sum(1 for lv in plan if lv)}"))
    return to_3mf(meshes, meta)
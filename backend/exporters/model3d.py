"""GLB → 世界空间网格 → 3MF / OBJ（无第三方依赖）。

统一处理静态网格、角色组装与烘焙姿态帧：解析 glTF 节点变换与蒙皮，
把每个 primitive 的顶点变换到世界空间，再写成目标格式。
- OBJ：Y-up右手系，保持 glTF 坐标（米）。
- 3MF：OPC ZIP 包，Z-up右手系，毫米（Y-up→Z-up 旋转 + ×1000）。
"""
from __future__ import annotations

import io
import json
import struct
import zipfile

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
            meshes_out.append({"name": name, "verts": verts, "tris": tris})
    return meshes_out


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "_-." else "_" for c in name) or "mesh"


def to_obj(meshes: list[dict]) -> str:
    lines = ["# Asset Explorer export"]
    voff = 1
    for m in meshes:
        lines.append("o " + _safe(m["name"]))
        for v in m["verts"]:
            lines.append("v %.6f %.6f %.6f" % v)
        for t in m["tris"]:
            lines.append("f %d %d %d" % (t[0] + voff, t[1] + voff, t[2] + voff))
        voff += len(m["verts"])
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


def to_3mf(meshes: list[dict]) -> bytes:
    if not meshes:
        raise ValueError("无可导出的网格")
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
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


def glb_to_obj(glb: bytes) -> str:
    return to_obj(glb_world_meshes(glb))


def glb_to_3mf(glb: bytes) -> bytes:
    return to_3mf(glb_world_meshes(glb))
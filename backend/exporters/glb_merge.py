"""把多个 GLB（同一套自研导出器产出）合并成一个 GLB。

用途：双角色联动预览/导出——两名角色各自带自己的蒙皮与动画，合并后保持两份骨骼
互不干扰，动画通道合并进同一个 animation，谁先谁后只由时间轴决定。

合并规则：
- buffers 合并为单个，bufferViews / accessors 顺序追加并改写偏移；
- meshes / materials / textures / images / samplers / skins 全部按偏移改写索引；
- 每个来源的场景根节点外面套一个 wrapper 节点，用来放对位变换（位移 / 朝向）；
- animations 合并为一条（同名通道不冲突，因为骨骼节点索引互不相同）。
"""
from __future__ import annotations

import json
import math
import struct

from .gltf import build_glb


def parse_glb(glb: bytes) -> tuple[dict, bytes]:
    """→ (gltf json, bin chunk)。解析失败抛 ValueError。"""
    if len(glb) < 20:
        raise ValueError("GLB 过短")
    magic, version, total = struct.unpack_from("<III", glb, 0)
    if magic != 0x46546C67:
        raise ValueError("不是 GLB 文件")
    off = 12
    j, bin_chunk = None, b""
    while off + 8 <= min(total, len(glb)):
        clen, ctype = struct.unpack_from("<II", glb, off)
        data = glb[off + 8: off + 8 + clen]
        off += 8 + clen
        if ctype == 0x4E4F534A:
            j = json.loads(data.decode("utf-8").rstrip("\x00 "))
        elif ctype == 0x004E4942:
            bin_chunk = data
    if j is None:
        raise ValueError("GLB 缺少 JSON 块")
    return j, bin_chunk


def _shift(idx, base):
    return idx + base if isinstance(idx, int) else idx


def _yaw_quat(deg: float) -> list[float]:
    """绕 Y 轴（glTF 竖直轴）旋转，返回 [x, y, z, w]。"""
    h = math.radians(deg) / 2.0
    return [0.0, math.sin(h), 0.0, math.cos(h)]


def _texture_refs(mat: dict):
    """遍历材质里所有贴图引用（含扩展），返回 [(dict, key)]。"""
    out = []
    pbr = mat.get("pbrMetallicRoughness") or {}
    for k in ("baseColorTexture", "metallicRoughnessTexture"):
        if isinstance(pbr.get(k), dict):
            out.append((pbr[k], "index"))
    for k in ("normalTexture", "occlusionTexture", "emissiveTexture"):
        if isinstance(mat.get(k), dict):
            out.append((mat[k], "index"))
    return out


def merge_glb(items: list[tuple[bytes, dict | None, str]]) -> bytes:
    """items = [(glb_bytes, transform|None, name)]，transform 支持 x/y/z/r(度)。

    返回合并后的 GLB 字节；两名角色共享一条 animation（各自通道按节点索引区分）。
    """
    out = {
        "asset": {"version": "2.0", "generator": "asset-explorer"},
        "scene": 0, "scenes": [{"nodes": []}],
        "nodes": [], "meshes": [], "skins": [],
        "materials": [], "textures": [], "images": [], "samplers": [],
        "animations": [], "buffers": [{"byteLength": 0}],
        "bufferViews": [], "accessors": [],
    }
    bins: list[bytes] = []
    anim = None

    for glb, xform, name in items:
        j, b = parse_glb(glb)
        # 二进制整块追加（bufferView 偏移在各自文件内相对 0，整体平移即可）
        bin_base = sum(len(x) for x in bins)
        bins.append(b + b"\x00" * ((4 - len(b) % 4) % 4))
        voff, aoff = len(out["bufferViews"]), len(out["accessors"])
        moff, matoff = len(out["meshes"]), len(out["materials"])
        toff, ioff, soff = len(out["textures"]), len(out["images"]), len(out["samplers"])
        noff, skoff = len(out["nodes"]), len(out["skins"])

        for bv in j.get("bufferViews", []):
            nbv = dict(bv)
            nbv["buffer"] = 0
            nbv["byteOffset"] = bin_base + bv.get("byteOffset", 0)
            out["bufferViews"].append(nbv)
        for acc in j.get("accessors", []):
            na = dict(acc)
            if "bufferView" in na:
                na["bufferView"] = _shift(na["bufferView"], voff)
            if "sparse" in na:
                sp = na["sparse"]
                sp = dict(sp)
                for k in ("indices", "values"):
                    if k in sp and "bufferView" in sp[k]:
                        sp[k] = dict(sp[k])
                        sp[k]["bufferView"] = _shift(sp[k]["bufferView"], voff)
                na["sparse"] = sp
            out["accessors"].append(na)
        for img in j.get("images", []):
            ni = dict(img)
            if "bufferView" in ni:
                ni["bufferView"] = _shift(ni["bufferView"], voff)
            out["images"].append(ni)
        for smp in j.get("samplers", []):
            out["samplers"].append(dict(smp))
        for tex in j.get("textures", []):
            nt = dict(tex)
            if "source" in nt:
                nt["source"] = _shift(nt["source"], ioff)
            if "sampler" in nt:
                nt["sampler"] = _shift(nt["sampler"], soff)
            out["textures"].append(nt)
        for mat in j.get("materials", []):
            nm = json.loads(json.dumps(mat))
            for ref, key in _texture_refs(nm):
                if key in ref:
                    ref[key] = _shift(ref[key], toff)
            out["materials"].append(nm)
        for mesh in j.get("meshes", []):
            nm = json.loads(json.dumps(mesh))
            for prim in nm.get("primitives", []):
                attrs = prim.get("attributes") or {}
                for k, v in list(attrs.items()):
                    attrs[k] = _shift(v, aoff)
                if "indices" in prim:
                    prim["indices"] = _shift(prim["indices"], aoff)
                if "material" in prim:
                    prim["material"] = _shift(prim["material"], matoff)
                for tgt in prim.get("targets") or []:
                    for k, v in list(tgt.items()):
                        tgt[k] = _shift(v, aoff)
            out["meshes"].append(nm)
        for skin in j.get("skins", []):
            ns = dict(skin)
            ns["joints"] = [_shift(x, noff) for x in skin.get("joints", [])]
            if "inverseBindMatrices" in ns:
                ns["inverseBindMatrices"] = _shift(ns["inverseBindMatrices"], aoff)
            if "skeleton" in ns:
                ns["skeleton"] = _shift(ns["skeleton"], noff)
            out["skins"].append(ns)
        for node in j.get("nodes", []):
            nn = json.loads(json.dumps(node))
            if "mesh" in nn:
                nn["mesh"] = _shift(nn["mesh"], moff)
            if "skin" in nn:
                nn["skin"] = _shift(nn["skin"], skoff)
            if "children" in nn:
                nn["children"] = [_shift(x, noff) for x in nn["children"]]
            out["nodes"].append(nn)
        for a in j.get("animations", []):
            if anim is None:
                anim = {"name": "linked", "samplers": [], "channels": []}
            sbase, cbase = len(anim["samplers"]), len(anim["channels"])
            for smp in a.get("samplers", []):
                ns = dict(smp)
                ns["input"] = _shift(ns["input"], aoff)
                ns["output"] = _shift(ns["output"], aoff)
                anim["samplers"].append(ns)
            for ch in a.get("channels", []):
                nc = dict(ch)
                nc["sampler"] = _shift(ch.get("sampler", 0), sbase)
                tgt = dict(ch.get("target") or {})
                if "node" in tgt:
                    tgt["node"] = _shift(tgt["node"], noff)
                nc["target"] = tgt
                anim["channels"].append(nc)
            _ = cbase

        # 场景根节点包一层 wrapper：位置/朝向写在这里，骨骼自身动画不受影响
        roots = []
        sc = j.get("scenes") or [{}]
        idx = j.get("scene", 0)
        sc = sc[idx] if 0 <= idx < len(sc) else sc[0]
        for r in (sc.get("nodes") or []):
            roots.append(_shift(r, noff))
        wrapper = {"name": name, "children": roots}
        xf = xform or {}
        if xf.get("x") or xf.get("y") or xf.get("z"):
            wrapper["translation"] = [float(xf.get("x", 0.0)), float(xf.get("y", 0.0)),
                                      float(xf.get("z", 0.0))]
        if xf.get("r"):
            wrapper["rotation"] = _yaw_quat(float(xf["r"]))
        out["nodes"].append(wrapper)
        out["scenes"][0]["nodes"].append(len(out["nodes"]) - 1)

    if anim and anim["channels"]:
        out["animations"].append(anim)
    bin_all = b"".join(bins)
    out["buffers"][0]["byteLength"] = len(bin_all)
    # 清掉空数组，避免个别加载器对空 key 报怪问题
    for k in ("textures", "images", "materials", "skins", "animations"):
        if not out[k]:
            out.pop(k, None)
    return build_glb(out, bin_all)
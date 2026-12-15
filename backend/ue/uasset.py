"""UE4 / UE5 uasset 包头解析（只读）。

布局依据 CUE4Parse 的 FPackageFileSummary / FObjectImport / FObjectExport 序列化顺序。
只解析定位资源所需的部分：summary 前半段、名称表、导入表、导出表首项。
"""
from __future__ import annotations

import struct

UE_PACKAGE_TAG = 0x9E2A83C1
UE_PACKAGE_TAG_SWAPPED = 0xC1832A9E

# ---- UE4 版本门槛（EUnrealEngineObjectUE4Version / UE3 残留常量，取自 CUE4Parse 枚举实际值）----
UE4_TOTAL_HEADER = 249      # UE3: MOVED_EXPORTIMPORTMAPS_ADDED_TOTALHEADERSIZE
UE4_FOLDER = 269            # UE3: FOLDER_ADDED
UE4_SERIALIZE_TEXT = 459    # SERIALIZE_TEXT_IN_PACKAGES
UE4_NAME_HASHES = 504       # NAME_HASHES_SERIALIZED
UE4_TEMPLATE_INDEX = 508    # TemplateIndex_IN_COOKED_EXPORTS
UE4_EXPORT64 = 511          # e64BIT_EXPORTMAP_SERIALSIZES
UE4_LOCALIZATION_ID = 516   # ADDED_PACKAGE_SUMMARY_LOCALIZATION_ID（非编辑器专用包才有）

PKG_FILTER_EDITOR_ONLY = 0x80000000

# ---- UE5 版本门槛 ----
UE5_SOFT_OBJECT_PATHS = 1008

# 常见引擎版本画像（用于 unversioned 包）
PROFILES = [
    (522, 0),      # UE4.27
    (522, 1012),   # UE5.1
    (522, 1009),   # UE5.0
    (517, 0),      # UE4.26
    (510, 0),      # UE4.25
    (505, 0),      # UE4.24
    (504, 0),      # UE4.23
    (500, 0),      # UE4.22
]


class UAssetError(RuntimeError):
    pass


class _Reader:
    __slots__ = ("b", "p")

    def __init__(self, buf: bytes, pos: int = 0):
        self.b = buf
        self.p = pos

    def need(self, n: int):
        if self.p + n > len(self.b):
            raise UAssetError("包头越界（文件不是 uasset，或需要先解密/解压）")

    def i32(self) -> int:
        self.need(4); v = struct.unpack_from("<i", self.b, self.p)[0]; self.p += 4; return v

    def u32(self) -> int:
        self.need(4); v = struct.unpack_from("<I", self.b, self.p)[0]; self.p += 4; return v

    def u8(self) -> int:
        self.need(1); v = self.b[self.p]; self.p += 1; return v

    def i64(self) -> int:
        self.need(8); v = struct.unpack_from("<q", self.b, self.p)[0]; self.p += 8; return v

    def skip(self, n: int):
        self.need(n); self.p += n

    def fstring(self) -> str:
        n = self.i32()
        if n == 0:
            return ""
        if n < 0:
            cnt = -n
            self.need(cnt * 2)
            raw = self.b[self.p:self.p + cnt * 2]
            self.p += cnt * 2
            return raw.decode("utf-16-le", "replace").rstrip("\x00")
        self.need(n)
        raw = self.b[self.p:self.p + n]
        self.p += n
        return raw.decode("utf-8", "replace").rstrip("\x00")

    def fname(self, names: list[str]) -> str:
        idx = self.i32()
        num = self.i32()
        if 0 <= idx < len(names):
            base = names[idx]
            return base if num <= 0 else f"{base}_{num - 1}"
        return ""


def _read_summary(data: bytes, ue4: int | None = None, ue5: int | None = None) -> dict:
    r = _Reader(data)
    tag = r.u32()
    if tag == UE_PACKAGE_TAG_SWAPPED:
        raise UAssetError("大端序包（主机平台），暂不支持")
    if tag != UE_PACKAGE_TAG:
        raise UAssetError("不是 uasset（包头魔数不匹配）")
    legacy = r.i32()
    if legacy >= 0:
        raise UAssetError("UE3 时代旧包格式，暂不支持")
    r.i32()                                  # LegacyUE3Version
    stored_ue4 = r.i32()
    stored_ue5 = r.i32() if legacy <= -8 else 0
    r.i32()                                  # LicenseeVersion
    cuv = r.i32()
    for _ in range(max(0, min(cuv, 256))):
        r.skip(16); r.i32()
    v_ue4 = stored_ue4 or ue4 or 0
    v_ue5 = stored_ue5 or ue5 or 0
    total_header = r.i32() if v_ue4 >= UE4_TOTAL_HEADER else 0
    folder = r.fstring() if v_ue4 >= UE4_FOLDER else ""
    flags = r.u32()
    name_count = r.i32()
    name_offset = r.i32()
    soft_count = soft_offset = 0
    if v_ue5 >= UE5_SOFT_OBJECT_PATHS:
        soft_count = r.i32(); soft_offset = r.i32()
    # 熟包通常带 PKG_FilterEditorOnly，此时引擎不写 LocalizationId
    if v_ue4 >= UE4_LOCALIZATION_ID and not (flags & PKG_FILTER_EDITOR_ONLY):
        loc_id = r.fstring()
    else:
        loc_id = ""
    if v_ue4 >= UE4_SERIALIZE_TEXT or v_ue5 >= 1000:
        gath_count = r.i32(); gath_offset = r.i32()
    else:
        gath_count = gath_offset = 0
    export_count = r.i32()
    export_offset = r.i32()
    import_count = r.i32()
    import_offset = r.i32()
    return {
        "tag": tag, "legacy": legacy, "stored_ue4": stored_ue4, "stored_ue5": stored_ue5,
        "ue4": v_ue4, "ue5": v_ue5, "unversioned": stored_ue4 == 0,
        "total_header": total_header, "folder": folder, "flags": flags,
        "name_count": name_count, "name_offset": name_offset,
        "soft_count": soft_count, "soft_offset": soft_offset,
        "localization_id": loc_id,
        "gath_count": gath_count, "gath_offset": gath_offset,
        "export_count": export_count, "export_offset": export_offset,
        "import_count": import_count, "import_offset": import_offset,
    }


def _sane(s: dict, size: int) -> bool:
    if not (0 <= s["name_count"] < 200000):
        return False
    for k in ("name_offset", "export_offset", "import_offset"):
        v = s[k]
        if v < 0 or v > size:
            return False
    if s["name_count"] and s["name_offset"] < 32:
        return False
    if s["export_count"] and s["export_offset"] < 32:
        return False
    return True


def _read_names(data: bytes, s: dict) -> list[str]:
    if s["name_count"] <= 0 or s["name_offset"] <= 0:
        return []
    r = _Reader(data, s["name_offset"])
    out: list[str] = []
    hashed = s["ue4"] >= UE4_NAME_HASHES or s["ue5"] >= 1001
    for _ in range(s["name_count"]):
        out.append(r.fstring())
        if hashed:
            r.skip(4)
    return out


def _read_imports(data: bytes, s: dict, names: list[str]) -> list[dict]:
    if s["import_count"] <= 0 or s["import_offset"] <= 0:
        return []
    r = _Reader(data, s["import_offset"])
    out = []
    for _ in range(s["import_count"]):
        cls_pkg = r.fname(names)
        cls = r.fname(names)
        outer = r.i32()
        obj = r.fname(names)
        out.append({"class_package": cls_pkg, "class": cls, "outer": outer, "name": obj})
    return out


def _read_exports_head(data: bytes, s: dict, names: list[str], limit: int = 1) -> list[dict]:
    """读导出表前 limit 项：类索引 / 外层 / 名字 / 导出数据偏移与长度。"""
    if s["export_count"] <= 0 or s["export_offset"] <= 0:
        return []
    r = _Reader(data, s["export_offset"])
    out = []
    has_tpl = s["ue4"] >= UE4_TEMPLATE_INDEX or s["ue5"] >= 1000
    wide = s["ue4"] >= UE4_EXPORT64 or s["ue5"] >= 1000
    for _ in range(min(limit, s["export_count"])):
        cls = r.i32()
        r.i32()                              # SuperIndex
        if has_tpl:
            r.i32()                          # TemplateIndex
        outer = r.i32()
        obj = r.fname(names)
        r.u32()                              # ObjectFlags
        if wide:
            size = r.i64(); offset = r.i64()
        else:
            size = r.i32(); offset = r.i32()
        out.append({"class_index": cls, "outer": outer, "name": obj,
                    "serial_size": size, "serial_offset": offset})
    return out


def _resolve_class(export: dict | None, imports: list[dict]) -> str:
    if not export:
        return "Object"
    ci = export.get("class_index") or 0
    if ci < 0:
        i = -ci - 1
        if 0 <= i < len(imports):
            imp = imports[i]
            nm = imp.get("name") or ""
            if nm in ("Class", "ScriptStruct", "Package", "Object"):
                return imp.get("class") or "Object"
            return nm or imp.get("class") or "Object"
    return "Class"


def _score_profile(data: bytes, s: dict, names: list[str]) -> int:
    """给候选画像打分：字段自洽加分，越像真包分越高。"""
    size = len(data)
    score = 0
    th = s["total_header"]
    if 0 < th <= size:
        score += 3
    if names and all(n and n.isprintable() and len(n) < 200 for n in names[:24]):
        score += 2
    if s["name_offset"] and 32 <= s["name_offset"] < size:
        score += 1
    if s["ue5"] >= UE5_SOFT_OBJECT_PATHS:
        if s["soft_count"] == 0 and s["soft_offset"] == 0:
            score += 2
        elif 0 < s["soft_offset"] < size:
            score += 2
        else:
            score -= 2
    ec, eo = s["export_count"], s["export_offset"]
    if 0 < ec <= 200000 and 32 <= eo < size:
        score += 2
        try:
            head = _read_exports_head(data, s, names, limit=1)
            if head:
                ex = head[0]
                if ex["serial_size"] >= 0 and 0 <= ex["serial_offset"] <= size:
                    score += 2
                if ex["serial_offset"] == size:
                    score += 2          # 熟包常见：导出数据正好接在 uasset 尾部
                if ex["name"] in names:
                    score += 1
        except Exception:
            score -= 2
    elif ec > 0:
        score -= 3
    return score


def detect_profile(data: bytes) -> tuple[int, int, dict | None]:
    """unversioned 包：按候选引擎版本试解，取自洽度最高的画像。"""
    best: tuple[int, int, dict] | None = None
    best_score = -99
    for ue4, ue5 in PROFILES:
        try:
            s = _read_summary(data, ue4, ue5 if ue5 else None)
            if not _sane(s, len(data)):
                continue
            names = _read_names(data, s)
            if s["name_count"] and len(names) < s["name_count"]:
                continue
            if not names:
                continue
            ok = sum(1 for n in names[:24] if n and len(n) < 200 and n.isprintable())
            if ok < max(1, min(len(names), 24) - 2):
                continue
            score = _score_profile(data, s, names)
            if score > best_score:
                best_score = score
                best = (ue4, ue5, s)
        except Exception:
            continue
    if best is None:
        return 0, 0, None
    ue4, ue5, s = best
    s["_names_preview"] = (s.get("_names_preview") or [])
    return ue4, ue5, s


def parse_uasset(data: bytes, with_names: bool = False, ue4: int | None = None,
                 ue5: int | None = None) -> dict:
    """解析 uasset 包头，返回结构化信息。"""
    s = _read_summary(data, ue4, ue5)
    if not _sane(s, len(data)) or s["stored_ue4"] == 0:
        d4, d5, ds = detect_profile(data)
        if ds is None:
            raise UAssetError("包头解析失败（unversioned 包且找不到匹配的引擎版本画像）")
        s = ds
    names = _read_names(data, s) if s["name_count"] else []
    imports = _read_imports(data, s, names) if names and s["import_count"] else []
    exports = _read_exports_head(data, s, names) if names and s["export_count"] else []
    cls = _resolve_class(exports[0] if exports else None, imports)
    info = {
        "ue4_version": s["ue4"], "ue5_version": s["ue5"],
        "engine": f"UE5 (ue5v{s['ue5']})" if s["ue5"] else f"UE4 (v{s['ue4']})",
        "unversioned": s["unversioned"], "folder": s["folder"], "flags": s["flags"],
        "name_count": s["name_count"], "import_count": s["import_count"],
        "export_count": s["export_count"],
        "primary_export": exports[0]["name"] if exports else "",
        "class": cls,
    }
    if with_names:
        info["names"] = names[:5000]
        info["imports"] = imports[:2000]
        info["exports"] = exports
        info["summary"] = {k: v for k, v in s.items() if not k.startswith("_")}
    return info

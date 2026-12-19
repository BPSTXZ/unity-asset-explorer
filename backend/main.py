"""Asset Explorer — 游戏资源自动识别/提取/预览/导出 本地服务。"""
from __future__ import annotations

import io
import gc
import hashlib
import json
import math
import os
import re
import shutil
import string
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

import UnityPy
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .detectors import detect, _is_unity_bundle, is_unity_data_name
from .parsers.unity_parser import ScanJob
from .exporters.gltf import mesh_to_glb, animation_to_glb, animation_info, humanoid_export
from .exporters.character import (character_to_glb, mesh_to_glb_textured, character_bone_crc,
                                  character_parts, character_materials, mesh_materials)
from .exporters.model3d import (glb_to_3mf, glb_to_obj, glb_world_meshes, meshes_to_glb,
                                obj_text_to_mm, plan_subdiv, subdivide_meshes)
from .exporters.glb_merge import merge_glb
from .ue.index import UEScanJob, get_saved_key as ue_saved_key
from .ue.pak import (PakSet as UEPakSet, find_paks as ue_find_paks,
                     oodle_path as ue_oodle_path, probe_paks as ue_probe_paks)
from .ue.uasset import parse_uasset as ue_parse_uasset
from .ue.exporter import UEExportJob
from .paths import CACHE_DIR, EXPORT_DIR, FRONTEND_DIR
from . import glossary
from . import translate
from . import modguide

CACHE_DIR.mkdir(exist_ok=True, parents=True)
DEFAULT_EXPORT_DIR = EXPORT_DIR

app = FastAPI(title="Asset Explorer")


@app.middleware("http")
async def no_cache_frontend(request, call_next):
    resp = await call_next(request)
    p = request.url.path
    if p == "/" or p.endswith((".html", ".js", ".css")):
        # 前端更新后避免浏览器沿用旧缓存（仍可用 ETag 协商 304）
        resp.headers["Cache-Control"] = "no-cache"
    return resp

_state = {
    "detect": None,
    "pending": None,       # 刚识别但尚未扫描的项目（不覆盖当前项目的识别信息）
    "scan": None,          # ScanJob（Unity）/ UEScanJob（Unreal）
    "scan_path": None,     # 当前资源项目路径
    "assets": [],          # 扫描清单快照（仅元数据）
    "export": None,        # ExportJob
    "keyparam_job": None,  # KeyParamJob
    "keyparams": [],       # 关键参数识别结果
    "mode": "unity",       # unity | unreal
    "ue_key": "",          # 当前 UE 项目用到的 AES 密钥（仅内存）
}

def _instance_tag() -> str:
    """实例标识：同一份 .cache 被多个端口同时跑时，项目列表与会话各存各的，避免互相覆盖。"""
    tag = (os.environ.get("AE_INSTANCE") or "").strip()
    if tag:
        return re.sub(r"[^0-9A-Za-z_-]", "", tag) or "custom"
    argv = sys.argv[1:]
    port = ""
    for i, a in enumerate(argv):
        if a in ("--port", "-p") and i + 1 < len(argv):
            port = argv[i + 1]
        elif a.startswith("--port="):
            port = a.split("=", 1)[1]
    return f"p{port}" if port.isdigit() else "default"


INSTANCE = _instance_tag()


def _instance_file(name: str) -> Path:
    """按实例分文件；首次启动时从旧版共享文件迁移过来（复制，不删原文件）。"""
    p = CACHE_DIR / f"{name}-{INSTANCE}.json"
    legacy = CACHE_DIR / f"{name}.json"
    if not p.exists() and legacy.exists():
        try:
            p.write_bytes(legacy.read_bytes())
        except OSError:
            pass
    return p


SESSION_FILE = _instance_file("session")


def _is_unreal() -> bool:
    """当前是否 UE 项目：以最近一次识别结果为准，失败再退回模式标记。"""
    eng = (_state["detect"] or {}).get("engine")
    if eng:
        return eng == "unreal"
    return _state["mode"] == "unreal"


def _save_session():
    """只存“上次打开哪个项目 / 识别结果”，资源清单交给 manifests，别把几十万条资源塞进会话。"""
    try:
        SESSION_FILE.write_text(json.dumps(
            {"detect": _state["detect"], "scan_path": _state["scan_path"],
             "mode": _state["mode"], "saved_at": time.time()}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _restore_session():
    try:
        d = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
        _state["detect"] = d.get("detect")
        _state["scan_path"] = d.get("scan_path")
        _state["mode"] = d.get("mode") or "unity"
        if isinstance(d.get("assets"), list):        # 旧版会话里可能内联着清单，忽略
            _state["assets"] = []
    except (OSError, ValueError):
        pass
    # 清单从 manifests 读（旧版会话内联 assets，体积可达数百 MB）
    if _state["scan_path"] and not _state["assets"]:
        mf = _load_manifest(_state["scan_path"])
        if mf and mf.get("assets"):
            _state["assets"] = mf["assets"]
            if not _state["detect"]:
                _state["detect"] = mf.get("detect")
        elif not mf:
            ua = _load_ue_saved_assets(_state["scan_path"])
            if ua:
                _state["assets"] = ua


# _restore_session() 在清单读写函数定义之后调用（见 _load_manifest 之后）

# ---------- 项目历史（项目中心初始界面：已打开过的项目 + 识别状态） ----------
PROJECTS_FILE = _instance_file("projects")
_projects: list[dict] = []
_proj_lock = threading.Lock()
_projects_mtime = 0.0


def _norm_path(p: str) -> str:
    return os.path.normpath((p or "").strip().strip('"')).lower()


_EXISTS_CACHE: dict[str, tuple[float, bool]] = {}


def _path_exists(p: str) -> bool:
    """路径是否还在（游戏被删 / 移动后用来提示）。5 秒短缓存，避免列项目时反复打慢盘。"""
    p = (p or "").strip().strip('"')
    if not p:
        return False
    now = time.time()
    hit = _EXISTS_CACHE.get(p)
    if hit and now - hit[0] < 5.0:
        return hit[1]
    try:
        ok = os.path.exists(p)
    except OSError:
        ok = False
    if len(_EXISTS_CACHE) > 500:
        _EXISTS_CACHE.clear()
    _EXISTS_CACHE[p] = (now, ok)
    return ok


def _load_projects():
    global _projects, _projects_mtime
    try:
        _projects = json.loads(PROJECTS_FILE.read_text(encoding="utf-8")) or []
        _projects_mtime = PROJECTS_FILE.stat().st_mtime
    except (OSError, ValueError):
        _projects = []


def _reload_projects_if_stale():
    """两个实例（或多次启动）各有一份内存副本，落盘前先按 mtime 对齐，避免覆盖对方的改名。"""
    try:
        m = PROJECTS_FILE.stat().st_mtime
    except OSError:
        return
    if m == _projects_mtime:
        return
    with _proj_lock:
        _load_projects()


def _save_projects():
    global _projects_mtime
    try:
        PROJECTS_FILE.write_text(json.dumps(_projects, ensure_ascii=False), encoding="utf-8")
        _projects_mtime = PROJECTS_FILE.stat().st_mtime
    except OSError:
        pass


def _find_project(path: str) -> dict | None:
    key = _norm_path(path)
    for p in _projects:
        if _norm_path(p.get("path", "")) == key:
            return p
    return None


def _upsert_project(path: str, **fields):
    if not path:
        return
    _reload_projects_if_stale()
    with _proj_lock:
        p = _find_project(path)
        if p is None:
            p = {"path": path, "name": Path(path).name or path,
                 "orig_name": Path(path).name or path,
                 "scan_state": "idle", "asset_count": 0}
            _projects.append(p)
        elif not p.get("orig_name"):
            p["orig_name"] = Path(path).name or path
        p.update(fields)
        p["last_opened"] = time.time()
        _save_projects()


def _set_project_scan(path: str, scan_state: str, asset_count: int | None = None):
    _reload_projects_if_stale()
    with _proj_lock:
        p = _find_project(path)
        if p is None:
            return
        p["scan_state"] = scan_state
        if asset_count is not None:
            p["asset_count"] = asset_count
        _save_projects()


def _forget_project(path: str):
    _reload_projects_if_stale()
    with _proj_lock:
        key = _norm_path(path)
        _projects[:] = [p for p in _projects if _norm_path(p.get("path", "")) != key]
        _save_projects()


_load_projects()

# 启动时若已有恢复的会话但无历史记录，补一条，保证项目中心能看到当前项目
if _state["scan_path"] and _find_project(_state["scan_path"]) is None:
    _det = _state["detect"] or {}
    _upsert_project(_state["scan_path"],
                    engine=_det.get("engine"), engine_label=_det.get("engine_label"),
                    unity_version=_det.get("unity_version"),
                    scripting_backend=_det.get("scripting_backend"),
                    supported=_det.get("supported", False),
                    asset_file_count=len(_det.get("asset_files") or []),
                    scan_state="done" if _state["assets"] else "idle",
                    asset_count=len(_state["assets"]))

# ---------- 按项目清单缓存（切换项目免重扫，除非用户移除） ----------
MANIFEST_DIR = CACHE_DIR / "manifests"
MANIFEST_DIR.mkdir(exist_ok=True)


def _manifest_file(path: str) -> Path:
    return MANIFEST_DIR / (hashlib.md5(_norm_path(path).encode("utf-8")).hexdigest()[:16] + ".json")


# 清单 v2：列式 + 字符串字典（同一 bundle 路径重复几十万次，字典化后体积约为旧的 1/5）
MANIFEST_VERSION = 2
MANIFEST_COLS = ["id", "type", "name", "path_id", "file", "file_path", "cab",
                 "container", "size", "extra", "zh"]
MANIFEST_DICT_COLS = ("type", "file", "file_path", "cab")
_MANIFEST_DEFAULTS = {"id": 0, "type": "", "name": "", "path_id": 0, "file": "",
                      "file_path": "", "cab": "", "container": "", "size": 0,
                      "extra": None, "zh": None}


def _save_manifest(path: str | None = None, assets: list | None = None):
    path = path or _state["scan_path"]
    assets = assets if assets is not None else _state["assets"]
    if not path or not assets:
        return
    try:
        counts: dict[str, int] = {}
        dicts: dict[str, list] = {c: [] for c in MANIFEST_DICT_COLS}
        maps: dict[str, dict] = {c: {} for c in MANIFEST_DICT_COLS}
        rows = []
        for a in assets:
            counts[a["type"]] = counts.get(a["type"], 0) + 1
            row = []
            for c in MANIFEST_COLS:
                v = a.get(c)
                if c in dicts:
                    s = "" if v is None else str(v)
                    m = maps[c]
                    idx = m.get(s)
                    if idx is None:
                        idx = m[s] = len(dicts[c])
                        dicts[c].append(s)
                    row.append(idx)
                else:
                    row.append(v)
            more = {k: v for k, v in a.items() if k not in MANIFEST_COLS}
            if more:
                row.append(more)
            rows.append(row)
        payload = {"v": MANIFEST_VERSION, "detect": _state["detect"], "scan_path": path,
                   "cols": MANIFEST_COLS, "dicts": dicts, "rows": rows,
                   "type_counts": counts, "saved_at": time.time()}
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        _manifest_file(path).write_text(raw, encoding="utf-8")
    except OSError:
        pass


def _decode_manifest(d: dict) -> list[dict]:
    """v2 列式 → 资源字典列表；旧格式（assets 数组）原样返回。"""
    if d.get("v") != MANIFEST_VERSION:
        return d.get("assets") or []
    cols = d.get("cols") or MANIFEST_COLS
    dicts = d.get("dicts") or {}
    out = []
    for row in d.get("rows") or []:
        a = {}
        for i, c in enumerate(cols):
            v = row[i] if i < len(row) else _MANIFEST_DEFAULTS.get(c)
            if c in MANIFEST_DICT_COLS:
                lst = dicts.get(c) or []
                v = lst[v] if isinstance(v, int) and 0 <= v < len(lst) else ""
            a[c] = v
        if len(row) > len(cols) and isinstance(row[len(cols)], dict):
            a.update(row[len(cols)])
        if not a.get("extra"):
            a["extra"] = {}
        out.append(a)
    return out


def _load_manifest(path: str) -> dict | None:
    try:
        d = json.loads(_manifest_file(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(d, dict) and d.get("v") == MANIFEST_VERSION:
        d["assets"] = _decode_manifest(d)
        d.pop("rows", None)
        d.pop("dicts", None)
    elif isinstance(d, dict):
        d["_legacy"] = True      # 旧格式（整份 dict 数组），打开时顺手转存成 v2 列式
    return d


def _load_ue_saved_assets(path: str) -> list[dict] | None:
    """UE 项目用它自己的 ue_<hash>.json 清单恢复（与 Unity 的 <hash>.json 分开）。"""
    try:
        from .ue.index import load_manifest as ue_load_manifest
        paks = ue_find_paks(path)
        if not paks:
            return None
        return ue_load_manifest(path, paks) or None
    except Exception:
        return None


_restore_session()


# ---------- 收藏（别名仅用于个人辨识，与原命名分离，不参与任何解析/导出） ----------
FAVORITES_FILE = CACHE_DIR / "favorites.json"
_favorites: list[dict] = []
_fav_lock = threading.Lock()


def _asset_key(meta: dict) -> str:
    return f'{meta["file_path"]}|{meta.get("cab", "")}|{meta["path_id"]}|{meta["type"]}'


def _load_favorites():
    global _favorites
    try:
        _favorites = json.loads(FAVORITES_FILE.read_text(encoding="utf-8")) or []
    except (OSError, ValueError):
        _favorites = []


def _save_favorites():
    try:
        FAVORITES_FILE.write_text(json.dumps(_favorites, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


_load_favorites()


def _resolve_favorites() -> list[dict]:
    """把收藏按稳定键映射回当前扫描清单，附上当前 aid 与完整元数据。"""
    index = {_asset_key(a): a for a in _state["assets"]}
    out = []
    for f in _favorites:
        a = index.get(f["key"])
        if a is None:
            continue
        item = dict(a)
        item["alias"] = f.get("alias") or a["name"]
        item["fav_key"] = f["key"]
        item["added"] = f.get("added", "")
        out.append(item)
    return out

# 按需加载的 UnityPy 环境 LRU 缓存，避免常驻全部文件解析对象
_env_cache: OrderedDict[str, object] = OrderedDict()
_env_lock = threading.Lock()
_ENV_CACHE_MAX = 6


def _load_env(file_path: str):
    with _env_lock:
        if file_path in _env_cache:
            _env_cache.move_to_end(file_path)
            return _env_cache[file_path]
    env = UnityPy.load(file_path)
    with _env_lock:
        _env_cache[file_path] = env
        while len(_env_cache) > _ENV_CACHE_MAX:
            _env_cache.popitem(last=False)
    return env


# 贴图材质常分布在依赖 bundle 中（外部 PPtr），需递归加载依赖才能解析。
_env_deps_cache: OrderedDict[str, object] = OrderedDict()
_ENV_DEPS_MAX = 3


def _streaming_base(file_path: str) -> Path:
    p = Path(file_path).parent
    for anc in (p, *p.parents):
        if anc.name.lower() == "streamingassets":
            return anc
    return p


def _load_env_deps(file_path: str):
    key = os.path.normpath(file_path)
    with _env_lock:
        if key in _env_deps_cache:
            _env_deps_cache.move_to_end(key)
            return _env_deps_cache[key]
    env = UnityPy.load(file_path)
    base = _streaming_base(file_path)
    seen: set = set()
    loaded = {key}
    for _ in range(8):
        new = []
        for r in env.objects:
            if r.type.name != "AssetBundle":
                continue
            try:
                deps = r.read().m_Dependencies or []
            except Exception:
                continue
            for d in deps:
                if d in seen:
                    continue
                seen.add(d)
                p = os.path.normpath(str(base / (d + ".dat")))
                if p not in loaded and os.path.exists(p):
                    loaded.add(p)
                    new.append(p)
        if not new or len(loaded) > 80:
            break
        for p in new:
            try:
                env.load_file(p)
            except Exception:
                pass
    with _env_lock:
        _env_deps_cache[key] = env
        while len(_env_deps_cache) > _ENV_DEPS_MAX:
            _env_deps_cache.popitem(last=False)
    return env


def _safe_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "unnamed"


def _get_reader(aid: int, deps: bool = False):
    if aid < 0 or aid >= len(_state["assets"]):
        raise HTTPException(404, "资源不存在，请先扫描")
    meta = _state["assets"][aid]
    env = _load_env_deps(meta["file_path"]) if deps else _load_env(meta["file_path"])
    for reader in env.objects:
        # path_id 仅在单个 CAB 子文件内唯一，需联合 CAB 名定位
        if reader.path_id == meta["path_id"] and \
                getattr(reader.assets_file, "name", "") == meta.get("cab", ""):
            return meta, reader
    raise HTTPException(404, "资源定位失败")


# ---------- 请求模型 ----------

class PathReq(BaseModel):
    path: str


class RenameReq(BaseModel):
    path: str = ""
    name: str = ""


class ScanReq(BaseModel):
    path: str | None = None
    files: list[str] | None = None
    aes_key: str = ""          # Unreal 加密 pak 的 AES-256 密钥（64 位十六进制）


class ExportReq(BaseModel):
    ids: list[int]
    out_dir: str | None = None
    mesh_formats: list[str] = ["glb", "obj"]
    subdiv: int = 0       # 细分等级：0=原始，1/2/3 → 面数 ×4/×16/×64（仅 OBJ/3MF）
    smooth: bool = True   # True=Loop 平滑细分；False=线性细分（保留棱角）
    part_levels: dict[str, int] | None = None  # 角色部件级细分 {"cab:pid": 等级}，优先于 subdiv
    # 预览里的可见性/材质改动，按资源 id 传：{"<aid>": {"exclude": [...部件id], "hide": [...材质id], "swap": {材质id: {id, name}}}}
    edits: dict[str, dict] | None = None
    ue_json: bool = False   # UE：同时导出包头解析的 JSON 附带说明


class AssetIdsReq(BaseModel):
    ids: list[int] = []


# ---------- 目录浏览（文件夹 / 文件选择） ----------

# 选择器中「资源文件」判定：安卓容器 + Unity bundle + ZIP 系容器 + Unreal/Godot（识别但暂不支持解析）
SELECTABLE_FILE_EXTS = {
    ".apk", ".obb", ".assets", ".unity3d", ".bundle", ".unityweb",
    ".dat", ".bytes", ".bin", ".resource", ".ress",
    ".split0", ".split1", ".split2", ".split3",
    ".zip", ".aab", ".xapk", ".apks", ".ipa",
    ".pak", ".utoc", ".ucas", ".pck",
}


@app.get("/api/fs/list")
def api_fs_list(path: str | None = None, all: bool = True):
    if not path:
        drives = []
        for letter in string.ascii_uppercase:
            d = Path(f"{letter}:\\")
            if d.exists():
                drives.append({"name": f"{letter}:", "path": str(d), "type": "drive"})
        return {"path": None, "parent": None, "entries": drives}
    p = Path(path)
    if not p.exists() or not p.is_dir():
        raise HTTPException(404, "目录不存在")
    entries = []
    try:
        for child in sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name.lower())):
            if child.name.startswith("$") or child.name in ("System Volume Information",):
                continue
            if child.is_dir():
                entries.append({"name": child.name, "path": str(child), "type": "dir"})
            elif child.is_file():
                ext = child.suffix.lower()
                # 无扩展名文件：UnityFS 魔数 或 已知 Unity 数据文件名（level*/globalgamemanagers 等 SerializedFile）
                resource = ext in SELECTABLE_FILE_EXTS or (
                    ext == "" and (_is_unity_bundle(child) or is_unity_data_name(child.name)))
                if all or resource:
                    entries.append({"name": child.name, "path": str(child),
                                    "type": "file", "resource": resource})
    except PermissionError:
        pass
    return {"path": str(p), "parent": str(p.parent) if p.parent != p else None,
            "entries": entries}


# ---------- 识别 / 扫描 ----------

@app.post("/api/detect")
def api_detect(req: PathReq):
    raw = req.path.strip().strip('"')
    result = detect(raw)
    _state["pending"] = result
    cur = _state["scan_path"]
    same = cur and _norm_path(cur) == _norm_path(result.get("root") or raw)
    if same or not cur:
        _state["detect"] = result
    if result.get("engine") == "unreal":
        # UE 项目：补上 pak 列表、已保存的密钥与容器探测结果，供前端提示
        paks = ue_find_paks(result.get("root") or raw)
        result["paks"] = paks
        saved = ue_saved_key(result.get("root") or raw)
        result["has_key"] = bool(saved)
        result["oodle"] = bool(ue_oodle_path())
        result["oodle_path"] = ue_oodle_path() or ""
        if saved:
            _state["ue_key"] = saved
        probe = ue_probe_paks(paks[:8], saved)
        result["pak_ok"] = probe["ok"]
        result["pak_error"] = probe["error"]
        result["encrypted"] = probe["encrypted"]
        result["pak_versions"] = probe["versions"]
        if probe["error"]:
            result.setdefault("notes", []).append(probe["error"])
    if result.get("engine"):
        _upsert_project(result.get("root") or raw,
                        engine=result.get("engine"), engine_label=result.get("engine_label"),
                        unity_version=result.get("unity_version"),
                        scripting_backend=result.get("scripting_backend"),
                        supported=result.get("supported", False),
                        container_files=result.get("container_files") or [],
                        asset_file_count=len(result.get("asset_files") or []))
    return result


@app.post("/api/scan")
def api_scan(req: ScanReq):
    files = req.files
    if not files:
        det = _state["pending"] or _state["detect"]
        if req.path:
            det = detect(req.path.strip().strip('"'))
            _state["detect"] = det
            _state["pending"] = det
        else:
            _state["detect"] = det
            _state["pending"] = det
        if not det or not det.get("asset_files"):
            raise HTTPException(400, "请先识别引擎或指定资源文件")
        if det.get("engine") == "unreal":
            root = det.get("root") or req.path or ""
            key = (req.aes_key or "").strip() or ue_saved_key(root)
            _state["ue_key"] = key
            _state["mode"] = "unreal"
            _state["scan"] = UEScanJob(root, key)
            _state["assets"] = []
            _state["scan_path"] = root
            _upsert_project(root, scan_state="scanning", asset_count=0)
            return {"started": True, "total_files": 0, "engine": "unreal",
                    "need_key": bool(det.get("encrypted")) and not key,
                    "pak_versions": det.get("pak_versions") or [],
                    "oodle": bool(ue_oodle_path())}
        if det.get("engine") != "unity":
            raise HTTPException(400, f"暂不支持 {det.get('engine_label')} 的解析")
        files = det["asset_files"]
    _state["mode"] = "unity"
    _state["detect"] = det
    _state["pending"] = None
    _state["scan"] = ScanJob(files)
    _state["assets"] = []
    if req.files:
        _state["scan_path"] = req.path or str(Path(files[0]).parent)
    else:
        _state["scan_path"] = (det or {}).get("root") or req.path
    _upsert_project(_state["scan_path"], scan_state="scanning", asset_count=0)
    with _env_lock:
        _env_cache.clear()
    return {"started": True, "total_files": len(files)}


@app.get("/api/scan/status")
def api_scan_status():
    job: ScanJob | None = _state["scan"]
    if job is None:
        if _state["assets"]:
            counts: dict[str, int] = {}
            for a in _state["assets"]:
                counts[a["type"]] = counts.get(a["type"], 0) + 1
            return {"state": "done", "restored": True, "done_files": 0, "total_files": 0,
                    "asset_count": len(_state["assets"]), "type_counts": counts, "error": None}
        return {"state": "idle"}
    st = job.status()
    if st["state"] != getattr(job, "_proj_state", None):
        job._proj_state = st["state"]
        if st["state"] in ("done", "paused"):
            _set_project_scan(_state["scan_path"], st["state"], st["asset_count"])
        elif st["state"] == "error":
            _set_project_scan(_state["scan_path"], "idle")
    if st["asset_count"] and (st["state"] == "done" or len(_state["assets"]) < st["asset_count"]):
        _state["assets"] = job.snapshot()
    if st["state"] == "done" and not getattr(job, "_session_saved", False):
        job._session_saved = True
        _save_session()
        if _state["mode"] == "unity":
            _save_manifest()
    return st


@app.post("/api/scan/pause")
def api_scan_pause():
    job: ScanJob | None = _state["scan"]
    if job is None:
        raise HTTPException(400, "无扫描任务")
    job.pause()
    return {"state": job.state}


@app.post("/api/scan/resume")
def api_scan_resume():
    job: ScanJob | None = _state["scan"]
    if job is None:
        raise HTTPException(400, "无扫描任务")
    job.resume()
    return {"state": job.state}


def _clear_preview_caches(path: str = ""):
    """清预览缓存。给了 path 只清该项目的 previews/<指纹>；不给则清全部项目。"""
    if path:
        shutil.rmtree(PREVIEW_DIR / _proj_tag(path), ignore_errors=True)
    else:
        shutil.rmtree(PREVIEW_DIR, ignore_errors=True)
        PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    globals()["_preview_bytes"] = -1


def _release_current():
    """停止当前项目后台任务并释放内存/编辑态，但保留各项目磁盘缓存与历史。"""
    for key in ("scan", "export", "keyparam_job"):
        job = _state.get(key)
        if job is not None:
            job.cancel()
    for job in _clip_jobs.values():
        job.cancel()
    _clip_jobs.clear()
    with _env_lock:
        _env_cache.clear()
        _env_deps_cache.clear()
    with _edit_lock:
        _edit_envs.clear()
        _edit_pending.clear()
    _state.update(scan=None, export=None, keyparam_job=None, keyparams=[])
    try:
        KEYPARAMS_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    # 预览缓存已按项目分目录，切项目不再删除（下次回来直接复用），只清内存
    gc.collect()


@app.post("/api/project/remove")
def api_project_remove():
    """移除当前项目：停止任务、清清单与该项目缓存（manifest/容器/预览），保留其它项目与收藏。"""
    path = _state["scan_path"] or (_state["detect"] or {}).get("root")
    det = _state["detect"]
    _release_current()
    _state.update(detect=None, scan_path=None, assets=[])
    _clear_disk_caches(det, path)
    if path:
        _manifest_file(path).unlink(missing_ok=True)
    _forget_project(path)
    return {"removed": True}


def _clear_disk_caches(det=None, path: str = ""):
    """删除可再生缓存：该项目预览、该项目解包容器、会话；保留收藏与其它项目。"""
    _clear_preview_caches(path)
    containers = CACHE_DIR / "containers"
    if det and det.get("container_files"):
        for c in det["container_files"]:
            shutil.rmtree(containers / Path(c).stem, ignore_errors=True)
    elif not path:
        shutil.rmtree(containers, ignore_errors=True)
        if containers.exists():  # 句柄延迟释放时重试
            gc.collect()
            shutil.rmtree(containers, ignore_errors=True)
    try:
        SESSION_FILE.unlink(missing_ok=True)
        KEYPARAMS_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _load_ue_saved_assets(path: str) -> list[dict] | None:
    """UE 项目用它自己的 ue_<hash>.json 清单恢复（与 Unity 的 <hash>.json 分开）。"""
    try:
        from .ue.index import load_manifest as ue_load_manifest
        paks = ue_find_paks(path)
        if not paks:
            return None
        return ue_load_manifest(path, paks) or None
    except Exception:
        return None


@app.post("/api/project/open")
def api_project_open(req: PathReq):
    """打开项目：有清单缓存则即时恢复（免重扫），否则 restored=False 走识别+扫描。"""
    path = req.path.strip().strip('"')
    key = _norm_path(path)
    if not _path_exists(path):
        # 游戏本体已被删除 / 移动：别拿旧缓存假装能打开，交给前端问要不要移除
        return {"restored": False, "missing": True, "path": path}
    cur = _state["scan_path"]
    if cur and _norm_path(cur) == key and _state["assets"]:
        mf = _load_manifest(path) or {}
        if not _state["detect"] or _norm_path((_state["detect"] or {}).get("root") or "") != key:
            _state["detect"] = mf.get("detect")
        _state["mode"] = "unreal" if (_state["detect"] or {}).get("engine") == "unreal" else "unity"
        _state["pending"] = None
        if mf.get("_legacy"):
            threading.Thread(target=_save_manifest,
                             args=(_state["scan_path"], list(_state["assets"])), daemon=True).start()
        return {"restored": True, "already": True, "asset_count": len(_state["assets"])}
    mf = _load_manifest(path)
    if mf and mf.get("assets"):
        _release_current()
        _state["detect"] = mf.get("detect")
        _state["scan_path"] = mf.get("scan_path") or path
        _state["assets"] = mf.get("assets") or []
        _state["mode"] = "unreal" if (_state["detect"] or {}).get("engine") == "unreal" else "unity"
        _state["pending"] = None
        _upsert_project(_state["scan_path"], scan_state="done", asset_count=len(_state["assets"]))
        _save_session()
        if mf.get("_legacy"):
            threading.Thread(target=_save_manifest, args=(_state["scan_path"], list(_state["assets"])), daemon=True).start()   # 旧清单转存 v2（体积约 1/5）
        return {"restored": True, "asset_count": len(_state["assets"])}
    if cur and _norm_path(cur) != key:
        _release_current()
        _state.update(detect=None, scan_path=None, assets=[])
    # Unity 清单没有；若是 UE 项目，用 ue_<hash>.json 清单恢复（免重扫；Unity 目录没有 pak，直接跳过）
    ua = _load_ue_saved_assets(path)
    if ua:
        d = detect(path)
        _state.update(detect=d, scan_path=path, assets=ua, pending=None, mode="unreal")
        _state["ue_key"] = ue_saved_key(path)
        _upsert_project(path, scan_state="done", asset_count=len(ua))
        _save_session()
        return {"restored": True, "asset_count": len(ua), "engine": "unreal"}
    return {"restored": False}


@app.get("/api/session")
def api_session():
    det = _state["detect"] or {}
    path = _state["scan_path"] or det.get("root")
    if not path:
        return {"active": False}
    _reload_projects_if_stale()
    p = _find_project(path)
    return {"active": True, "path": path,
            "exists": _path_exists(path),
            "name": (p or {}).get("name") or Path(path).name or path,
            "orig_name": (p or {}).get("orig_name") or Path(path).name or path,
            "engine": det.get("engine") or _state["mode"],
            "engine_label": det.get("engine_label"), "unity_version": det.get("unity_version"),
            "scripting_backend": det.get("scripting_backend"),
            "asset_file_count": len(det.get("asset_files") or []),
            "supported": det.get("supported", False),
            "oodle": bool(ue_oodle_path()),
            "has_key": bool(_state["ue_key"]),
            "asset_count": len(_state["assets"])}


@app.get("/api/projects")
def api_projects():
    """项目中心：历史项目 + 识别状态（当前项目附带实时扫描进度）。"""
    cur = _state["scan_path"] or (_state["detect"] or {}).get("root")
    curkey = _norm_path(cur) if cur else None
    job: ScanJob | None = _state["scan"]
    _reload_projects_if_stale()
    with _proj_lock:
        items = sorted(_projects, key=lambda p: p.get("last_opened", 0), reverse=True)
    out = []
    for p in items:
        d = dict(p)
        d.setdefault("orig_name", Path(d.get("path", "")).name or d.get("path", ""))
        d.setdefault("name", d["orig_name"])
        d["current"] = curkey is not None and _norm_path(p.get("path", "")) == curkey
        d["exists"] = _path_exists(d.get("path", ""))
        if d["current"]:
            if job is not None:
                st = job.status()
                d["scan_state"] = {"running": "scanning", "paused": "paused",
                                   "done": "done"}.get(st["state"], d.get("scan_state"))
                d["asset_count"] = st["asset_count"] or d.get("asset_count", 0)
                d["done_files"] = st["done_files"]
                d["total_files"] = st["total_files"]
            elif _state["assets"]:
                d["scan_state"] = "done"
                d["asset_count"] = len(_state["assets"])
        out.append(d)
    return {"projects": out}


@app.post("/api/projects/remove")
def api_projects_remove(req: PathReq):
    """从项目中心移除一条历史记录（不清理当前会话）。"""
    _forget_project(req.path)
    return {"removed": True}


class ForgetReq(BaseModel):
    path: str = ""
    purge: bool = True


@app.post("/api/projects/forget")
def api_projects_forget(req: ForgetReq):
    """移除一条已失效项目：删注册表记录，并顺手清掉它的扫描清单（缓存目录整个项目级容器不动）。

    只针对「游戏本体已被删除」的场景；当前会话仍由 /api/project/remove 负责释放。
    """
    path = (req.path or "").strip().strip('"')
    if not path:
        raise HTTPException(400, "未指定项目")
    _forget_project(path)
    if req.purge:
        try:
            _manifest_file(path).unlink(missing_ok=True)
        except OSError:
            pass
    return {"removed": True, "path": path}


@app.post("/api/projects/rename")
def api_projects_rename(req: RenameReq):
    """自定义项目显示名（只改展示名，不动磁盘目录）。空名或与原名相同则恢复默认。"""
    path = (req.path or _state["scan_path"] or (_state["detect"] or {}).get("root") or "").strip()
    if not path:
        raise HTTPException(400, "未指定项目")
    orig = Path(path).name or path
    name = (req.name or "").strip()[:60]
    if not name or name == orig:
        name = orig
    _reload_projects_if_stale()
    with _proj_lock:
        p = _find_project(path)
        if p is None:
            p = {"path": path, "name": orig, "orig_name": orig,
                 "scan_state": "idle", "asset_count": 0}
            _projects.append(p)
        p.setdefault("orig_name", orig)
        p["name"] = name
        _save_projects()
        out = {"name": p["name"], "orig_name": p["orig_name"], "path": path}
    return {"ok": True, **out}


# 项目目录名里的噪声词 / 版本号 / 平台名：翻译前先剔掉，免得译出「胜利」这种尾巴
_PROJ_NOISE = {
    "the", "a", "an", "and", "of", "for",
    "win", "windows", "win32", "win64", "x86", "x64", "pc", "mac", "macos", "linux",
    "android", "ios", "apk", "apks", "xapk", "obb", "exe", "zip", "rar", "7z", "ipa",
    "demo", "ver", "version", "v", "final", "full", "repack", "cracked", "uncensored",
    "censored", "patch", "update", "setup", "installer", "install", "edition",
    "goty", "gog", "steam", "game", "build", "beta", "alpha", "release", "chs", "eng",
}


def _project_name_core(name: str) -> str:
    """目录名 / 文件名 → 可翻译的核心名：去扩展名、版本号、平台与噪声词。"""
    n = (name or "").strip()
    n = re.sub(r"\.(apk|apks|xapk|obb|zip|rar|7z|ipa|exe|dat|unity3d)$", "", n, flags=re.I)
    n = re.sub(r"[（(\[].*?[)）\]]", " ", n)                  # 括号里的版本 / 汉化说明
    toks = re.split(r"[\s._\-+~,，、]+", n)
    keep = []
    for t in toks:
        if not t:
            continue
        t = re.sub(r"^v(?=\d)", "", t, flags=re.I)
        if re.fullmatch(r"[\d.]+[a-z]?", t, flags=re.I):      # 0.994 / 2.0.3 / 1.13b
            continue
        parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z][a-z]*|[a-z]+|\d+", t)  # 驼峰拆分
        for w in parts:
            if not w or w.isdigit():
                continue
            if w.lower() in _PROJ_NOISE:
                continue
            keep.append(w)
    return " ".join(keep) or (name or "").strip()


class ProjNameZhReq(BaseModel):
    name: str = ""


@app.post("/api/projects/name_zh")
def api_projects_name_zh(req: ProjNameZhReq):
    """项目名一键翻译：复用资源名释义词典（英文 / 拼音同一套拆词），未命中再走已配置的在线翻译。"""
    raw = (req.name or "").strip()[:120]
    if not raw:
        raise HTTPException(400, "未指定名称")
    if re.search(r"[\u4e00-\u9fff]", raw):
        return {"name": raw, "core": raw, "zh": raw}
    core = _project_name_core(raw)
    zh = _name_zh([core], allow_online=True).get(core, "") or ""
    if not zh and core != raw:
        zh = _name_zh([raw], allow_online=True).get(raw, "") or ""
    return {"name": raw, "core": core, "zh": zh}


# ---------- 资源列表索引（按类型 / 小写名称），避免每次请求全表推导 ----------

_asset_index_cache: dict = {}
_asset_order_cache: "OrderedDict[tuple, list[int]]" = OrderedDict()
_asset_order_lock = threading.Lock()
_LOWER_INDEX_LIMIT = 400_000     # 超过这个量级不再额外建小写索引，改为现算，控制内存


def _assets_index() -> dict:
    """给当前清单建 (type -> [下标]) 与 小写 "name\\0container" 数组；清单换了一代就重建。"""
    items = _state["assets"]
    key = (id(items), len(items))
    if _asset_index_cache.get("key") == key:
        return _asset_index_cache
    by_type: dict[str, list[int]] = {}
    lower: list[str] | None = [] if len(items) <= _LOWER_INDEX_LIMIT else None
    for i, a in enumerate(items):
        by_type.setdefault(a["type"], []).append(i)
        if lower is not None:
            lower.append((a.get("name") or "").lower() + "\x00" + (a.get("container") or "").lower())
    _asset_index_cache.clear()
    # 记住 items 引用：避免旧清单被回收后 id 被新清单复用，索引误判为同一代
    _asset_index_cache.update({"key": key, "items": items, "by_type": by_type, "lower": lower})
    with _asset_order_lock:
        _asset_order_cache.clear()
    return _asset_index_cache


def _sorted_order(order: list[int], sort: str, desc: bool, scope: tuple = ()) -> list[int]:
    """按 name（忽略大小写）/ size 排序。大列表按 (清单代, 键, 方向, 过滤条件) 缓存，翻页不重复排序。"""
    if not sort or sort not in ("name", "size", "type"):
        return order
    items = _state["assets"]
    big = len(order) > 20000
    ck = (id(items), len(items), sort, desc, scope)
    if big:
        with _asset_order_lock:
            hit = _asset_order_cache.get(ck)
            if hit is not None:
                _asset_order_cache.move_to_end(ck)
                return hit
    if sort == "name":
        keyed = sorted(order, key=lambda i: (items[i].get("name") or "").lower(), reverse=desc)
    elif sort == "type":
        keyed = sorted(order, key=lambda i: (items[i].get("type") or "", (items[i].get("name") or "").lower()),
                       reverse=desc)
    else:
        keyed = sorted(order, key=lambda i: items[i].get("size") or 0, reverse=desc)
    if big:
        with _asset_order_lock:
            _asset_order_cache[ck] = keyed
            while len(_asset_order_cache) > 3:
                _asset_order_cache.popitem(last=False)
    return keyed


@app.get("/api/assets")
def api_assets(type: str | None = None, search: str = "", offset: int = 0, limit: int = 200,
               sort: str = "", dir: int = 1, ids_only: bool = False):
    """资源列表。sort/dir 在后端整体排序，不再只排当前页；ids_only 只回 id（导出当前筛选用）。"""
    items = _state["assets"]
    idx = _assets_index()
    if search:
        s = search.strip().lower()
        low = idx["lower"]
        if low is not None:
            order = [i for i, txt in enumerate(low) if s in txt]
        else:
            order = [i for i, a in enumerate(items)
                     if s in (a.get("name") or "").lower() or s in (a.get("container") or "").lower()]
        if type:
            order = [i for i in order if items[i]["type"] == type]
    elif type:
        order = idx["by_type"].get(type, [])
    else:
        order = range(len(items))
    order = _sorted_order(order if isinstance(order, list) else list(order), sort, dir < 0,
                         (type or "", search.strip().lower()))
    if ids_only:
        return {"total": len(order), "ids": [items[i]["id"] for i in order]}
    page = [items[i] for i in order[offset:offset + max(0, limit)]]
    _attach_zh(page, allow_online=False)   # 列表只走离线词典，保证翻页不卡
    return {"total": len(order), "items": page}


# ---------- CG 画廊（大图候选，复用元数据，无需解码） ----------

def _image_dims(meta: dict) -> tuple[int, int]:
    e = meta.get("extra") or {}
    if meta["type"] == "Sprite":
        r = e.get("rect") or [0, 0]
        return int(r[0]), int(r[1])
    return int(e.get("width", 0)), int(e.get("height", 0))


# 游戏通常把 CG 放进命名含 photos/cg/gallery 等的 bundle（Addressables 常见约定）。
# 按来源 bundle 名识别“游戏判定的 CG”，纯命名启发式，跨游戏通用。
_CG_SOURCE_RE = re.compile(r"(?:^|[_\-./])(photos?|cg|gallery|illust|albums?)(?:[_\-./]|$)", re.I)


def _is_cg_source(meta: dict) -> bool:
    return bool(_CG_SOURCE_RE.search(meta.get("file", "")))


@app.get("/api/gallery")
def api_gallery(min_side: int = 400, search: str = "", offset: int = 0, limit: int = 60,
                cg_only: bool = False):
    cands = []
    s = search.lower()
    cg_available = False
    for a in _state["assets"]:
        if a["type"] not in ("Texture2D", "Sprite"):
            continue
        is_cg = _is_cg_source(a)
        cg_available = cg_available or is_cg
        if cg_only and not is_cg:
            continue
        w, h = _image_dims(a)
        if min_side and min(w, h) < min_side:
            continue
        if s and s not in a["name"].lower() and s not in a.get("container", "").lower():
            continue
        cands.append((w * h, a))
    cands.sort(key=lambda x: -x[0])  # 面积降序：大幅 CG 优先
    page = [a for _, a in cands[offset:offset + limit]]
    _attach_zh(page, allow_online=False)
    return {"total": len(cands), "cg_available": cg_available, "items": page}


# ---------- 收藏 ----------

class FavReq(BaseModel):
    aid: int
    alias: str = ""


class FavKeyReq(BaseModel):
    key: str
    alias: str | None = None


@app.get("/api/favorites")
def api_favorites():
    with _fav_lock:
        items = _resolve_favorites()
    _attach_zh(items, allow_online=False)
    return {"total": len(items), "items": items}


@app.post("/api/favorites")
def api_favorite_add(req: FavReq):
    if req.aid < 0 or req.aid >= len(_state["assets"]):
        raise HTTPException(404, "资源不存在")
    meta = _state["assets"][req.aid]
    alias = req.alias.strip()
    if not alias:
        raise HTTPException(400, "请填写收藏名称")
    if len(alias) > 60:
        raise HTTPException(400, "收藏名称过长（≤60 字）")
    key = _asset_key(meta)
    with _fav_lock:
        for f in _favorites:
            if f["key"] == key:
                f["alias"] = alias  # 已收藏则更新别名
                _save_favorites()
                return {"ok": True, "key": key, "updated": True}
        _favorites.append({
            "key": key, "type": meta["type"], "name": meta["name"],
            "alias": alias, "file_path": meta["file_path"],
            "cab": meta.get("cab", ""), "path_id": meta["path_id"],
            "added": datetime.now().isoformat(timespec="seconds"),
        })
        _save_favorites()
    return {"ok": True, "key": key}


@app.post("/api/favorites/remove")
def api_favorite_remove(req: FavKeyReq):
    with _fav_lock:
        before = len(_favorites)
        _favorites[:] = [f for f in _favorites if f["key"] != req.key]
        _save_favorites()
    return {"ok": True, "removed": before - len(_favorites)}


@app.post("/api/favorites/rename")
def api_favorite_rename(req: FavKeyReq):
    alias = (req.alias or "").strip()
    if not alias:
        raise HTTPException(400, "请填写收藏名称")
    with _fav_lock:
        for f in _favorites:
            if f["key"] == req.key:
                f["alias"] = alias
                _save_favorites()
                return {"ok": True}
    raise HTTPException(404, "收藏不存在")


# ---------- 联动收藏（角色 A/B + 各自动画 + 对位参数） ----------

LINK_FAVS_FILE = CACHE_DIR / "link_favorites.json"
_link_favs: list[dict] = []
_link_fav_lock = threading.Lock()


def _load_link_favs():
    global _link_favs
    try:
        _link_favs = json.loads(LINK_FAVS_FILE.read_text(encoding="utf-8")) or []
    except (OSError, ValueError):
        _link_favs = []


def _save_link_favs():
    try:
        LINK_FAVS_FILE.parent.mkdir(parents=True, exist_ok=True)
        LINK_FAVS_FILE.write_text(json.dumps(_link_favs, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


_load_link_favs()


class LinkFavReq(BaseModel):
    name: str = ""
    a_aid: int
    a_name: str = ""
    a_clip_aid: int | None = None
    a_clip_name: str = ""
    b_aid: int | None = None
    b_name: str = ""
    b_clip_aid: int | None = None
    b_clip_name: str = ""
    gap: float = 1.2
    lift: float = 0.0
    fwd: float = 0.0
    rot: float = 180.0
    textured: bool = True


class LinkFavId(BaseModel):
    id: str
    name: str | None = None


def _asset_key_at(aid: int | None) -> str:
    if aid is None or aid < 0 or aid >= len(_state["assets"]):
        return ""
    return _asset_key(_state["assets"][aid])


def _resolve_link_favs(project_dir: str = "") -> list[dict]:
    """把收藏里的稳定键映射回当前清单；项目/扫描变了则标记不可用。"""
    index = {_asset_key(a): i for i, a in enumerate(_state["assets"])}

    def side(ch_key: str, clip_key: str) -> dict | None:
        ci = index.get(ch_key)
        if ci is None:
            return None
        ch = _state["assets"][ci]
        cp = index.get(clip_key) if clip_key else None
        return {"aid": ci, "name": ch["name"], "type": ch["type"],
                "clip": cp,
                "clip_name": _state["assets"][cp]["name"] if cp is not None else ""}

    out = []
    for f in _link_favs:
        a = side(f.get("a_key", ""), f.get("a_clip_key", ""))
        b = side(f.get("b_key", ""), f.get("b_clip_key", "")) if f.get("b_key") else None
        out.append({
            "id": f["id"], "name": f.get("name") or "未命名联动",
            "a": a, "b": b,
            "a_name": f.get("a_name", ""), "b_name": f.get("b_name", ""),
            "a_clip_name": f.get("a_clip_name", ""), "b_clip_name": f.get("b_clip_name", ""),
            "gap": f.get("gap", 1.2), "lift": f.get("lift", 0.0),
            "fwd": f.get("fwd", 0.0), "rot": f.get("rot", 180.0),
            "textured": f.get("textured", True),
            "project": f.get("project", ""),
            "ok": bool(a),
            "created": f.get("created", 0),
        })
    out.sort(key=lambda x: x.get("created") or 0, reverse=True)
    return out


@app.get("/api/link_favorites")
def api_link_favs():
    with _link_fav_lock:
        items = _resolve_link_favs()
    # 角色名 / 动画名也带中文释义，前端直接展示
    names = []
    for it in items:
        names += [it.get("a_name") or "", it.get("a_clip_name") or "",
                  it.get("b_name") or "", it.get("b_clip_name") or ""]
    zh = _name_zh([n for n in names if n], allow_online=False)
    for it in items:
        it["zh"] = {k: zh.get(k, "") for k in
                    [it.get("a_name"), it.get("a_clip_name"), it.get("b_name"), it.get("b_clip_name")] if k}
    return {"total": len(items), "items": items}


@app.post("/api/link_favorites")
def api_link_fav_add(req: LinkFavReq):
    a_key = _asset_key_at(req.a_aid)
    if not a_key:
        raise HTTPException(404, "A 角色不存在")
    b_key = _asset_key_at(req.b_aid) if req.b_aid is not None else ""
    a_clip_key = _asset_key_at(req.a_clip_aid) if req.a_clip_aid is not None else ""
    b_clip_key = _asset_key_at(req.b_clip_aid) if req.b_clip_aid is not None else ""
    proj = _state.get("scan_path") or ""
    sig = (a_key, a_clip_key, b_key, b_clip_key)
    name = (req.name or "").strip()[:60]
    with _link_fav_lock:
        for f in _link_favs:
            same = (f.get("a_key") == a_key and f.get("a_clip_key") == a_clip_key
                    and f.get("b_key") == b_key and f.get("b_clip_key") == b_clip_key)
            if same and (not name or f.get("name") == name):
                f.update({"gap": req.gap, "lift": req.lift, "fwd": req.fwd, "rot": req.rot,
                          "textured": req.textured, "a_name": req.a_name,
                          "b_name": req.b_name, "a_clip_name": req.a_clip_name,
                          "b_clip_name": req.b_clip_name})
                if name:
                    f["name"] = name
                _save_link_favs()
                return {"ok": True, "id": f["id"], "updated": True}
        fid = hashlib.md5(("|".join(sig) + name).encode("utf-8")).hexdigest()[:12]
        _link_favs.append({
            "id": fid, "name": name or f"{req.a_name or 'A'} + {req.b_name or 'B'}",
            "a_key": a_key, "a_name": req.a_name, "a_clip_key": a_clip_key,
            "a_clip_name": req.a_clip_name,
            "b_key": b_key, "b_name": req.b_name, "b_clip_key": b_clip_key,
            "b_clip_name": req.b_clip_name,
            "gap": req.gap, "lift": req.lift, "fwd": req.fwd, "rot": req.rot,
            "textured": req.textured, "project": proj, "created": time.time(),
        })
        _save_link_favs()
    return {"ok": True, "id": fid}


@app.post("/api/link_favorites/remove")
def api_link_fav_remove(req: LinkFavId):
    with _link_fav_lock:
        before = len(_link_favs)
        _link_favs[:] = [f for f in _link_favs if f["id"] != req.id]
        _save_link_favs()
    return {"ok": True, "removed": before - len(_link_favs)}


@app.post("/api/link_favorites/rename")
def api_link_fav_rename(req: LinkFavId):
    name = (req.name or "").strip()[:60]
    if not name:
        raise HTTPException(400, "请填写收藏名称")
    with _link_fav_lock:
        for f in _link_favs:
            if f["id"] == req.id:
                f["name"] = name
                _save_link_favs()
                return {"ok": True}
    raise HTTPException(404, "收藏不存在")


# ---------- 预览 ----------

def _texture_png(data) -> bytes:
    img = data.image
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


_TEXT_EXT_KNOWN = {"txt", "json", "xml", "csv", "atlas", "bytes", "yaml", "yml", "ini",
                   "html", "htm", "lua", "js", "ts", "cs", "shader", "asset", "md", "log"}


def _raw_text_asset(name: str, content) -> tuple[bytes, str]:
    """TextAsset 直出：保留原名自带后缀（.atlas / .json…），否则按内容嗅探，最差 .txt。"""
    if isinstance(content, str):
        raw = content.encode("utf-8")
    else:
        raw = bytes(content or b"")
    m = re.search(r"\.([A-Za-z0-9]{1,8})$", name or "")
    if m and m.group(1).lower() in _TEXT_EXT_KNOWN:
        return raw, "." + m.group(1).lower()
    head = raw[:400].lstrip()
    if head[:1] in (b"{", b"["):
        try:
            json.loads(raw.decode("utf-8"))
            return raw, ".json"
        except Exception:
            return raw, ".txt"
    if head[:1] == b"<":
        return raw, ".xml"
    if head.startswith(b"PK\x03\x04"):
        return raw, ".zip"
    return raw, ".txt"


def _audio_bytes(blob: bytes) -> tuple[bytes, str]:
    """音频直出：已是容器就按容器给后缀，避免把 ogg / fsb 写成 .wav。"""
    b = bytes(blob or b"")
    if b[:4] == b"RIFF" and b[8:12] == b"WAVE":
        return b, ".wav"
    if b[:4] == b"OggS":
        return b, ".ogg"
    if b[:3] == b"FSB":
        return b, ".fsb"
    if b[:2] == b"\xff\xfb" or b[:2] == b"\xff\xf3":
        return b, ".mp3"
    if b[4:8] == b"ftyp":
        return b, ".m4a"
    return b, ".wav"


def _font_bytes(blob: bytes) -> tuple[bytes, str]:
    """字体直出：sfnt / OpenType 给真实后缀，非标准数据才退 .bin。"""
    b = bytes(blob or b"")
    if b[:4] in (b"\x00\x01\x00\x00", b"true"):
        return b, ".ttf"
    if b[:4] == b"OTTO":
        return b, ".otf"
    if b[:4] == b"ttcf":
        return b, ".ttc"
    if b[:2] in (b"\x80\x01",):          # Unity 里常见的压缩字体（bitmap/压缩流）
        return b, ".bin"
    return b, ".bin"


# ---------- 列表缩略图（图片类资源，小尺寸 + 磁盘缓存） ----------

IMAGE_TYPES = ("Texture2D", "Sprite", "Cubemap")
UE_IMAGE_TYPES = ("Texture2D", "TextureCube", "Texture2DArray", "VolumeTexture")

# 解码版本：改了解码 / 材质逻辑就 bump，旧图自动失效（不用让用户手动清缓存）
PREVIEW_CACHE_VERSION = "v1"
THUMB_CACHE_VERSION = "v1"

THUMB_DIR = CACHE_DIR / "thumbs" / THUMB_CACHE_VERSION
THUMB_DIR.mkdir(parents=True, exist_ok=True)
# 预览 PNG / GLB 按项目分目录：文件名里的 aid 只在当前项目内唯一，混在一起会串项目
PREVIEW_ROOT = CACHE_DIR / "previews"
PREVIEW_DIR = PREVIEW_ROOT / PREVIEW_CACHE_VERSION
PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
# 旧版本的 previews/<项目指纹>/ 已不再读取：清掉，避免死文件继续占盘
try:
    for _old in PREVIEW_ROOT.iterdir():
        if _old.is_dir() and _old.name != PREVIEW_CACHE_VERSION:
            shutil.rmtree(_old, ignore_errors=True)
except OSError:
    pass

SETTINGS_FILE = CACHE_DIR / "settings.json"
_settings_cache: dict = {}
_settings_lock = threading.Lock()
PREVIEW_BUDGET_DEFAULT_MB = 5120      # 预览缓存总上限（默认 5GB）
_preview_bytes = -1                    # -1 = 未统计；写入/淘汰时增量维护


def _load_settings() -> dict:
    global _settings_cache
    with _settings_lock:
        if not _settings_cache:
            try:
                _settings_cache = json.loads(SETTINGS_FILE.read_text(encoding="utf-8")) or {}
            except (OSError, ValueError):
                _settings_cache = {}
        return dict(_settings_cache)


def _save_settings(patch: dict) -> dict:
    global _settings_cache
    with _settings_lock:
        cur = dict(_settings_cache)
        cur.update(patch)
        _settings_cache = cur
        try:
            SETTINGS_FILE.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        return dict(cur)


def _preview_budget_bytes() -> int:
    s = _load_settings()
    mb = s.get("preview_budget_mb")
    try:
        mb = int(mb) if mb is not None else PREVIEW_BUDGET_DEFAULT_MB
    except (TypeError, ValueError):
        mb = PREVIEW_BUDGET_DEFAULT_MB
    return max(256, mb) * 1024 * 1024


def _preview_usage(force: bool = False) -> int:
    """预览缓存已用字节（只在写入/淘汰时增量更新，避免每次都被全量扫描拖慢）。"""
    global _preview_bytes
    if _preview_bytes < 0 or force:
        total = 0
        for f in PREVIEW_DIR.rglob("*"):
            try:
                if f.is_file():
                    total += f.stat().st_size
            except OSError:
                pass
        _preview_bytes = total
    return _preview_bytes


def _buf_preview(nbytes: int):
    global _preview_bytes
    if _preview_bytes >= 0:
        _preview_bytes = max(0, _preview_bytes + nbytes)


def _touch(path: Path):
    """LRU：命中时把 mtime 往后推（10 分钟内不重复写，省 IO）。"""
    try:
        st = path.stat()
        now = time.time()
        if now - st.st_mtime > 600:
            os.utime(path, (now, now))
    except OSError:
        pass


def enforce_preview_budget():
    """超过上限就按最久未访问（mtime 最老）淘汰到 90%，避免预览缓存无限膨胀。"""
    global _preview_bytes
    budget = _preview_budget_bytes()
    used = _preview_usage()
    if used <= budget:
        return 0
    files = []
    for f in PREVIEW_DIR.rglob("*"):
        try:
            if f.is_file():
                st = f.stat()
                files.append((st.st_mtime, st.st_size, f))
        except OSError:
            pass
    files.sort(key=lambda x: x[0])
    target = int(budget * 0.9)
    freed = 0
    for _, size, f in files:
        if used - freed <= target:
            break
        try:
            f.unlink()
            freed += size
        except OSError:
            pass
    _preview_bytes = max(0, used - freed)
    return freed


def _preview_write(path: Path, data: bytes):
    """写预览缓存并维护容量计数（超预算时淘汰老文件）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    existed = 0
    try:
        existed = path.stat().st_size
    except OSError:
        pass
    path.write_bytes(data)
    _buf_preview(len(data) - existed)
    try:
        enforce_preview_budget()
    except Exception:
        pass


def _proj_tag(path: str = "") -> str:
    """项目指纹（与扫描清单同一套 md5 规则），用于给缓存目录分空间。"""
    p = (path or _state.get("scan_path") or (_state.get("detect") or {}).get("root") or "").strip()
    return hashlib.md5(_norm_path(p).encode("utf-8")).hexdigest()[:16] if p else "_shared"


def _preview_dir(path: str = "") -> Path:
    d = PREVIEW_DIR / _proj_tag(path)
    d.mkdir(parents=True, exist_ok=True)
    return d


# 旧版本把预览 PNG/GLB 直接扔在 .cache 根目录（跨项目同名会串），启动时清一次
try:
    for _legacy in list(CACHE_DIR.glob("*.png")) + list(CACHE_DIR.glob("*.glb")):
        _legacy.unlink(missing_ok=True)
    # 缩略图从 thumbs/*.png 升级为 thumbs/<版本>/<xx>/*.png，旧的平铺文件清掉
    for _legacy in (CACHE_DIR / "thumbs").glob("*.png"):
        _legacy.unlink(missing_ok=True)
except OSError:
    pass
_thumb_sem = threading.Semaphore(3)  # 限制并发解码，避免滚动时内存尖峰


def _ue_placeholder_png(text: str, w: int = 256, h: int = 128) -> bytes:
    """UE 资源解码失败时的占位图（真实贴图由 backend/ue/texture.py 解）。"""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (w, h), (34, 37, 43))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w - 1, h - 1], outline=(70, 76, 88))
    lines = text.split("\n")
    for i, ln in enumerate(lines):
        d.text((12, 14 + i * 18), ln, fill=(150, 158, 172))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


_ue_tex_cache: dict[str, dict] = {}
_ue_tex_lock = threading.Lock()


def _ue_texture(aid: int) -> dict:
    """读 UE 贴图（带缓存）：返回 {image, width, height, pixel_format, ...} 或抛错。"""
    from .ue.texture import read_texture
    meta = _state["assets"][aid]
    entry = (meta.get("extra") or {}).get("entry") or meta.get("cab") or ""
    cache_key = hashlib.md5(f"{entry}|{meta.get('size')}".encode("utf-8")).hexdigest()[:20]
    with _ue_tex_lock:
        hit = _ue_tex_cache.get(cache_key)
    if hit:
        return hit
    paks = (_state["detect"] or {}).get("paks") or ue_find_paks(_state["scan_path"] or "")
    ps = UEPakSet(paks, _state["ue_key"])
    try:
        data = read_texture(ps, entry)
    finally:
        ps.close()
    with _ue_tex_lock:
        if len(_ue_tex_cache) > 64:
            _ue_tex_cache.clear()
        _ue_tex_cache[cache_key] = data
    return data


def _ue_tex_png(aid: int, max_side: int) -> bytes:
    from .ue.texture import TextureError, to_png
    try:
        return to_png(_ue_texture(aid)["image"], max_side)
    except TextureError:
        raise
    except Exception as ex:
        raise TextureError(str(ex))


@app.get("/api/thumbnail/{aid}")
def api_thumbnail(aid: int):
    if aid < 0 or aid >= len(_state["assets"]):
        raise HTTPException(404, "资源不存在，请先扫描")
    meta = _state["assets"][aid]
    if _is_unreal():
        if meta["type"] not in UE_IMAGE_TYPES:
            raise HTTPException(400, "非图片资源")
        # 解得出真实贴图就返回真实缩略图，解不出（Oodle / ASTC / 虚拟贴图）回占位图
        try:
            return Response(_ue_tex_png(aid, 96), media_type="image/png")
        except Exception as ex:
            return Response(_ue_placeholder_png(f"UE {meta['type']}\n{str(ex)[:40]}", 96, 96),
                            media_type="image/png")
    if meta["type"] not in IMAGE_TYPES:
        raise HTTPException(400, "非图片资源")
    key = hashlib.md5(_asset_key(meta).encode("utf-8")).hexdigest()[:16]
    png = THUMB_DIR / key[:2] / f"{key}.png"
    png.parent.mkdir(parents=True, exist_ok=True)
    if not png.exists():
        with _thumb_sem:
            if not png.exists():
                _, reader = _get_reader(aid)
                try:
                    img = reader.read().image
                except Exception as e:
                    raise HTTPException(500, f"缩略图生成失败: {e}")
                img.thumbnail((64, 64))
                if img.mode not in ("RGB", "RGBA", "L", "LA", "P"):
                    img = img.convert("RGBA")
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                png.write_bytes(buf.getvalue())
    else:
        _touch(png)
    return FileResponse(png, media_type="image/png")


@app.get("/api/ue/texture/{aid}")
def api_ue_texture(aid: int, max_side: int = 2048):
    """UE 贴图的真实预览图（mip0 → PNG）。"""
    if aid < 0 or aid >= len(_state["assets"]):
        raise HTTPException(404, "资源不存在，请先扫描")
    if not _is_unreal():
        raise HTTPException(400, "当前不是 UE 项目")
    try:
        return Response(_ue_tex_png(aid, max(64, min(max_side, 4096))), media_type="image/png")
    except Exception as ex:
        raise HTTPException(415, f"贴图解码失败：{ex}")


def _parse_exclude(s: str) -> set:
    """把前端 "cab:pid,cab:pid" 排除串解析为 (cab, pid) 集合。"""
    out = set()
    for tok in (s or "").split(","):
        tok = tok.strip()
        if ":" not in tok:
            continue
        cab, pid = tok.rsplit(":", 1)
        try:
            out.add((cab, int(pid)))
        except ValueError:
            continue
    return out


def _exclude_tag(ex: set) -> str:
    if not ex:
        return ""
    joined = ",".join(sorted(f"{c}:{p}" for c, p in ex))
    return "_x" + hashlib.md5(joined.encode()).hexdigest()[:8]


def _parse_mat_hide(s: str) -> set:
    """前端传来的「不贴图材质」列表：JSON 数组或逗号分隔的 "cab:pid"。"""
    s = (s or "").strip()
    if not s:
        return set()
    if s.startswith("["):
        try:
            return {str(x) for x in json.loads(s)}
        except ValueError:
            return set()
    return {t.strip() for t in s.split(",") if t.strip()}


def _parse_mat_swap(s: str) -> dict:
    """前端传来的贴图替换表：JSON 对象 {"材质id": "贴图id"}。"""
    s = (s or "").strip()
    if not s.startswith("{"):
        return {}
    try:
        d = json.loads(s)
    except ValueError:
        return {}
    out = {}
    for k, v in d.items():
        if not v:
            continue
        # 值可能是贴图 id 字符串，也可能是 {"id": ..., "name": ...} 记录
        tid = v.get("id") if isinstance(v, dict) else v
        if tid:
            out[str(k)] = str(tid)
    return out


def _mat_tag(hide: set, swap: dict) -> str:
    """材质改动的缓存标记（隐藏 / 替换都会改变贴图结果）。"""
    if not hide and not swap:
        return ""
    raw = json.dumps({"h": sorted(hide), "s": dict(sorted(swap.items()))}, sort_keys=True)
    return "_m" + hashlib.md5(raw.encode()).hexdigest()[:8]


def _swap_readers(swap: dict) -> dict:
    """{"材质id": "<贴图资源 id>"} → {"材质id": 贴图 reader}。

    替换贴图常常来自另一个资源文件，直接在角色所在环境里按 cab:pid 找不到，
    所以这里按资源 id 取 reader（reader 自带所属文件，读图不受环境影响）。
    非数字 id（旧的 "cab:pid" 写法）保持原样，由 MaterialBuilder 在当前环境里找。
    """
    out = {}
    for mid, tid in swap.items():
        s = str(tid)
        if s.isdigit():
            try:
                _, r = _get_reader(int(s), deps=True)
                if r.type.name in ("Texture2D", "Sprite", "Cubemap"):
                    out[mid] = r
            except Exception:
                continue
        else:
            out[mid] = s
    return out


_preview_subdiv_cache: dict = {}


def _subdiv_preview_glb(aid: int, subdiv: int, smooth: bool, part_levels, build_base,
                        excluded: set | None = None):
    """有细分请求时，返回「细分后世界空间网格」打成的轻量 GLB，供前端重新渲染。

    没有细分请求、或逐块等级全为 0（例如只选了其他模型的键）时返回 None，
    调用方继续走原有的磁盘缓存管线。
    """
    pl = _parse_part_levels(part_levels) if isinstance(part_levels, str) else dict(part_levels or {})
    if not subdiv and not pl:
        return None
    # 隐藏的部件会改变几何，必须进缓存签名，否则改了隐藏状态仍命中旧几何
    ex_key = tuple(sorted(excluded or ()))
    sig = (aid, int(subdiv or 0), bool(smooth), tuple(sorted(pl.items())), ex_key)
    hit = _preview_subdiv_cache.get(sig)
    if hit is not None:
        return hit
    meshes = glb_world_meshes(build_base())
    plan = plan_subdiv(meshes, subdiv, pl, f"a{aid}")
    if not any(plan):
        return None
    out = meshes_to_glb(subdivide_meshes(meshes, subdiv, smooth, pl, f"a{aid}"))
    if len(_preview_subdiv_cache) >= 6:
        _preview_subdiv_cache.clear()
    _preview_subdiv_cache[sig] = out
    return out


def _ue_preview(aid: int, tname: str):
    """UE 资源预览：包结构摘要文本；贴图额外给尺寸 / 像素格式 / 解码状态。"""
    meta = _state["assets"][aid]
    extra = meta.get("extra") or {}
    entry = extra.get("entry") or ""
    lines = [
        f"类型：{tname}（UE 类 {extra.get('class', '?')}）· 所在 pak：{meta.get('file')}",
        f"包路径：{entry}",
    ]
    paks = (_state["detect"] or {}).get("paks") or []
    if not paks and _state["scan_path"]:
        paks = ue_find_paks(_state["scan_path"])
    try:
        ps = UEPakSet(paks, _state["ue_key"])
        data = ps.read(entry)
        info = ue_parse_uasset(data, with_names=True)
        lines += [
            "",
            f"大小：{len(data)} 字节 · 引擎版本：{info['engine']}",
            f"名称表：{info['name_count']} 项 · 导入表：{info['import_count']} 项 · 导出表：{info['export_count']} 项",
            "",
            "【导出对象】",
            f"  {info['primary_export'] or '(无)'} : {info['class']}",
        ]
        if tname in UE_IMAGE_TYPES:
            try:
                tex = _ue_texture(aid)
                lines += ["", "【贴图】",
                          f"  尺寸：{tex['width']} × {tex['height']} · 像素格式：{tex['pixel_format']}",
                          f"  mip：{tex['mip_count']} 级 · 首级 mip：{tex['first_mip']} · 切片：{tex['slices']}",
                          f"  像素位置：{tex['container'].get('in')} @ {tex['container'].get('offset')}",
                          "  上方即为解码后的 mip0 画面。"]
            except Exception as tex_ex:
                lines += ["", "【贴图】", f"  解码失败：{tex_ex}",
                          "  常见原因：像素数据在 .ubulk 且为 Oodle 压缩（需 oo2core 动态库），"
                          "或移动端 ASTC / 虚拟贴图暂不支持。"]
        imps = info.get("imports") or []
        if imps:
            lines += ["", "【依赖（导入表前 20 项）】"]
            for imp in imps[:20]:
                lines.append(f"  {imp['class_package']}.{imp['name']}  ← {imp['class']}")
        names = info.get("names") or []
        if names:
            lines += ["", "【名称表前 40 项】", "  " + ", ".join(names[:40])]
        lines += ["", "说明：只读模式。模型 / 音频的可视化与 GLB 导出在下一阶段接入，"]
        lines.append("      当前可直接「导出选中的资源」把原包（uasset + uexp + ubulk）取出来。")
    except Exception as e:
        lines += ["", f"读取包信息失败：{e}"]
    return Response("\n".join(lines), media_type="text/plain; charset=utf-8")


@app.get("/api/preview/{aid}")
def api_preview(aid: int, refresh: bool = False, textured: bool = False, exclude: str = "",
                subdiv: int = 0, smooth: bool = True, part_levels: str = "",
                mat_hide: str = "", mat_swap: str = ""):
    if aid < 0 or aid >= len(_state["assets"]):
        raise HTTPException(404, "资源不存在，请先扫描")
    tname = _state["assets"][aid]["type"]
    if _is_unreal():
        return _ue_preview(aid, tname)
    deps = textured and tname in ("Mesh", "Character")
    meta, reader = _get_reader(aid, deps=deps)
    cache_key = _preview_dir() / f"{aid}_{reader.path_id}"
    try:
        data = reader.read()
    except Exception as e:
        raise HTTPException(500, f"读取失败: {e}")

    if tname in ("Texture2D", "Sprite", "Cubemap"):
        png = cache_key.with_suffix(".png")
        if not png.exists():
            _preview_write(png, _texture_png(data))
        else:
            _touch(png)
        return FileResponse(png, media_type="image/png")

    if tname == "Mesh":
        mhide = _parse_mat_hide(mat_hide)
        mswap = _parse_mat_swap(mat_swap)
        if textured and (mhide or mswap):
            env = _load_env_deps(meta["file_path"])
            try:
                return Response(mesh_to_glb_textured(env, reader, mhide, _swap_readers(mswap)),
                                media_type="model/gltf-binary")
            except ValueError as e:
                raise HTTPException(404, str(e))
        base = _subdiv_preview_glb(aid, subdiv, smooth, part_levels,
                                   lambda: mesh_to_glb(data))
        if base:
            return Response(base, media_type="model/gltf-binary")
        if textured:
            tex = _preview_dir() / f"{aid}_{reader.path_id}_tex.glb"
            if refresh or not tex.exists():
                try:
                    _preview_write(tex, mesh_to_glb_textured(_load_env_deps(meta["file_path"]), reader))
                except ValueError as e:
                    raise HTTPException(404, str(e))
            else:
                _touch(tex)
            return FileResponse(tex, media_type="model/gltf-binary")
        glb = cache_key.with_suffix(".glb")
        if not glb.exists():
            _preview_write(glb, mesh_to_glb(data))
        else:
            _touch(glb)
        return FileResponse(glb, media_type="model/gltf-binary")

    if tname == "Character":
        ex = _parse_exclude(exclude)
        mhide = _parse_mat_hide(mat_hide)
        mswap = _parse_mat_swap(mat_swap)

        def build_char() -> bytes:
            env = _load_env_deps(meta["file_path"]) if textured else _load_env(meta["file_path"])
            return character_to_glb(env, reader, textured=textured, exclude=ex,
                                    mat_hide=mhide, mat_swap=_swap_readers(mswap))

        base = _subdiv_preview_glb(aid, subdiv, smooth, part_levels, build_char, excluded=ex)
        if base:
            return Response(base, media_type="model/gltf-binary")
        suffix = "_tex.glb" if textured else "_plain.glb"
        glb = _preview_dir() / f"{aid}_{reader.path_id}{_exclude_tag(ex)}{_mat_tag(mhide, mswap)}{suffix}"
        if refresh or not glb.exists():
            _preview_write(glb, build_char())
        else:
            _touch(glb)
        return FileResponse(glb, media_type="model/gltf-binary")

    if tname == "AnimationClip":
        glb_bytes = animation_to_glb(data)
        if glb_bytes:
            glb = cache_key.with_suffix(".glb")
            if not glb.exists():
                _preview_write(glb, glb_bytes)
            else:
                _touch(glb)
            return FileResponse(glb, media_type="model/gltf-binary")
        return {"humanoid": True, "info": animation_info(data),
                "note": "Humanoid 肌肉动画，暂以数据形式导出"}

    if tname == "AudioClip":
        samples = data.samples
        if not samples:
            raise HTTPException(404, "无音频数据")
        name, audio = next(iter(samples.items()))
        ext = Path(name).suffix.lower()
        mime = {".wav": "audio/wav", ".ogg": "audio/ogg", ".mp3": "audio/mpeg",
                ".fsb": "audio/x-fsb"}.get(ext, "application/octet-stream")
        return Response(audio, media_type=mime)

    if tname == "TextAsset":
        script = data.m_Script
        if isinstance(script, bytes):
            return Response(script, media_type="text/plain; charset=utf-8")
        return Response(str(script), media_type="text/plain; charset=utf-8")

    try:
        tree = reader.read_typetree()
        return Response(json.dumps(tree, ensure_ascii=False, indent=2, default=str),
                        media_type="application/json")
    except Exception as e:
        raise HTTPException(500, f"该类型暂不支持预览: {e}")


@app.get("/api/asset/{aid}/info")
def api_asset_info(aid: int):
    meta, reader = _get_reader(aid)
    data = reader.read()
    if meta["type"] == "AnimationClip":
        return animation_info(data)
    return meta


# ---------- 角色动画重定向 ----------

def _creature_dir(file_path: str) -> str:
    parts = Path(file_path).parts
    for i, p in enumerate(parts):
        if p == "Creature" and i + 1 < len(parts):
            return parts[i + 1]
    return ""


# ---------- 动画手动绑定 + 匹配结果缓存（避免每次重扫匹配） ----------
CLIPMATCH_DIR = CACHE_DIR / "clipmatch"
CLIPMATCH_DIR.mkdir(exist_ok=True)
BINDS_FILE = CACHE_DIR / "char_binds.json"
_binds: dict[str, list] = {}
_binds_lock = threading.Lock()


def _load_binds():
    global _binds
    try:
        _binds = json.loads(BINDS_FILE.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        _binds = {}


def _save_binds():
    try:
        BINDS_FILE.write_text(json.dumps(_binds, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


_load_binds()


def _clipmatch_file(key: str) -> Path:
    return CLIPMATCH_DIR / (hashlib.md5(key.encode("utf-8")).hexdigest()[:16] + ".json")


def _resolve_clips(entries: list) -> list:
    """把稳定键解析回当前会话 aid（重扫/切换后 aid 会变）。"""
    index = {_asset_key(a): a for a in _state["assets"]}
    out = []
    for e in entries:
        a = index.get(e.get("key", ""))
        if a is None:
            continue
        d = dict(e)
        d["id"] = a["id"]
        out.append(d)
    return out


class ClipMatchJob:
    """后台扫描与角色骨骼兼容的动画 clips（按骨骼路径 CRC 匹配打分）。"""

    def __init__(self, char_crc: set, boost_dir: str, char_key: str = ""):
        self.char_crc = char_crc
        self.boost_dir = boost_dir
        self.char_key = char_key
        self.state = "running"
        self.done = 0
        self.total = 0
        self.results: list[dict] = []
        self.error: str | None = None
        self._lock = threading.Lock()
        self._cancelled = False
        threading.Thread(target=self._run, daemon=True).start()

    def cancel(self):
        with self._lock:
            self._cancelled = True
            self.state = "cancelled"

    def _run(self):
        try:
            clips = [a for a in _state["assets"] if a["type"] == "AnimationClip"]
            byfile: dict[str, list] = {}
            for a in clips:
                byfile.setdefault(a["file_path"], []).append(a)
            self.total = len(byfile)
            matched = []
            for fp, items in byfile.items():
                if self._cancelled:
                    break
                try:
                    env = UnityPy.load(fp)
                except Exception:
                    with self._lock:
                        self.done += 1
                    continue
                cmap = {(getattr(r.assets_file, "name", ""), r.path_id): r
                        for r in env.objects if r.type.name == "AnimationClip"}
                boost = bool(self.boost_dir) and self.boost_dir in Path(fp).parts
                for a in items:
                    r = cmap.get((a.get("cab", ""), a["path_id"]))
                    if not r:
                        continue
                    try:
                        c = r.read()
                        gb = c.m_ClipBindingConstant.genericBindings or []
                    except Exception:
                        continue
                    trb = [g for g in gb if g.typeID == 4]
                    if not trb:
                        continue
                    hit = sum(1 for g in trb if g.path in self.char_crc)
                    ratio = hit / len(trb)
                    if ratio > 0.5:
                        mc = getattr(c, "m_MuscleClip", None)
                        dur = getattr(mc, "m_StopTime", 0) if mc else 0
                        matched.append({
                            "id": a["id"], "name": a["name"], "file": a["file"],
                            "key": _asset_key(a),
                            "ratio": round(ratio, 3), "bones": hit,
                            "duration": round(dur, 3), "boost": boost,
                        })
                del env
                with self._lock:
                    self.done += 1
            matched.sort(key=lambda x: (not x["boost"], -x["ratio"], x["name"]))
            with self._lock:
                self.results = matched
            if not self._cancelled:
                self.state = "done"
                if self.char_key:
                    try:
                        _clipmatch_file(self.char_key).write_text(
                            json.dumps({"results": matched}, ensure_ascii=False), encoding="utf-8")
                    except OSError:
                        pass
        except Exception as e:
            if not self._cancelled:
                self.state = "error"
                self.error = str(e)

    def status(self):
        with self._lock:
            return {"state": self.state, "done": self.done, "total": self.total,
                    "count": len(self.results), "error": self.error,
                    "results": self.results if self.state == "done" else []}


_clip_jobs: dict[int, ClipMatchJob] = {}


_name_zh_miss: set[str] = set()   # 本进程内确定翻不出来的名字，避免每次打开面板都重试在线翻译
_zh_memo: dict[str, str] = {}     # 已算过的名字，列表翻页时不重复拆词


def _name_zh(names: list[str], allow_online: bool = True) -> dict[str, str]:
    """批量给资源名出中文释义（部件 / 材质 / 贴图 / 动画 / 音频 / 场景 / UI…）。

    先用 glossary 的离线词典拆词翻译（拼音 qunzi、英文 Skirt、动作 HugLoop 都认）；
    `allow_online=False` 时只用离线词典（列表页、上千条 clip 时避免烧翻译额度），
    其余场景仍有未命中的再走项目已有的在线翻译兜底（未配置就跳过，不阻塞）。
    """
    out: dict[str, str] = {}
    todo: list[str] = []
    for n in names:
        if not n:
            continue
        hit = _zh_memo.get(n)
        if hit is not None:
            if hit:
                out[n] = hit
            continue
        zh = glossary.explain_asset(n)["zh"]
        if zh:
            out[n] = zh
        elif allow_online and n not in _name_zh_miss and n not in todo:
            todo.append(n)
    if todo:
        try:
            res = translate.translate_batch(todo)      # 自带缓存与限速
            for n, zh in (res or {}).items():
                if zh:
                    out[n] = zh
            for n in todo:
                if n not in out:
                    _name_zh_miss.add(n)
        except Exception:
            # 未配置 / 额度用尽 / 断网：静默降级，只保留离线结果
            _name_zh_miss.update(todo)
    if len(_zh_memo) > 60000:
        _zh_memo.clear()
    _zh_memo.update(out)
    return out


def _attach_zh(items: list[dict], key: str = "name", field: str = "zh", allow_online: bool = True):
    """把中文释义写回条目（就地），一起翻译减少请求次数。"""
    zh = _name_zh([it.get(key, "") for it in items], allow_online=allow_online)
    for it in items:
        it[field] = zh.get(it.get(key, ""), "")
    return items


class ZhReq(BaseModel):
    names: list[str] = []
    online: bool = False


@app.post("/api/zh")
def api_zh(req: ZhReq):
    """任意资源名批量 → 中文释义（前端缓存，按需补齐）。"""
    names = [n for n in (req.names or []) if n][:800]
    return {"zh": _name_zh(names, allow_online=req.online)}


@app.get("/api/character_parts/{aid}")
def api_character_parts(aid: int):
    meta, reader = _get_reader(aid, deps=True)
    if meta["type"] != "Character":
        raise HTTPException(400, "非角色资源")
    env = _load_env_deps(meta["file_path"])
    parts = character_parts(env, reader)
    _attach_zh(parts)      # 中文释义（qunzi → 裙子 / Eyelashes → 睫毛）
    return {"parts": parts, "total": len(parts)}


@app.get("/api/materials/{aid}")
def api_materials(aid: int):
    """角色 / 单网格模型用到的材质与底色贴图清单（材质面板用）。"""
    meta, reader = _get_reader(aid, deps=True)
    tname = meta["type"]
    if tname not in ("Character", "Mesh"):
        raise HTTPException(400, "仅角色或模型支持材质列表")
    env = _load_env_deps(meta["file_path"])
    mats = character_materials(env, reader) if tname == "Character" else mesh_materials(env, reader)
    zh = _name_zh([m.get("name", "") for m in mats] +
                  [((m.get("texture") or {}).get("name") or "") for m in mats])
    for m in mats:
        m["zh"] = zh.get(m.get("name", ""), "")
        if m.get("texture"):
            m["texture"]["zh"] = zh.get(m["texture"].get("name", ""), "")
    return {"materials": mats, "total": len(mats)}


@app.get("/api/character_clips/{aid}")
def api_character_clips(aid: int, refresh: bool = False):
    meta, reader = _get_reader(aid)
    if meta["type"] != "Character":
        raise HTTPException(400, "非角色资源")
    ckey = _asset_key(meta)
    if not refresh:
        try:
            cached = json.loads(_clipmatch_file(ckey).read_text(encoding="utf-8")).get("results")
        except (OSError, ValueError):
            cached = None
        if cached is not None:
            res = _resolve_clips(cached)
            _attach_zh(res, allow_online=False)   # 动画名中文释义（Hug → 拥抱）
            return {"state": "done", "done": 0, "total": 0, "count": len(res),
                    "error": None, "results": res, "cached": True}
    job = _clip_jobs.get(aid)
    if job is None or refresh:
        crc = character_bone_crc(reader)
        job = ClipMatchJob(crc, _creature_dir(meta["file_path"]), ckey)
        _clip_jobs[aid] = job
    st = job.status()
    if st.get("state") == "done" and st.get("results"):
        _attach_zh(st["results"], allow_online=False)
    return st


class BindReq(BaseModel):
    clip: int
    remove: bool = False


@app.get("/api/character_binds/{aid}")
def api_character_binds(aid: int):
    meta, _ = _get_reader(aid)
    with _binds_lock:
        entries = list(_binds.get(_asset_key(meta), []))
    res = _resolve_clips(entries)
    _attach_zh(res, allow_online=False)
    return {"binds": res}


@app.post("/api/character_binds/{aid}")
def api_character_bind(aid: int, req: BindReq):
    """手动绑定/解绑动画到角色（持久化，跨会话按稳定键解析）。"""
    meta, _ = _get_reader(aid)
    cmeta, _ = _get_reader(req.clip)
    ck, ek = _asset_key(meta), _asset_key(cmeta)
    with _binds_lock:
        lst = _binds.setdefault(ck, [])
        if req.remove:
            lst[:] = [e for e in lst if e.get("key") != ek]
        elif not any(e.get("key") == ek for e in lst):
            lst.append({"key": ek, "name": cmeta["name"], "file": cmeta["file"]})
        _save_binds()
        entries = list(lst)
    res = _resolve_clips(entries)
    _attach_zh(res, allow_online=False)
    return {"binds": res}


def _model_bytes(glb: bytes, fmt: str, subdiv: int = 0, smooth: bool = True,
                 part_levels: dict | None = None):
    """转换成目标格式的字节内容（预览/下载/写盘共用）。"""
    if fmt == "obj":
        return glb_to_obj(glb, subdiv, smooth, part_levels).encode("utf-8")
    if fmt == "3mf":
        return glb_to_3mf(glb, subdiv, smooth, part_levels)
    return glb


def _model_response(glb: bytes, fmt: str, subdiv: int = 0, smooth: bool = True,
                    part_levels: dict | None = None):
    if fmt == "obj":
        return Response(glb_to_obj(glb, subdiv, smooth, part_levels),
                        media_type="text/plain; charset=utf-8")
    if fmt == "3mf":
        return Response(glb_to_3mf(glb, subdiv, smooth, part_levels), media_type="model/3mf")
    return Response(glb, media_type="model/gltf-binary")


def _save_model_file(out_dir: str, base: str, body: bytes, ext: str) -> dict:
    """把模型字节写到用户指定目录（同名自动加序号，不覆盖已有文件）。"""
    d = Path(out_dir).expanduser()
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        raise HTTPException(400, f"无法创建导出目录：{e}")
    name = _safe_name(base) or "model"
    p = d / f"{name}.{ext}"
    i = 1
    while p.exists():
        p = d / f"{name}_{i}.{ext}"
        i += 1
    p.write_bytes(body)
    return {"path": str(p), "bytes": len(body), "format": ext}


def _parse_part_levels(s: str) -> dict:
    """前端传的 {"cab:pid": 等级} JSON → dict；非法内容忽略。"""
    if not s:
        return {}
    try:
        d = json.loads(s)
    except Exception:
        return {}
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            try:
                out[str(k)] = max(0, min(3, int(v)))
            except (TypeError, ValueError):
                continue
    return out


@app.get("/api/character_anim/{aid}")
def api_character_anim(aid: int, clip: int, textured: bool = False,
                       pose: float | None = None, refresh: bool = False, exclude: str = "",
                       format: str = "glb", subdiv: int = 0, smooth: bool = True,
                       part_levels: str = "", out_dir: str = "",
                       mat_hide: str = "", mat_swap: str = ""):
    meta, reader = _get_reader(aid, deps=textured)
    if meta["type"] != "Character":
        raise HTTPException(400, "非角色资源")
    cmeta, creader = _get_reader(clip)
    if cmeta["type"] != "AnimationClip":
        raise HTTPException(400, "非动画资源")
    try:
        clip_data = creader.read()
    except Exception as e:
        raise HTTPException(500, f"动画读取失败: {e}")
    ex = _parse_exclude(exclude)
    mhide = _parse_mat_hide(mat_hide)
    mswap = _parse_mat_swap(mat_swap)
    env = _load_env_deps(meta["file_path"]) if textured else _load_env(meta["file_path"])

    def respond(glb: bytes, pl: dict):
        """按需写盘（有 out_dir）或直接返回文件流。"""
        if out_dir:
            body = _model_bytes(glb, format, subdiv, smooth, pl)
            suffix = f"_t{pose:.2f}" if pose is not None else ""
            base = f"{meta['name']}_{cmeta['name']}{suffix}"
            return _save_model_file(out_dir, base, body, format)
        return _model_response(glb, format, subdiv, smooth, pl)

    try:
        if pose is not None:
            glb = character_to_glb(env, reader, textured=textured,
                                   clip=clip_data, pose_time=pose, exclude=ex,
                                   mat_hide=mhide, mat_swap=_swap_readers(mswap))
            return respond(glb, _parse_part_levels(part_levels))
        pl = _parse_part_levels(part_levels)
        if (pl or out_dir) and format != "glb":
            # 磁盘缓存里的 GLB 可能是不带部件标识的旧版本 → 按部件细分时现组一遍
            glb = character_to_glb(env, reader, textured=textured, clip=clip_data,
                                   exclude=ex, mat_hide=mhide, mat_swap=_swap_readers(mswap))
            return respond(glb, pl)
        suffix = "_tex" if textured else "_plain"
        cache = (_preview_dir() /
                 f"{aid}_{reader.path_id}_anim{clip}{_exclude_tag(ex)}{_mat_tag(mhide, mswap)}{suffix}.glb")
        if refresh or not cache.exists():
            _preview_write(cache, character_to_glb(env, reader, textured=textured, clip=clip_data,
                                                   exclude=ex, mat_hide=mhide, mat_swap=_swap_readers(mswap)))
        else:
            _touch(cache)
        if format == "glb" and not out_dir:
            return FileResponse(cache, media_type="model/gltf-binary")
        return respond(cache.read_bytes(), pl)
    except ValueError as e:
        raise HTTPException(404, str(e))


# ---------- 双角色联动（任意项目通用：两名角色各播自己的动画，合并预览 / 导出） ----------

class LinkedSide(BaseModel):
    aid: int
    clip: int | None = None    # 静态模型（Mesh）没有动画，可为空
    exclude: str = ""
    mat_hide: str = ""
    mat_swap: str = ""
    textured: bool = True


class LinkedExportReq(BaseModel):
    a: LinkedSide
    b: LinkedSide
    x: float = 0.0          # 对位：沿 X 的间距（米）
    y: float = 0.0          # 高度差（米）
    z: float = 0.0          # 前后错位（米）
    rot_y: float = 0.0      # 搭档朝向（度）
    formats: list[str] = ["glb"]
    subdiv: int = 0
    smooth: bool = True
    pose: float | None = None   # 静态格式（3MF / OBJ）烘焙的时间点，None → 0
    out_dir: str = ""


def _linked_side_glb(side: LinkedSide, pose: float | None = None) -> tuple[bytes, dict]:
    """单个参与方 → GLB：角色带动画；单网格模型按静态几何（pose 对静态模型无意义）。"""
    meta, reader = _get_reader(side.aid, deps=True)
    tname = meta["type"]
    if tname == "Mesh":
        if side.textured:
            try:
                glb = mesh_to_glb_textured(_load_env_deps(meta["file_path"]), reader,
                                           _parse_mat_hide(side.mat_hide),
                                           _swap_readers(_parse_mat_swap(side.mat_swap)))
                return glb, meta
            except ValueError:
                pass
        return mesh_to_glb(reader.read()), meta
    if tname != "Character":
        raise HTTPException(400, f"{meta['name']} 不是角色或模型资源")
    if side.clip is None:
        raise HTTPException(400, f"{meta['name']} 缺少动画")
    cmeta, creader = _get_reader(side.clip)
    if cmeta["type"] != "AnimationClip":
        raise HTTPException(400, "非动画资源")
    try:
        clip_data = creader.read()
    except Exception as e:
        raise HTTPException(500, f"动画读取失败: {e}")
    env = _load_env_deps(meta["file_path"])
    try:
        glb = character_to_glb(env, reader, textured=True, clip=clip_data, pose_time=pose,
                               exclude=_parse_exclude(side.exclude),
                               mat_hide=_parse_mat_hide(side.mat_hide),
                               mat_swap=_swap_readers(_parse_mat_swap(side.mat_swap)))
    except ValueError as e:
        raise HTTPException(404, str(e))
    return glb, meta


@app.post("/api/linked/export")
def api_linked_export(req: LinkedExportReq):
    """把两名角色（各自动画 + 对位）合并导出：GLB 带动画，3MF / OBJ 导出当前帧姿态。"""
    out_dir = req.out_dir or ""
    if not out_dir:
        raise HTTPException(400, "未指定输出目录")
    glb_a, ma = _linked_side_glb(req.a)
    glb_b, mb = _linked_side_glb(req.b)
    xf_a = {"x": -req.x / 2.0, "y": 0.0, "z": 0.0}
    xf_b = {"x": req.x / 2.0, "y": req.y, "z": req.z, "r": req.rot_y}
    base = _safe_name(f"{ma['name']}+{mb['name']}_联动")
    written, failed = [], []
    for fmt in (req.formats or ["glb"]):
        try:
            if fmt == "glb":
                body = merge_glb([(glb_a, xf_a, ma["name"]), (glb_b, xf_b, mb["name"])])
            else:
                # 静态格式要的是"当前这一帧"的联合姿态 → 两端都按 pose 烘焙后合并
                t = 0.0 if req.pose is None else req.pose
                pa, _ = _linked_side_glb(req.a, pose=t)
                pb, _ = _linked_side_glb(req.b, pose=t)
                merged = merge_glb([(pa, xf_a, ma["name"]), (pb, xf_b, mb["name"])])
                if fmt == "obj":
                    body = glb_to_obj(merged, req.subdiv, req.smooth).encode("utf-8")
                else:
                    body = glb_to_3mf(merged, req.subdiv, req.smooth)
            written.append(_save_model_file(out_dir, base, body, fmt))
        except Exception as e:
            failed.append({"format": fmt, "error": str(e)})
    if not written:
        raise HTTPException(500, "导出失败：" + (failed[0]["error"] if failed else "未知错误"))
    return {"files": written, "failed": failed, "out_dir": out_dir,
            "a": ma["name"], "b": mb["name"]}

_edit_envs: dict[str, object] = {}   # file_path -> 已修改待导出的 UnityPy 环境
_edit_pending: dict[int, dict] = {}  # aid -> 修改记录
_edit_lock = threading.Lock()


def _get_edit_env(file_path: str):
    key = os.path.normpath(file_path)
    with _edit_lock:
        if key not in _edit_envs:
            _edit_envs[key] = UnityPy.load(file_path)
        return _edit_envs[key]


def _find_reader(env, meta: dict):
    for r in env.objects:
        if r.path_id == meta["path_id"] and \
                getattr(r.assets_file, "name", "") == meta.get("cab", ""):
            return r
    return None


def _text_format(text: str) -> str:
    s = text.lstrip()
    if s[:1] in ("{", "["):
        return "JSON"
    if s[:1] == "<":
        return "XML"
    if re.search(r"^\s*\S+\.(png|jpg)\s*$", text, re.M) and "size:" in text:
        return "Spine 图集"
    return "纯文本"


def _flatten_fields(node, prefix=""):
    out = []
    if isinstance(node, dict):
        for k, v in node.items():
            out.extend(_flatten_fields(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            out.extend(_flatten_fields(v, f"{prefix}[{i}]"))
    else:
        out.append({"path": prefix, "type": type(node).__name__, "value": node})
    return out


def _coerce(value, old):
    if isinstance(old, bool):
        return str(value).lower() in ("true", "1", "yes")
    if isinstance(old, int):
        return int(value)
    if isinstance(old, float):
        return float(value)
    return str(value)


def _set_by_path(root, path: str, value):
    tokens = re.findall(r"[^.\[\]]+|\[\d+\]", path)
    cur = root
    for i, tok in enumerate(tokens):
        last = i == len(tokens) - 1
        if tok.startswith("["):
            idx = int(tok[1:-1])
            if last:
                cur[idx] = _coerce(value, cur[idx])
            else:
                cur = cur[idx]
        else:
            if last:
                cur[tok] = _coerce(value, cur[tok])
            else:
                cur = cur[tok]


@app.get("/api/asset/{aid}/editable")
def api_asset_editable(aid: int):
    if aid < 0 or aid >= len(_state["assets"]):
        raise HTTPException(404, "资源不存在，请先扫描")
    meta = _state["assets"][aid]
    t = meta["type"]
    if t == "TextAsset":
        _, reader = _get_reader(aid)
        s = reader.read().m_Script
        text = s if isinstance(s, str) else s.decode("utf-8", "replace")
        return {"editable": True, "kind": "text", "name": meta["name"], "text": text,
                "format": _text_format(text)}
    if t == "GameObject":
        _, reader = _get_reader(aid)
        go = reader.read()
        val = bool(go.m_IsActive)
        with _edit_lock:
            pend = (_edit_pending.get(aid) or {}).get("fields") or {}
        if "m_IsActive" in pend:
            val = _coerce(pend["m_IsActive"], val)
        fields = [{"path": "m_IsActive", "type": "bool", "value": val,
                   "zh": "激活状态", "exact": True,
                   "changed": _field_changed(_asset_key(meta), "m_IsActive", val)}]
        return {"editable": True, "kind": "fields", "name": meta["name"],
                "classname": "", "purpose": "游戏对象：勾选=显示/启用，取消=隐藏（如内置 GM 面板）",
                "fields": fields}
    if t in ("MonoBehaviour", "ScriptableObject"):
        _, reader = _get_reader(aid)
        try:
            tt = reader.read_typetree()
        except Exception:
            return {"editable": False, "kind": "fields", "name": meta["name"],
                    "reason": "无类型信息（IL2CPP），无法编辑字段"}
        # UnityPy 重读 typetree 不反映 save_typetree，故用待导出记录里的改动值覆盖磁盘值
        with _edit_lock:
            pend = (_edit_pending.get(aid) or {}).get("fields") or {}
        akey = _asset_key(meta)
        fields = []
        for f in _flatten_fields(tt):
            val = _coerce(pend[f["path"]], f["value"]) if f["path"] in pend else f["value"]
            fields.append({**f, **glossary.explain_field(f["path"], f["type"]),
                           "value": val, "changed": _field_changed(akey, f["path"], val)})
        cls = (meta.get("extra") or {}).get("class", "")
        return {"editable": True, "kind": "fields", "name": meta["name"],
                "classname": cls, "purpose": glossary.explain_class(cls), "fields": fields}
    return {"editable": False, "name": meta["name"], "reason": "该类型暂不支持编辑"}


class EditReq(BaseModel):
    text: str | None = None
    fields: dict | None = None


@app.post("/api/asset/{aid}/edit")
def api_asset_edit(aid: int, req: EditReq):
    if aid < 0 or aid >= len(_state["assets"]):
        raise HTTPException(404, "资源不存在，请先扫描")
    meta = _state["assets"][aid]
    t = meta["type"]
    _ensure_baseline(meta["file_path"])
    env = _get_edit_env(meta["file_path"])
    reader = _find_reader(env, meta)
    if reader is None:
        raise HTTPException(404, "资源定位失败")
    try:
        if t == "TextAsset":
            if req.text is None:
                raise HTTPException(400, "缺少文本内容")
            data = reader.read()
            data.m_Script = req.text if isinstance(data.m_Script, str) else req.text.encode("utf-8")
            data.save()
        elif t in ("MonoBehaviour", "ScriptableObject"):
            if not req.fields:
                raise HTTPException(400, "缺少字段修改")
            tt = reader.read_typetree()
            _capture_initial(_asset_key(meta), tt, list(req.fields))
            # read_typetree 不反映既往 save_typetree，重放全部累计改动，避免分次保存丢失先前字段
            with _edit_lock:
                prev = (_edit_pending.get(aid) or {}).get("fields") or {}
            for path, val in {**prev, **req.fields}.items():
                _set_by_path(tt, path, val)
            reader.save_typetree(tt)
        elif t == "GameObject":
            if not req.fields or "m_IsActive" not in req.fields:
                raise HTTPException(400, "缺少激活状态修改")
            go = reader.read()
            _capture_initial(_asset_key(meta), {"m_IsActive": bool(go.m_IsActive)}, ["m_IsActive"])
            with _edit_lock:
                prev = (_edit_pending.get(aid) or {}).get("fields") or {}
            go.m_IsActive = _coerce({**prev, **req.fields}["m_IsActive"], bool(go.m_IsActive))
            go.save()
        else:
            raise HTTPException(400, "该类型暂不支持编辑")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"修改失败: {e}")
    with _edit_lock:
        rec = _edit_pending.get(aid) or {"aid": aid, "name": meta["name"], "type": t, "file": meta["file"]}
        if t in ("MonoBehaviour", "ScriptableObject", "GameObject") and req.fields:
            flds = rec.get("fields") or {}
            flds.update(req.fields)
            rec["fields"] = flds
        _edit_pending[aid] = rec
    return {"ok": True, "pending": len(_edit_pending)}


@app.get("/api/edit/pending")
def api_edit_pending():
    with _edit_lock:
        return {"total": len(_edit_pending), "items": list(_edit_pending.values())}


@app.post("/api/edit/export")
def api_edit_export():
    with _edit_lock:
        if not _edit_envs:
            raise HTTPException(400, "无待导出的修改")
        game = "game"
        if _state["detect"] and _state["detect"].get("root"):
            game = Path(_state["detect"]["root"]).name
        out_root = DEFAULT_EXPORT_DIR / "_modified" / _safe_name(game)
        out_root.mkdir(parents=True, exist_ok=True)
        written = []
        for key, env in _edit_envs.items():
            env.save(pack="none", out_path=str(out_root))
            written.append(str(out_root / Path(key).name))
        _edit_envs.clear()
        _edit_pending.clear()
    return {"ok": True, "out_dir": str(out_root), "written": written}


# ---------- 一键生效（备份原文件后覆盖）与脚本还原（从备份恢复） ----------
BACKUP_DIR = CACHE_DIR / "orig_backup"
BACKUP_DIR.mkdir(exist_ok=True)
APPLY_FILE = CACHE_DIR / "apply_log.json"
_apply_log: list[dict] = []
_apply_lock = threading.Lock()


def _load_apply():
    global _apply_log
    try:
        _apply_log = json.loads(APPLY_FILE.read_text(encoding="utf-8")) or []
    except (OSError, ValueError):
        _apply_log = []


def _save_apply():
    try:
        APPLY_FILE.write_text(json.dumps(_apply_log, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


_load_apply()


def _md5_file(p) -> str:
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


# 初始基线：首次改动前记录原文件备份 + md5，跨会话保留；每次进入对比当前与基线，不匹配即可还原
BASELINE_FILE = CACHE_DIR / "baseline_log.json"
_baseline: list[dict] = []
_base_lock = threading.Lock()


def _load_baseline():
    global _baseline
    try:
        _baseline = json.loads(BASELINE_FILE.read_text(encoding="utf-8")) or []
    except (OSError, ValueError):
        _baseline = []


def _save_baseline():
    try:
        BASELINE_FILE.write_text(json.dumps(_baseline, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


_load_baseline()


def _ensure_baseline(path: str):
    p = Path(path)
    if not p.exists() or CACHE_DIR in p.parents:
        return
    with _base_lock:
        if any(e["path"] == path for e in _baseline):
            return
        backup = BACKUP_DIR / (hashlib.md5(_norm_path(path).encode("utf-8")).hexdigest()[:16] + ".init.bak")
        try:
            shutil.copy2(p, backup)
            _baseline.append({"path": path, "name": p.name, "backup": str(backup),
                              "init_md5": _md5_file(p), "recorded_at": time.time()})
            _save_baseline()
        except OSError:
            pass


def _diverged_entries() -> list[dict]:
    with _base_lock:
        entries = list(_baseline)
    out = []
    for e in entries:
        p = Path(e["path"])
        try:
            if p.exists() and _md5_file(p) != e["init_md5"]:
                out.append(e)
        except OSError:
            continue
    return out


# 字段级初始值基线：用于标记"哪些参数改动过"（当前值 != 初始值）
PARAM_BASELINE_FILE = CACHE_DIR / "param_baseline.json"
_pb: dict[str, dict] = {}
_pb_lock = threading.Lock()


def _load_pb():
    global _pb
    try:
        _pb = json.loads(PARAM_BASELINE_FILE.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        _pb = {}


def _save_pb():
    try:
        PARAM_BASELINE_FILE.write_text(json.dumps(_pb, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


_load_pb()


def _capture_initial(asset_key: str, tt, paths):
    vals = {f["path"]: f["value"] for f in _flatten_fields(tt)}
    with _pb_lock:
        d = _pb.setdefault(asset_key, {})
        dirty = False
        for p in paths:
            if p not in d and p in vals:
                d[p] = vals[p]
                dirty = True
        if dirty:
            _save_pb()


def _field_changed(asset_key: str, path: str, value) -> bool:
    with _pb_lock:
        d = _pb.get(asset_key)
    if not d or path not in d:
        return False
    return d[path] != value


@app.get("/api/edit/diverged")
def api_edit_diverged():
    """当前游戏文件与初始基线不匹配的项（含历史会话/已生效的改动），均可还原。"""
    out = _diverged_entries()
    return {"total": len(out), "items": out}


@app.get("/api/edit/applied")
def api_edit_applied():
    with _apply_lock:
        return {"total": len(_apply_log), "items": list(_apply_log)}


@app.post("/api/edit/apply")
def api_edit_apply():
    """一键生效：备份原文件 → 覆盖修改后的 bundle。容器（APK/OBB 解包）不支持直接覆盖。"""
    with _edit_lock:
        if not _edit_envs:
            raise HTTPException(400, "无待生效的修改")
        envs = dict(_edit_envs)
    applied, skipped = [], []
    tmp = Path(tempfile.mkdtemp(prefix="apply_", dir=str(CACHE_DIR)))
    try:
        for key, env in envs.items():
            orig = Path(key)
            if not orig.exists():
                skipped.append({"name": orig.name, "reason": "原文件不存在"})
                continue
            if CACHE_DIR in orig.parents:
                skipped.append({"name": orig.name, "reason": "APK/OBB 解包容器不支持直接覆盖，请用导出后自行重打包"})
                continue
            backup = BACKUP_DIR / (hashlib.md5(_norm_path(key).encode("utf-8")).hexdigest()[:16] + ".bak")
            try:
                shutil.copy2(orig, backup)
                orig_md5 = _md5_file(orig)
                sub = tmp / hashlib.md5(key.encode("utf-8")).hexdigest()[:8]
                sub.mkdir(parents=True, exist_ok=True)
                env.save(pack="none", out_path=str(sub))
                prod = sub / orig.name
                if not prod.exists():
                    cands = [p for p in sub.iterdir() if p.is_file()]
                    prod = cands[0] if len(cands) == 1 else None
                if prod is None:
                    skipped.append({"name": orig.name, "reason": "导出产物无法定位"})
                    continue
                shutil.copyfile(prod, orig)
                entry = {"path": key, "name": orig.name, "backup": str(backup),
                         "orig_md5": orig_md5, "applied_at": time.time()}
                with _apply_lock:
                    _apply_log[:] = [e for e in _apply_log if e["path"] != key]
                    _apply_log.append(entry)
                    _save_apply()
                applied.append(orig.name)
            except OSError as e:
                skipped.append({"name": orig.name, "reason": str(e)})
        with _edit_lock:
            for key in envs:
                _edit_envs.pop(key, None)
            _edit_pending.clear()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"applied": applied, "skipped": skipped}


class RestoreReq(BaseModel):
    paths: list[str] = []


@app.post("/api/edit/restore")
def api_edit_restore(req: RestoreReq):
    """脚本还原：把与初始基线不匹配的文件恢复为初始参数（md5 校验）；paths 为空还原全部不匹配项。"""
    div = _diverged_entries()
    targets = [e for e in div if not req.paths or e["path"] in req.paths]
    if not targets:
        raise HTTPException(400, "当前参数与初始一致，无需还原")
    restored, failed = [], []
    for e in targets:
        b, orig = Path(e["backup"]), Path(e["path"])
        try:
            if not b.exists():
                raise OSError("初始备份缺失")
            shutil.copy2(b, orig)
            if _md5_file(orig) != e["init_md5"]:
                raise OSError("还原后校验不一致")
            restored.append(e["name"])
            with _apply_lock:
                _apply_log[:] = [x for x in _apply_log if x["path"] != e["path"]]
                _save_apply()
            for it in _state.get("keyparams") or []:
                a = it.get("aid")
                if isinstance(a, int) and 0 <= a < len(_state["assets"]) \
                        and _state["assets"][a]["file_path"] == e["path"]:
                    init = _pb.get(_asset_key(_state["assets"][a]), {}).get(it["path"])
                    if init is not None:
                        it["value"] = init
            _save_keyparams(_state.get("keyparams") or [])
            with _edit_lock:
                for a, m in enumerate(_state["assets"]):
                    if os.path.normpath(m["file_path"]) == e["path"]:
                        _edit_pending.pop(a, None)
                _edit_envs.pop(e["path"], None)
        except OSError as ex:
            failed.append({"name": e["name"], "reason": str(ex)})
    return {"restored": restored, "failed": failed}


# ---------- 关键参数一键识别 ----------

KEYPARAMS_FILE = CACHE_DIR / "keyparams.json"


def _kp_counts(items: list[dict]):
    cc: dict[str, int] = {}
    pc: dict[str, int] = {}
    for it in items:
        cc[it["category"]] = cc.get(it["category"], 0) + 1
        if it.get("priority"):
            pc[it["priority"]] = pc.get(it["priority"], 0) + 1
    return cc, pc


def _kp_visible(items: list[dict]) -> list[dict]:
    """查询时按最新引擎类黑名单过滤，使黑名单细化即时生效（无需重扫）。"""
    return [it for it in items if not glossary.is_engine_class(it.get("class", ""))]


def _save_keyparams(items: list[dict]):
    try:
        KEYPARAMS_FILE.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _restore_keyparams():
    try:
        d = json.loads(KEYPARAMS_FILE.read_text(encoding="utf-8"))
        _state["keyparams"] = d.get("items") or []
    except (OSError, ValueError):
        _state["keyparams"] = []


class KeyParamJob:
    """按 bundle 分组加载脚本组件，提取分门别类的游戏关键参数（跳过引擎/UI 类）。"""

    def __init__(self, assets: list[dict]):
        self.assets = assets
        self.state = "running"
        self.done_files = 0
        self.total_files = 0
        self.items: list[dict] = []
        self.cat_counts: dict[str, int] = {}
        self.concept_counts: dict[str, int] = {}
        self.error: str | None = None
        self._saved = False
        self._lock = threading.Lock()
        self._cancelled = False
        threading.Thread(target=self._run, daemon=True).start()

    def cancel(self):
        with self._lock:
            self._cancelled = True
            self.state = "cancelled"

    def status(self):
        with self._lock:
            return {"state": self.state, "done_files": self.done_files,
                    "total_files": self.total_files, "kept": len(self.items),
                    "cat_counts": dict(self.cat_counts),
                    "concept_counts": dict(self.concept_counts), "error": self.error}

    def _run(self):
        try:
            by_file: dict[str, list[dict]] = {}
            for a in self.assets:
                by_file.setdefault(a["file_path"], []).append(a)
            with self._lock:
                self.total_files = len(by_file)
            for fp, metas in by_file.items():
                if self._cancelled:
                    break
                try:
                    env = UnityPy.load(fp)
                except Exception:
                    with self._lock:
                        self.done_files += 1
                    continue
                readers = {}
                for r in env.objects:
                    if r.type.name in ("MonoBehaviour", "ScriptableObject"):
                        readers[(r.path_id, getattr(r.assets_file, "name", ""))] = r
                local: list[dict] = []
                for meta in metas:
                    if self._cancelled:
                        break
                    cls = (meta.get("extra") or {}).get("class", "")
                    if glossary.is_engine_class(cls):
                        continue
                    r = readers.get((meta["path_id"], meta.get("cab", "")))
                    if r is None:
                        continue
                    try:
                        tt = r.read_typetree()
                    except Exception:
                        continue
                    for f in _flatten_fields(tt):
                        if f["type"] not in ("int", "float", "bool", "str"):
                            continue
                        cat = glossary.categorize_field(f["path"], f["type"])
                        if not cat:
                            continue
                        v = f["value"]
                        if isinstance(v, float) and not math.isfinite(v):
                            v = 0.0
                        ex = glossary.explain_field(f["path"], f["type"])
                        local.append({
                            "aid": meta["id"], "name": meta["name"], "class": cls,
                            "path": f["path"], "type": f["type"], "value": v,
                            "zh": ex["zh"], "exact": ex["exact"],
                            "category": cat, "priority": glossary.priority_concept(f["path"], f["type"]),
                        })
                with self._lock:
                    self.items.extend(local)
                    for it in local:
                        self.cat_counts[it["category"]] = self.cat_counts.get(it["category"], 0) + 1
                        if it["priority"]:
                            self.concept_counts[it["priority"]] = self.concept_counts.get(it["priority"], 0) + 1
                    self.done_files += 1
            with self._lock:
                if not self._cancelled:
                    self.state = "done"
        except Exception as e:
            with self._lock:
                self.state = "error"
                self.error = str(e)


_restore_keyparams()


@app.post("/api/keyparams/scan")
def api_keyparams_scan():
    assets = [a for a in _state["assets"] if a["type"] in ("MonoBehaviour", "ScriptableObject")]
    if not assets:
        raise HTTPException(400, "请先扫描资源（未发现脚本组件）")
    old = _state.get("keyparam_job")
    if old is not None:
        old.cancel()
    _state["keyparam_job"] = KeyParamJob(assets)
    _state["keyparams"] = []
    return {"started": True, "total_scripts": len(assets)}


@app.get("/api/keyparams/status")
def api_keyparams_status():
    job: KeyParamJob | None = _state.get("keyparam_job")
    if job is None:
        items = _kp_visible(_state.get("keyparams") or [])
        if items:
            cc, pc = _kp_counts(items)
            return {"state": "done", "restored": True, "kept": len(items), "cat_counts": cc,
                    "concept_counts": pc, "done_files": 0, "total_files": 0, "error": None}
        return {"state": "idle"}
    st = job.status()
    vis = _kp_visible(job.items)
    cc, pc = _kp_counts(vis)
    st["kept"] = len(vis); st["cat_counts"] = cc; st["concept_counts"] = pc
    if st["state"] == "done" and not job._saved:
        job._saved = True
        _state["keyparams"] = vis
        _save_keyparams(vis)
    return st


@app.get("/api/keyparams")
def api_keyparams(category: str | None = None, priority: str | None = None,
                  search: str = "", offset: int = 0, limit: int = 200):
    items = _kp_visible(_state.get("keyparams") or [])
    for it in items:
        if "purpose" not in it:
            it["purpose"] = glossary.explain_class(it.get("class", ""))
        aid = it.get("aid")
        if isinstance(aid, int) and 0 <= aid < len(_state["assets"]):
            it["changed"] = _field_changed(_asset_key(_state["assets"][aid]), it["path"], it["value"])
    cc, pc = _kp_counts(items)
    sel = items
    if priority == "any":
        sel = [it for it in sel if it.get("priority")]
    elif priority:
        sel = [it for it in sel if it.get("priority") == priority]
    if category:
        sel = [it for it in sel if it["category"] == category]
    if search:
        s = search.lower()
        sel = [it for it in sel if s in it["path"].lower() or s in (it["zh"] or "").lower()
               or s in it["name"].lower() or s in (it["class"] or "").lower()
               or s in (it.get("purpose") or "").lower()
               or s in (it.get("priority") or "").lower()]
    return {"total": len(sel), "items": sel[offset:offset + limit], "cat_counts": cc,
            "concept_counts": pc, "category_zh": glossary.CATEGORY_ZH,
            "concepts": [n for n, _ in glossary.PRIORITY_CONCEPTS]}


class KeyParamChange(BaseModel):
    aid: int
    path: str
    value: str | int | float | bool


class KeyParamSaveReq(BaseModel):
    changes: list[KeyParamChange]


@app.post("/api/keyparams/save")
def api_keyparams_save(req: KeyParamSaveReq):
    if not req.changes:
        raise HTTPException(400, "无修改")
    by_aid: dict[int, dict] = {}
    for ch in req.changes:
        by_aid.setdefault(ch.aid, {})[ch.path] = ch.value
    applied = 0
    for aid, fields in by_aid.items():
        if aid < 0 or aid >= len(_state["assets"]):
            continue
        meta = _state["assets"][aid]
        if meta["type"] not in ("MonoBehaviour", "ScriptableObject"):
            continue
        _ensure_baseline(meta["file_path"])
        env = _get_edit_env(meta["file_path"])
        reader = _find_reader(env, meta)
        if reader is None:
            continue
        try:
            tt = reader.read_typetree()
            _capture_initial(_asset_key(meta), tt, list(fields))
            # read_typetree 不反映既往 save_typetree，重放全部累计改动，避免分次保存丢失先前字段
            with _edit_lock:
                prev = (_edit_pending.get(aid) or {}).get("fields") or {}
            for path, val in {**prev, **fields}.items():
                _set_by_path(tt, path, val)
            reader.save_typetree(tt)
        except Exception as e:
            raise HTTPException(500, f"修改失败（{meta['name']}）: {e}")
        with _edit_lock:
            rec = _edit_pending.get(aid) or {"aid": aid, "name": meta["name"], "type": meta["type"], "file": meta["file"]}
            flds = rec.get("fields") or {}
            flds.update(fields)
            rec["fields"] = flds
            _edit_pending[aid] = rec
        applied += 1
    changed = {(ch.aid, ch.path): ch.value for ch in req.changes}
    items = _state.get("keyparams") or []
    for it in items:
        k = (it["aid"], it["path"])
        if k in changed:
            it["value"] = _coerce(changed[k], it["value"])
    if applied:
        _save_keyparams(items)
    return {"ok": True, "applied": applied, "pending": len(_edit_pending)}


# ---------- 在线翻译（百度/有道，按需+缓存） ----------

class TranslateConfigReq(BaseModel):
    provider: str = "baidu"
    appid: str = ""
    key: str = ""


@app.get("/api/translate/config")
def api_translate_config():
    return translate.get_config()


@app.post("/api/translate/config")
def api_translate_config_save(req: TranslateConfigReq):
    translate.save_config(req.provider, req.appid, req.key)
    return translate.get_config()


class TranslateReq(BaseModel):
    texts: list[str]
    src: str = "auto"


@app.post("/api/translate")
def api_translate(req: TranslateReq):
    if not req.texts:
        return {"results": {}}
    try:
        res = translate.translate_batch(req.texts[:500], req.src)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"翻译请求失败: {e}")
    return {"results": res, "provider": translate.get_config()["provider"]}


# ---------- 导出 ----------

class ExportJob:
    def __init__(self, ids: list[int], out_dir: Path, mesh_formats: list[str],
                 subdiv: int = 0, smooth: bool = True, part_levels: dict | None = None,
                 edits: dict | None = None):
        self.ids = ids
        self.out_dir = out_dir
        self.mesh_formats = mesh_formats
        self.edits = edits or {}
        self.subdiv = max(0, min(3, int(subdiv or 0)))
        self.smooth = bool(smooth)
        self.part_levels = {str(k): max(0, min(3, int(v)))
                            for k, v in (part_levels or {}).items()}
        self.state = "running"
        self.done = 0
        self.current = ""
        self.errors: list[str] = []
        self.failed: list[int] = []
        self.written: list[str] = []
        self.by_type: dict[str, int] = {}
        self.skipped: list[str] = []
        self.started = time.time()
        self.ended: float | None = None
        self._lock = threading.Lock()
        self._cancelled = False
        threading.Thread(target=self._run, daemon=True).start()

    def cancel(self):
        with self._lock:
            self._cancelled = True
            self.state = "cancelled"

    def _edit_args(self, aid: int):
        """取该资源在预览里做过的不显示部件 / 隐藏材质 / 替换材质设置。"""
        e = self.edits.get(str(aid)) or {}
        ex = set(e.get("exclude") or [])
        hide = set(e.get("hide") or [])
        swap = {}
        for k, v in (e.get("swap") or {}).items():
            tid = v.get("id") if isinstance(v, dict) else v
            if tid:
                swap[str(k)] = str(tid)
        return ex, hide, swap

    def _write(self, sub: str, name: str, ext: str, content: bytes | str):
        """按类型分目录写出；文件名保持资源原名，重名才加 (2)(3)，不再挂内部序号。"""
        d = self.out_dir / sub
        d.mkdir(parents=True, exist_ok=True)
        base = _safe_name(name) or "unnamed"
        if not ext.startswith("."):
            ext = "." + ext
        p = d / f"{base}{ext}"
        n = 2
        while p.exists():
            p = d / f"{base} ({n}){ext}"
            n += 1
        if isinstance(content, str):
            p.write_text(content, encoding="utf-8")
        else:
            p.write_bytes(content)
        with self._lock:
            self.written.append(str(p))
            self.by_type[sub] = self.by_type.get(sub, 0) + 1

    def _run(self):
        try:
            for aid in self.ids:
                if self._cancelled:
                    break
                if aid >= len(_state["assets"]):
                    continue
                meta = _state["assets"][aid]
                tname, name = meta["type"], meta["name"]
                with self._lock:
                    self.current = f"{tname}: {name}"
                try:
                    _, reader = _get_reader(aid)
                    data = reader.read()
                    if tname in ("Texture2D", "Sprite", "Cubemap"):
                        self._write(tname, name, ".png", _texture_png(data))
                    elif tname == "Mesh":
                        need_glb = "glb" in self.mesh_formats
                        need_3mf = "3mf" in self.mesh_formats
                        need_obj = "obj" in self.mesh_formats
                        _ex, mhide, mswap = self._edit_args(aid)
                        # 单网格模型没有部件标识：用 "a<id>" 作为整体细分的键
                        mesh_key = f"a{aid}"
                        lvl = self.part_levels.get(mesh_key, self.subdiv)
                        # 细分 / 3MF 都需要世界空间网格，统一走 GLB 管线
                        if (mhide or mswap) and (need_glb or need_3mf or need_obj):
                            # 有材质改动 → 走带贴图的管线，导出与预览一致
                            _, treader = _get_reader(aid, deps=True)
                            glb = mesh_to_glb_textured(_load_env_deps(meta["file_path"]),
                                                       treader, mhide, mswap)
                        elif need_glb or need_3mf or (need_obj and lvl):
                            glb = mesh_to_glb(data)
                        else:
                            glb = None
                        if need_glb:
                            self._write(tname, name, ".glb", glb)
                        if need_obj:
                            if lvl:
                                self._write(tname, name, ".obj",
                                            glb_to_obj(glb, self.subdiv, self.smooth,
                                                       self.part_levels, mesh_key))
                            else:
                                obj = data.export()
                                if obj:
                                    # UnityPy 直出 OBJ 为 Unity 单位（米）→ 统一按毫米写入并声明
                                    text = obj if isinstance(obj, str) else bytes(obj).decode("utf-8", "replace")
                                    self._write(tname, name, ".obj", obj_text_to_mm(text))
                        if need_3mf:
                            self._write(tname, name, ".3mf",
                                        glb_to_3mf(glb, self.subdiv, self.smooth,
                                                   self.part_levels, mesh_key))
                    elif tname == "Character":
                        fmts = self.mesh_formats
                        if any(f in fmts for f in ("glb", "obj", "3mf")):
                            ex, mhide, mswap = self._edit_args(aid)
                            _, reader = _get_reader(aid, deps=True)
                            glb = character_to_glb(_load_env_deps(meta["file_path"]), reader,
                                                   textured="glb" in fmts,
                                                   exclude=ex, mat_hide=mhide, mat_swap=_swap_readers(mswap))
                            if "glb" in fmts:
                                self._write(tname, name, ".glb", glb)
                            if "obj" in fmts:
                                self._write(tname, name, ".obj",
                                            glb_to_obj(glb, self.subdiv, self.smooth,
                                                       self.part_levels, f"a{aid}"))
                            if "3mf" in fmts:
                                self._write(tname, name, ".3mf",
                                            glb_to_3mf(glb, self.subdiv, self.smooth,
                                                       self.part_levels, f"a{aid}"))
                    elif tname == "AnimationClip":
                        glb = animation_to_glb(data)
                        if glb:
                            self._write(tname, name, ".glb", glb)
                        else:
                            self._write(tname, name, ".json",
                                        json.dumps(humanoid_export(data), ensure_ascii=False,
                                                   indent=2, default=str))
                    elif tname == "AudioClip":
                        wrote = False
                        for fname, audio in (data.samples or {}).items():
                            body, ext = _audio_bytes(audio)
                            self._write(tname, Path(fname).stem or name, ext, body)
                            wrote = True
                        if not wrote:
                            raw = getattr(data, "m_AudioData", None)
                            if raw:
                                body, ext = _audio_bytes(bytes(raw))
                                self._write(tname, name, ext, body)
                            else:
                                with self._lock:
                                    self.skipped.append(f"{name}: 音频数据无法解码")
                    elif tname == "TextAsset":
                        s = data.m_Script
                        body, ext = _raw_text_asset(name, s if isinstance(s, (bytes, str)) else str(s))
                        self._write(tname, Path(name).stem or name, ext, body)
                    elif tname == "Font":
                        body, ext = _font_bytes(bytes(data.m_FontData))
                        self._write(tname, name, ext, body)
                    else:
                        tree = reader.read_typetree()
                        self._write(tname, name, ".json",
                                    json.dumps(tree, ensure_ascii=False, indent=2, default=str))
                except Exception as e:
                    with self._lock:
                        self.errors.append(f"{name}: {e}")
                        self.failed.append(aid)
                with self._lock:
                    self.done += 1
            if not self._cancelled:
                self.state = "done"
        except Exception as e:
            if not self._cancelled:
                self.state = "error"
                self.errors.append(str(e))
        finally:
            self.ended = time.time()

    def status(self):
        with self._lock:
            now = self.ended or time.time()
            return {"state": self.state, "done": self.done, "total": len(self.ids),
                    "current": self.current, "errors": self.errors[:50],
                    "out_dir": str(self.out_dir), "written_count": len(self.written),
                    "files": [Path(p).name for p in self.written[-300:]],
                    "failed_ids": self.failed[:5000], "failed_count": len(self.failed),
                    "by_type": dict(self.by_type), "skipped": self.skipped[:50],
                    "elapsed": round(now - self.started, 1),
                    "started_at": self.started,
                    "formats": self.mesh_formats,
                    "subdiv": self.subdiv, "smooth": self.smooth}


MODEL_TYPES = ("Mesh", "Character")
UE_MODEL_TYPES = ("StaticMesh", "SkeletalMesh")


@app.post("/api/assets/meta")
def api_assets_meta(req: AssetIdsReq):
    """批量取 id → {type,name}，导出面板据此判断要不要选模型格式、按类型分组统计。"""
    items, counts = [], {}
    for aid in req.ids[:20000]:
        if not isinstance(aid, int) or aid < 0 or aid >= len(_state["assets"]):
            continue
        meta = _state["assets"][aid]
        items.append({"id": aid, "type": meta["type"], "name": meta["name"]})
        counts[meta["type"]] = counts.get(meta["type"], 0) + 1
    return {"items": items, "counts": counts, "engine": "unreal" if _is_unreal() else "unity"}


@app.post("/api/export")
def api_export(req: ExportReq):
    if not _state["assets"]:
        raise HTTPException(400, "请先扫描资源")
    if _state["export"] and _state["export"].state == "running":
        raise HTTPException(409, "已有导出任务进行中")
    if not (req.out_dir or "").strip():
        raise HTTPException(400, "请指定导出目录（不再默认导出到 exports）")
    if _is_unreal():
        out = Path(req.out_dir.strip()).expanduser()
        paks = (_state["detect"] or {}).get("paks") or ue_find_paks(_state["scan_path"] or "")
        if not paks:
            raise HTTPException(400, "当前 UE 项目没有可用 pak")
        ue_has_model = any(0 <= i < len(_state["assets"]) and _state["assets"][i]["type"] in UE_MODEL_TYPES
                           for i in req.ids)
        _state["export"] = UEExportJob(req.ids, out, _state["assets"], paks,
                                       _state["ue_key"], with_json=bool(req.ue_json))
        return {"started": True, "out_dir": str(out), "formats": ["raw"],
                "has_model": ue_has_model, "engine": "unreal"}
    # 模型类才需要格式；图片 / 音频 / 文本等都按原格式直出，不强迫选 GLB/3MF
    fmts = [f for f in (req.mesh_formats or []) if f in ("glb", "obj", "3mf")]
    has_model = any(0 <= i < len(_state["assets"]) and _state["assets"][i]["type"] in MODEL_TYPES
                    for i in req.ids)
    if has_model and not fmts:
        raise HTTPException(400, "选择里含模型 / 角色，请至少选一种模型格式（GLB / OBJ / 3MF）")
    out = Path(req.out_dir.strip()).expanduser()
    _state["export"] = ExportJob(req.ids, out, fmts, req.subdiv, req.smooth,
                                 req.part_levels, req.edits)
    return {"started": True, "out_dir": str(out), "formats": fmts, "has_model": has_model}


@app.get("/api/export/status")
def api_export_status():
    job: ExportJob | None = _state["export"]
    return job.status() if job else {"state": "idle"}


@app.post("/api/export/cancel")
def api_export_cancel():
    job: ExportJob | None = _state["export"]
    if job is None or job.state != "running":
        return {"state": job.state if job else "idle"}
    job.cancel()
    return {"state": job.state}


@app.get("/api/pick_folder")
def api_pick_folder(initial: str = ""):
    """弹出系统原生文件夹选择框（本机桌面应用，在服务端弹窗），返回所选路径。

    前端导出目录选完即用，不再自建目录浏览 UI。
    """
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception as e:  # 无 tk 的极简环境
        raise HTTPException(500, f"系统对话框不可用：{e}")
    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(initialdir=initial or None, parent=root,
                                       title="选择导出目录", mustexist=False)
    except Exception as e:
        raise HTTPException(500, f"打开文件夹选择失败：{e}")
    finally:
        try:
            root and root.destroy()
        except Exception:
            pass
    return {"path": path or "", "cancelled": not path}


@app.post("/api/open_folder")
def api_open_folder(req: PathReq):
    p = Path(req.path)
    if not p.exists():
        raise HTTPException(404, "目录不存在")
    os.startfile(str(p))  # noqa: S606 — 本地工具，打开资源管理器
    return {"ok": True}


# ---------- 缓存管理 ----------

def _path_usage(p: Path) -> tuple[int, int]:
    """返回 (文件数, 字节数)。"""
    n = b = 0
    try:
        if p.is_file():
            return 1, p.stat().st_size
        for f in p.rglob("*"):
            if f.is_file():
                n += 1
                try:
                    b += f.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return n, b


def _cache_categories():
    pn, pb = _path_usage(PREVIEW_DIR)
    cats = [
        {"key": "preview", "name": "预览缓存（模型 / 贴图）", "files": pn, "size": pb,
         "path": str(PREVIEW_DIR), "hint": "按项目分目录存放的 GLB / PNG，清掉后下次预览重新生成"},
        {"key": "thumbs", "name": "列表缩略图", "files": 0, "size": 0,
         "path": str(THUMB_DIR), "hint": "按资源完整路径生成，多个项目共用；删除后按需重建"},
        {"key": "clipmatch", "name": "动画匹配结果", "files": 0, "size": 0,
         "path": str(CLIPMATCH_DIR), "hint": "兼容动画检索结果，删除后需重新检索"},
        {"key": "containers", "name": "APK / OBB 解包容器", "files": 0, "size": 0,
         "path": str(CACHE_DIR / "containers"), "hint": "解包出的游戏数据，删除后重新打开项目会再解包"},
        {"key": "manifests", "name": "扫描清单（全部项目）", "files": 0, "size": 0,
         "path": str(MANIFEST_DIR),
         "hint": "所有项目的资源清单，删除后每个项目都要重新扫描；只清一个项目请用上方「按项目清理」"},
        {"key": "orig_backup", "name": "原文件备份（用于一键还原）", "files": 0, "size": 0,
         "path": str(CACHE_DIR / "orig_backup"), "hint": "参数改动前的原 bundle 备份，删除后无法再一键还原", "danger": True},
    ]
    for c in cats[1:]:
        c["files"], c["size"] = _path_usage(Path(c["path"]))
    return cats


def _manifest_files_for(path: str) -> list[Path]:
    """一个项目可能有两种清单：Unity 版 <md5>.json、UE 版 ue_<md5>.json。"""
    h = hashlib.md5(_norm_path(path).encode("utf-8")).hexdigest()[:16]
    h2 = hashlib.md5(str(Path(path)).lower().encode("utf-8")).hexdigest()[:16]
    return [p for p in {MANIFEST_DIR / f"{h}.json", MANIFEST_DIR / f"ue_{h}.json",
                        MANIFEST_DIR / f"ue_{h2}.json"} if p.exists()]


def _cache_projects():
    """按项目列出可独立清理的缓存（清单 + 预览 + 容器）。"""
    _reload_projects_if_stale()
    cur = _norm_path(_state["scan_path"] or (_state["detect"] or {}).get("root") or "")
    out = []
    for p in list(_projects):
        path = p.get("path") or ""
        if not path:
            continue
        mf = _manifest_files_for(path)
        msize = mfiles = 0
        det = None
        for f in mf:
            n, b = _path_usage(f)
            mfiles += n
            msize += b
        pv = PREVIEW_DIR / _proj_tag(path)
        pn, pb = _path_usage(pv) if pv.exists() else (0, 0)
        csize = ccount = 0
        if p.get("container_files"):
            for c in p["container_files"]:
                n, b = _path_usage(CACHE_DIR / "containers" / Path(c).stem)
                ccount += n
                csize += b
        out.append({
            "path": path, "name": p.get("name") or Path(path).name or path,
            "engine": p.get("engine") or "",
            "is_current": bool(cur) and _norm_path(path) == cur,
            "exists": _path_exists(path),
            "manifest_files": mfiles, "manifest_size": msize,
            "preview_files": pn, "preview_size": pb,
            "container_files": ccount, "container_size": csize,
            "total_size": msize + pb + csize,
        })
    out.sort(key=lambda x: (not x["is_current"], -x["total_size"]))
    return out


@app.get("/api/cache/info")
def api_cache_info():
    cats = _cache_categories()
    tn, tb = _path_usage(CACHE_DIR)
    budget = _preview_budget_bytes()
    return {"categories": cats, "projects": _cache_projects(), "dir": str(CACHE_DIR),
            "total": {"files": tn, "size": tb},
            "preview_budget": {"used": _preview_usage(), "budget": budget,
                               "budget_mb": budget // (1024 * 1024)},
            "instance": INSTANCE}


class CacheBudgetReq(BaseModel):
    preview_budget_mb: int


@app.post("/api/cache/budget")
def api_cache_budget(req: CacheBudgetReq):
    """预览缓存上限（MB），改完立即按新上限淘汰一次。"""
    mb = max(256, min(int(req.preview_budget_mb or 0), 1024 * 1024))
    _save_settings({"preview_budget_mb": mb})
    freed = enforce_preview_budget()
    return {"ok": True, "preview_budget_mb": mb, "freed": freed,
            "used": _preview_usage(force=True)}


class CacheCleanReq(BaseModel):
    scopes: list[str] = []


class CacheProjectCleanReq(BaseModel):
    path: str
    scopes: list[str] = ["manifest", "preview", "containers"]


@app.post("/api/cache/clean_project")
def api_cache_clean_project(req: CacheProjectCleanReq):
    """只清一个项目的缓存：扫描清单 / 预览 / 解包容器。其它项目与收藏不受影响。"""
    path = (req.path or "").strip().strip('"')
    if not path:
        raise HTTPException(400, "缺少项目路径")
    scopes = {s for s in (req.scopes or ["manifest", "preview", "containers"])}
    freed = files = 0
    detail: dict[str, int] = {}
    if "manifest" in scopes:
        n = b = 0
        for f in _manifest_files_for(path):
            pn, pb = _path_usage(f)
            f.unlink(missing_ok=True)
            n += pn
            b += pb
        detail["manifest"] = b
        freed += b
        files += n
    if "preview" in scopes:
        pv = PREVIEW_DIR / _proj_tag(path)
        pn, pb = _path_usage(pv) if pv.exists() else (0, 0)
        shutil.rmtree(pv, ignore_errors=True)
        detail["preview"] = pb
        freed += pb
        files += pn
    if "containers" in scopes:
        proj = _find_project(path) or {}
        containers = CACHE_DIR / "containers"
        cn = cb = 0
        for c in (proj.get("container_files") or []):
            d = containers / Path(c).stem
            n, b = _path_usage(d) if d.exists() else (0, 0)
            shutil.rmtree(d, ignore_errors=True)
            cn += n
            cb += b
        detail["containers"] = cb
        freed += cb
        files += cn
    # 清单被删且正是当前项目：内存里的清单也清掉，避免“缓存已删但还能用”的错觉
    if "manifest" in scopes and _norm_path(path) == _norm_path(_state["scan_path"] or ""):
        _state["assets"] = []
        _state["scan"] = None
    return {"freed": freed, "removed": files, "detail": detail, "scopes": sorted(scopes),
            "info": api_cache_info()}


@app.post("/api/cache/clean")
def api_cache_clean(req: CacheCleanReq):
    cats = {c["key"]: c for c in _cache_categories()}
    scopes = [s for s in (req.scopes or []) if s in cats]
    if not scopes:
        raise HTTPException(400, "未选择要清理的缓存")
    freed = files = 0
    if "preview" in scopes:
        freed, files = _path_usage(PREVIEW_DIR)
        _clear_preview_caches()
    for key in scopes:
        if key == "preview":
            continue
        p = Path(cats[key]["path"])
        if not p.exists():
            continue
        n, b = _path_usage(p)
        shutil.rmtree(p, ignore_errors=True)
        p.mkdir(parents=True, exist_ok=True)
        freed += b
        files += n
    return {"freed": freed, "removed": files, "scopes": scopes, "info": api_cache_info()}


# ---------- 修改指南（离线单机 modding 分析 + 结论笔记） ----------
MODGUIDE_DIR = CACHE_DIR / "modguide"
MODGUIDE_DIR.mkdir(exist_ok=True)


def _modguide_key() -> str:
    path = (_state["detect"] or {}).get("root") or _state["scan_path"] or ""
    return hashlib.md5(_norm_path(path).encode("utf-8")).hexdigest()[:16] if path else ""


def _modguide_file(key: str) -> Path:
    return MODGUIDE_DIR / (key + ".json")


def _load_modguide(key: str) -> dict:
    if not key:
        return {}
    try:
        return json.loads(_modguide_file(key).read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {}


def _save_modguide(key: str, data: dict):
    if not key:
        return
    try:
        _modguide_file(key).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


@app.get("/api/modguide")
def api_modguide_get():
    key = _modguide_key()
    data = _load_modguide(key)
    return {"has_project": bool(key), "report": data.get("report"), "notes": data.get("notes", "")}


@app.post("/api/modguide/analyze")
def api_modguide_analyze():
    det = _state["detect"]
    if not det or not det.get("engine"):
        raise HTTPException(400, "请先识别游戏引擎")
    if det.get("engine") != "unity":
        raise HTTPException(400, "修改指南分析目前仅支持 Unity 游戏")
    key = _modguide_key()
    report = modguide.analyze(det)
    data = _load_modguide(key)
    data["report"] = report
    _save_modguide(key, data)
    return {"report": report, "notes": data.get("notes", "")}


class ModguideNotesReq(BaseModel):
    notes: str = ""


@app.post("/api/modguide/notes")
def api_modguide_notes(req: ModguideNotesReq):
    key = _modguide_key()
    if not key:
        raise HTTPException(400, "请先识别 / 打开游戏")
    data = _load_modguide(key)
    data["notes"] = req.notes
    _save_modguide(key, data)
    return {"ok": True}


app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
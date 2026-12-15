"""UE 项目索引：pak 条目 → 可浏览资源清单。

与 Unity 侧输出同一套资产字典（id/type/name/file/file_path/cab/container/size/extra），
前端列表、收藏、中文释义、导出面板都可以直接复用。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

from ..paths import CACHE_DIR
from .pak import PakSet, PakError, find_paks
from .uasset import UAssetError, parse_uasset

MANIFEST_DIR = CACHE_DIR / "manifests"
KEY_FILE = CACHE_DIR / "ue_keys.json"

# UE 资源类 → 展示类型（列表里分组用；未知类回落到自身类名）
TYPE_MAP = {
    "StaticMesh": "StaticMesh",
    "SkeletalMesh": "SkeletalMesh",
    "Skeleton": "Skeleton",
    "PhysicsAsset": "PhysicsAsset",
    "AnimSequence": "AnimSequence",
    "AnimMontage": "AnimMontage",
    "AnimBlueprint": "AnimBlueprint",
    "BlendSpace": "BlendSpace",
    "BlendSpace1D": "BlendSpace",
    "PoseAsset": "PoseAsset",
    "Texture2D": "Texture2D",
    "TextureCube": "TextureCube",
    "TextureRenderTarget2D": "TextureRenderTarget2D",
    "Texture2DArray": "Texture2DArray",
    "VolumeTexture": "VolumeTexture",
    "MediaTexture": "Texture2D",
    "SoundWave": "SoundWave",
    "SoundCue": "SoundCue",
    "SoundAttenuation": "SoundAttenuation",
    "Material": "Material",
    "MaterialInstanceConstant": "MaterialInstance",
    "MaterialInstanceDynamic": "MaterialInstance",
    "MaterialFunction": "MaterialFunction",
    "MaterialParameterCollection": "MaterialParameterCollection",
    "Blueprint": "Blueprint",
    "WidgetBlueprint": "WidgetBlueprint",
    "AnimBlueprintGeneratedClass": "AnimBlueprint",
    "BlueprintGeneratedClass": "Blueprint",
    "DataTable": "DataTable",
    "CurveTable": "CurveTable",
    "StringTable": "StringTable",
    "DataAsset": "DataAsset",
    "PrimaryDataAsset": "DataAsset",
    "Font": "Font",
    "FontFace": "FontFace",
    "ParticleSystem": "ParticleSystem",
    "NiagaraSystem": "NiagaraSystem",
    "LevelSequence": "LevelSequence",
    "World": "Level",
    "MapBuildDataRegistry": "Level",
    "SkeletalMeshComponent": "SkeletalMesh",
    "StaticMeshComponent": "StaticMesh",
    "PhysicalMaterial": "PhysicalMaterial",
    "CurveFloat": "CurveFloat",
    "CurveVector": "CurveVector",
    "CurveLinearColor": "CurveLinearColor",
    "LandscapeLayerInfoObject": "LandscapeLayerInfoObject",
    "Landscape": "Landscape",
    "ReverbEffect": "ReverbEffect",
    "SoundClass": "SoundClass",
    "SoundMix": "SoundMix",
    "UserWidget": "UserWidget",
    "FoliageType_InstancedStaticMesh": "FoliageType",
    "LevelSequenceActor": "LevelSequence",
    "AnimSequenceBase": "AnimSequence",
}

_IMG_CLASSES = {"Texture2D", "TextureCube", "Texture2DArray", "VolumeTexture", "MediaTexture"}


def _load_keys() -> dict:
    try:
        return json.loads(KEY_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_key(root: str, key: str):
    if not key:
        return
    try:
        d = _load_keys()
        d[os_key(root)] = key
        KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        KEY_FILE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def os_key(root: str) -> str:
    return str(Path(root)).lower()


def get_saved_key(root: str) -> str:
    return _load_keys().get(os_key(root), "")


def _sig(paks: list[str]) -> str:
    h = hashlib.md5()
    for p in paks:
        try:
            st = Path(p).stat()
            h.update(f"{p}|{st.st_size}|{int(st.st_mtime)}".encode())
        except OSError:
            h.update(f"{p}|missing".encode())
    return h.hexdigest()[:16]


def manifest_path(root: str) -> Path:
    h = hashlib.md5(os_key(root).encode()).hexdigest()[:16]
    return MANIFEST_DIR / f"ue_{h}.json"


def load_manifest(root: str, paks: list[str]) -> list[dict] | None:
    p = manifest_path(root)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    if d.get("sig") != _sig(paks):
        return None
    return d.get("assets")


def save_manifest(root: str, paks: list[str], assets: list[dict]):
    try:
        MANIFEST_DIR.mkdir(parents=True, exist_ok=True)
        manifest_path(root).write_text(json.dumps(
            {"root": root, "paks": paks, "sig": _sig(paks), "assets": assets},
            ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


class UEScanJob:
    """后台索引任务：与 Unity 的 ScanJob 同接口（state/done_files/total_files/asset_count）。"""

    def __init__(self, root: str, aes_key: str = "", use_cache: bool = True):
        self.root = root
        self.aes_key = (aes_key or "").strip() or get_saved_key(root)
        self.state = "running"
        self.done_files = 0
        self.total_files = 0
        self.assets: list[dict] = []
        self.type_counts: dict[str, int] = {}
        self.error: str | None = None
        self.notes: list[str] = []
        self.pak_label = ""
        self.paks: list[str] = []
        self.oodle_skipped = 0
        self.read_errors = 0
        self._lock = threading.Lock()
        self._gate = threading.Event()
        self._gate.set()
        self._cancelled = False
        self._use_cache = use_cache
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    # ---- 与 ScanJob 一致的控制接口 ----
    def pause(self):
        with self._lock:
            if self.state == "running":
                self.state = "paused"
                self._gate.clear()

    def resume(self):
        with self._lock:
            if self.state == "paused":
                self.state = "running"
                self._gate.set()

    def cancel(self):
        with self._lock:
            self._cancelled = True
            self.state = "cancelled"
            self._gate.set()

    def status(self) -> dict:
        with self._lock:
            return {"state": self.state, "done_files": self.done_files,
                    "total_files": self.total_files, "asset_count": len(self.assets),
                    "type_counts": dict(self.type_counts), "error": self.error,
                    "notes": list(self.notes), "pak": self.pak_label,
                    "engine": "unreal"}

    def snapshot(self) -> list[dict]:
        with self._lock:
            return list(self.assets)

    # ---- 实际索引 ----
    def _run(self):
        try:
            self.paks = find_paks(self.root)
            if not self.paks:
                self.error = "未找到 pak 文件（UE 项目一般在 <游戏>/Content/Paks/ 下）"
                self.state = "error"
                return
            if self._use_cache:
                cached = load_manifest(self.root, self.paks)
                if cached:
                    self.pak_label = "缓存"
                    self._adopt(cached, cached=True)
                    return
            try:
                pakset = PakSet(self.paks, self.aes_key)
            except PakError as ex:
                self.error = str(ex)
                self.notes = []
                self.state = "error"
                return
            if self.aes_key:
                _save_key(self.root, self.aes_key)
            self.pak_label = ", ".join(sorted(set(pakset.versions.values())))
            self.notes.extend(pakset.errors)
            entries = [e for e in pakset.entries() if e.lower().endswith((".uasset", ".umap"))]
            with self._lock:
                self.total_files = len(entries)
            if not entries:
                self.error = "pak 里没有 uasset 资源"
                self.state = "error"
                return
            assets: list[dict] = []
            counts: dict[str, int] = {}
            for i, entry in enumerate(entries):
                self._gate.wait()
                if self._cancelled:
                    break
                a = self._one(pakset, entry, len(assets))
                with self._lock:
                    self.done_files = i + 1
                if a is None:
                    continue
                assets.append(a)
                counts[a["type"]] = counts.get(a["type"], 0) + 1
                with self._lock:
                    self.assets = assets
                    self.type_counts = counts
            if self._cancelled:
                return
            if self.oodle_skipped:
                from .pak import oodle_hint
                self.notes.insert(0, f"有 {self.oodle_skipped} 个资源用 Oodle 压缩、暂时读不出。"
                                     + oodle_hint())
            if self.read_errors:
                self.notes.append(f"{self.read_errors} 个资源读取失败，已跳过")
            save_manifest(self.root, self.paks, assets)
            self.state = "done"
        except Exception as ex:  # pragma: no cover
            if not self._cancelled:
                self.error = f"{ex.__class__.__name__}: {ex}"
                self.state = "error"

    def _adopt(self, assets: list[dict], cached: bool):
        counts: dict[str, int] = {}
        for a in assets:
            counts[a["type"]] = counts.get(a["type"], 0) + 1
        with self._lock:
            self.assets = assets
            self.type_counts = counts
            self.done_files = self.total_files = len(assets)
        if cached:
            self.notes.append("使用已缓存清单（pak 未变化）")
        self.state = "done"

    def _one(self, pakset: PakSet, entry: str, aid: int) -> dict | None:
        stem = Path(entry).stem
        try:
            data = pakset.read(entry)
        except Exception as ex:
            if "oodle" in str(ex).lower():
                self.oodle_skipped += 1
            else:
                self.read_errors += 1
            return None
        try:
            info = parse_uasset(data)
        except (UAssetError, Exception):
            info = {"class": "Unknown", "engine": "", "ue4_version": 0, "ue5_version": 0}
        raw_cls = info.get("class") or "Unknown"
        typ = TYPE_MAP.get(raw_cls, raw_cls if raw_cls in TYPE_MAP.values() else raw_cls)
        if entry.lower().endswith(".umap"):
            typ = "Level"
        name = info.get("primary_export") or stem
        return {
            "id": aid, "type": typ, "name": name,
            "path_id": aid, "file": Path(pakset.owner(entry)).name,
            "file_path": pakset.owner(entry), "cab": entry,
            "container": entry, "size": len(data), "engine": "unreal",
            "extra": {"class": raw_cls, "engine": info.get("engine", ""),
                      "entry": entry, "exports": info.get("export_count", 0)},
        }

"""UnityPy 资源扫描：建立可浏览的资源清单（只存元数据，预览/导出按需加载）。

文件级并发：每个资源文件独立解析（UnityPy 读文件是 IO + C 解压 + Python 解析的混合负载），
多线程能把等待 IO / C 解压的时间叠起来。结果按文件原顺序合并，保证资源 id 与列表顺序稳定。
"""
from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import UnityPy

from ..exporters.character import find_characters

# 可提取/预览的资源类型
EXTRACTABLE = {
    "Mesh", "Texture2D", "Sprite", "AnimationClip", "AudioClip",
    "Material", "TextAsset", "Font", "Cubemap", "VideoClip", "Shader",
    "MonoBehaviour", "ScriptableObject", "GameObject",
}

# 默认并发：小机器留余量，大机器封顶 6；可用环境变量 AE_SCAN_WORKERS 覆盖
DEFAULT_WORKERS = max(1, min(6, (os.cpu_count() or 4) - 1)) if (os.cpu_count() or 4) > 2 else 1


def _extra_info(data, tname: str) -> dict:
    try:
        if tname in ("Texture2D", "Cubemap"):
            return {"width": data.m_Width, "height": data.m_Height,
                    "format": str(getattr(data, "m_TextureFormat", ""))}
        if tname == "Sprite":
            return {"rect": [data.m_Rect.width, data.m_Rect.height]}
        if tname == "Mesh":
            vd = getattr(data, "m_VertexData", None)
            return {"vertices": getattr(vd, "m_VertexCount", 0),
                    "submeshes": len(getattr(data, "m_SubMeshes", []) or [])}
        if tname == "AnimationClip":
            return {"sample_rate": getattr(data, "m_SampleRate", 0)}
        if tname == "AudioClip":
            return {"length": getattr(data, "m_Length", 0),
                    "channels": getattr(data, "m_Channels", 0),
                    "frequency": getattr(data, "m_Frequency", 0)}
        if tname == "Material":
            shader = getattr(data, "m_Shader", None)
            name = ""
            if shader is not None:
                try:
                    name = shader.read().m_Name
                except Exception:
                    pass
            return {"shader": name}
        if tname == "GameObject":
            return {"active": bool(getattr(data, "m_IsActive", True))}
    except Exception:
        pass
    return {}


class ScanJob:
    def __init__(self, files: list[str], workers: int | None = None):
        self.files = files
        self.workers = max(1, int(workers or os.environ.get("AE_SCAN_WORKERS") or DEFAULT_WORKERS))
        self.state = "running"  # running | paused | done | error
        self.done_files = 0
        self.assets: list[dict] = []
        self.type_counts: dict[str, int] = {}
        self.error: str | None = None
        self._lock = threading.Lock()
        self._gate = threading.Event()  # set=运行，clear=暂停
        self._gate.set()
        self._cancelled = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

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
            self._gate.set()  # 解除暂停阻塞，让线程尽快退出

    # ---- 单文件解析（纯函数，可并行；不碰 self.assets / 计数器）----
    def _scan_file(self, f: str) -> list[dict]:
        self._gate.wait()
        if self._cancelled:
            return []
        rows: list[dict] = []
        try:
            env = UnityPy.load(f)
        except Exception:
            return rows
        fname = Path(f).name
        has_smr = False
        try:
            for n, reader in enumerate(env.objects):
                if n % 200 == 0:
                    self._gate.wait()
                    if self._cancelled:
                        return rows
                tname = reader.type.name
                if tname == "SkinnedMeshRenderer":
                    has_smr = True
                if tname not in EXTRACTABLE:
                    continue
                try:
                    data = reader.read()
                except Exception:
                    continue
                name = getattr(data, "m_Name", "") or ""
                cls = ""
                if tname in ("MonoBehaviour", "ScriptableObject"):
                    try:
                        cls = data.m_Script.read().m_ClassName
                    except Exception:
                        cls = ""
                    if tname == "MonoBehaviour" and not name:
                        name = cls
                container = ""
                try:
                    container = reader.container or ""
                except Exception:
                    pass
                rows.append({
                    "type": tname,
                    "name": name or f"<未命名 {reader.path_id}>",
                    "path_id": reader.path_id, "file": fname, "file_path": f,
                    "cab": getattr(reader.assets_file, "name", ""),
                    "container": container, "size": reader.byte_size,
                    "extra": {**_extra_info(data, tname), **({"class": cls} if cls else {})},
                })
            if has_smr and not self._cancelled:
                self._gate.wait()
                try:
                    for ch in find_characters(env):
                        rows.append({
                            "type": "Character",
                            "name": ch["name"], "path_id": ch["root_pid"],
                            "file": fname, "file_path": f, "cab": ch["cab"],
                            "container": "", "size": ch.get("size", 0),
                            "extra": {"parts": ch["parts"], "bones": ch["bones"],
                                      "vertices": ch["vertices"]},
                        })
                except Exception:
                    pass
        finally:
            del env
        return rows

    def _run(self):
        try:
            total = len(self.files)
            if total == 0:
                self.state = "done"
                return
            workers = max(1, min(self.workers, total))
            pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="scan")
            futures = []
            try:
                futures = [pool.submit(self._scan_file, f) for f in self.files]
                for fut in futures:
                    if self._cancelled:
                        break
                    try:
                        rows = fut.result()
                    except Exception:
                        rows = []
                    if self._cancelled:
                        break
                    with self._lock:
                        base = len(self.assets)
                        for i, row in enumerate(rows):
                            row["id"] = base + i
                            self.type_counts[row["type"]] = self.type_counts.get(row["type"], 0) + 1
                        self.assets.extend(rows)
                        self.done_files += 1
            finally:
                for fut in futures:
                    fut.cancel()
                pool.shutdown(wait=False, cancel_futures=True)
            if not self._cancelled:
                self.state = "done"
        except Exception as e:
            if not self._cancelled:
                self.state = "error"
                self.error = str(e)

    def status(self) -> dict:
        with self._lock:
            return {"state": self.state, "done_files": self.done_files,
                    "total_files": len(self.files), "asset_count": len(self.assets),
                    "type_counts": dict(self.type_counts), "error": self.error,
                    "workers": self.workers}

    def snapshot(self) -> list[dict]:
        with self._lock:
            return list(self.assets)

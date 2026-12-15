"""UE 资源导出（P0：原包直出）。

按类型分目录写出 uasset 本体，并把同名的 .uexp / .ubulk 一起带上，
保证导出的资源能被 UAssetGUI / FModel / UModel 等工具直接打开。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from .pak import PakError, PakSet
from .uasset import UAssetError, parse_uasset

_SAFE = str.maketrans({"/": "_", "\\": "_", ":": "_", "*": "_", "?": "_", '"': "_", "<": "_", ">": "_", "|": "_"})


def _safe(name: str) -> str:
    return (name or "").translate(_SAFE).strip()[:120] or "unnamed"


class UEExportJob:
    """与 Unity 的 ExportJob 保持同一套 status() 字段，导出面板不用改。"""

    def __init__(self, ids: list[int], out_dir, assets: list[dict], pak_paths: list[str],
                 aes_key: str = "", with_json: bool = False):
        self.ids = ids
        self.out_dir = Path(out_dir) if not isinstance(out_dir, Path) else out_dir
        self.assets = assets
        self.pak_paths = pak_paths
        self.aes_key = aes_key
        self.with_json = with_json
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

    def status(self):
        with self._lock:
            now = self.ended or time.time()
            return {"state": self.state, "done": self.done, "total": len(self.ids),
                    "current": self.current, "errors": self.errors[:50],
                    "out_dir": str(self.out_dir), "written_count": len(self.written),
                    "files": [Path(p).name for p in self.written[-300:]],
                    "failed_ids": self.failed[:5000], "failed_count": len(self.failed),
                    "by_type": dict(self.by_type), "skipped": self.skipped[:50],
                    "elapsed": round(now - self.started, 1), "started_at": self.started,
                    "formats": ["raw"], "subdiv": 0, "smooth": False,
                    "engine": "unreal"}

    def _write(self, sub: str, name: str, ext: str, content: bytes | str):
        d = self.out_dir / sub
        d.mkdir(parents=True, exist_ok=True)
        base = _safe(name)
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
        ps = None
        try:
            ps = PakSet(self.pak_paths, self.aes_key)
            for aid in self.ids:
                if self._cancelled:
                    break
                if not (0 <= aid < len(self.assets)):
                    continue
                a = self.assets[aid]
                entry = (a.get("extra") or {}).get("entry") or a.get("cab") or ""
                name = a.get("name") or Path(entry).stem
                sub = a.get("type") or "Other"
                with self._lock:
                    self.current = f"{sub}: {name}"
                try:
                    data = ps.read(entry)
                    self._write(sub, name, ".uasset", data)
                    stem = entry[:-len(".uasset")] if entry.lower().endswith(".uasset") else entry
                    for ext in (".uexp", ".ubulk", ".uptnl"):
                        blob = ps.read_optional(stem + ext)
                        if blob:
                            self._write(sub, name, ext, blob)
                    if self.with_json:
                        try:
                            info = parse_uasset(data, with_names=True)
                        except UAssetError:
                            info = {"class": a.get("type"), "note": "包头解析失败"}
                        import json
                        self._write(sub, name, ".json",
                                    json.dumps({"package": entry, "asset": a.get("name"),
                                                "type": a.get("type"), "info": info},
                                               ensure_ascii=False, indent=2))
                except Exception as ex:
                    with self._lock:
                        self.errors.append(f"{name}: {ex}")
                        self.failed.append(aid)
                with self._lock:
                    self.done += 1
            if not self._cancelled:
                self.state = "done"
        except PakError as ex:
            self.state = "error"
            self.errors.append(str(ex))
        except Exception as ex:  # pragma: no cover
            if not self._cancelled:
                self.state = "error"
                self.errors.append(str(ex))
        finally:
            self.ended = time.time()
            if ps is not None:
                ps.close()

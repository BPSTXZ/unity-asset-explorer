"""UE pak / IoStore 容器读取（只读，基于 repak）。

设计要点：
- 一个项目可能有多份 pak（本体 + DLC + 补丁），按文件名排序后挂载，后者优先；
- 加密 pak 需要 AES-256 密钥（64 位十六进制），缺失时给出明确提示而不是崩；
- Oodle 压缩的 pak 需要 oo2core 动态库，缺失时同样给明确提示；
- IoStore（.utoc/.ucas）不在 P0 范围，提示先用 retoc 转传统资源。
"""
from __future__ import annotations

import os
from pathlib import Path

try:
    import repak
except Exception:  # pragma: no cover
    repak = None

_REPO_DIR = Path(__file__).resolve().parents[2]


_OODLE_PATTERNS = ["oo2core*.dll", "oo2core*.so", "liboo2core*.so", "liboo2core*.dylib"]


def _oodle_dirs() -> list[Path]:
    """可能放 oo2core 的位置：环境变量 → 项目 dll/ → 项目根 → 系统目录 → PATH → UE 引擎安装。"""
    dirs: list[Path] = []
    env = os.environ.get("AE_OODLE_DLL", "").strip().strip('"')
    if env:
        p = Path(env)
        if p.is_file():
            dirs.append(p)          # 直接指到 dll
        elif p.is_dir():
            dirs.append(p)
    dirs += [_REPO_DIR / "dll", _REPO_DIR, _REPO_DIR / "tools",
             Path(os.environ.get("SystemRoot", r"C:\Windows"))]
    for seg in (os.environ.get("PATH") or "").split(os.pathsep):
        if seg.strip():
            dirs.append(Path(seg.strip()))
    # UE 引擎安装目录：引擎自带 Oodle（随工程分发时可从这里复制）
    seen: set[str] = set()
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(key)
        if not base:
            continue
        root = Path(base) / "Epic Games"
        if not root.is_dir():
            continue
        try:
            for ue in sorted(root.glob("UE_*")):
                for sub in ("Engine/Binaries/ThirdParty/Oodle", "Engine/Binaries/Win64",
                            "Engine/Plugins/Experimental/Oodle"):
                    d = ue / sub
                    if d.is_dir():
                        dirs.append(d)
                        dirs.extend(sorted(d.glob("*/*"))[:8])
        except OSError:
            pass
    out = []
    for d in dirs:
        k = str(d).lower()
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


def _find_oodle() -> str:
    """找 oo2core 动态库。

    Oodle 是 RAD 的私有压缩库，需要随游戏或由用户自备；找不到时只能读未用 Oodle 压缩的 pak。
    查找顺序：AE_OODLE_DLL → 项目 dll/ → 项目根 → 系统目录 / PATH → 本机 UE 引擎安装目录。
    """
    for d in _oodle_dirs():
        if d.is_file():
            return str(d)
        if not d.is_dir():
            continue
        for pat in _OODLE_PATTERNS:
            try:
                hits = sorted(d.glob(pat))
            except OSError:
                continue
            if hits:
                return str(hits[0])
    return ""


_OODLE = ""


def oodle_path(force: bool = False) -> str:
    """当前生效的 oo2core 路径（空 = 没有）；force=True 时重新查找并重新注册。"""
    global _OODLE
    if force:
        _OODLE = ""
    if _OODLE == "":
        _OODLE = _find_oodle()
        if _OODLE and repak is not None:
            try:
                repak.oodle_library_path = _OODLE
            except Exception:
                pass
    return _OODLE


def oodle_hint() -> str:
    """没装 Oodle 时给用户的修复指引。"""
    return ("缺少 oo2core 动态库：把 oo2core_*_win64.dll 放到 "
            f"{_REPO_DIR / 'dll'}（或设环境变量 AE_OODLE_DLL 指向该 dll），"
            "也可以从本机 UE 引擎目录 Engine/Binaries/ThirdParty/Oodle 复制一份；"
            "没有它时只能用 Zlib 压缩的资源。")


class PakError(RuntimeError):
    """容器打不开时抛出，消息直接给前端展示。"""


_VERSION_NAMES = {
    "V0": "未定版本",
    "V1": "V1 (UE4.0-4.2)",
    "V2": "V2 (UE4.3)",
    "V3": "V3 (UE4.4-4.15)",
    "V4": "V4 (UE4.16-4.19)",
    "V5": "V5 (UE4.20)",
    "V6": "V6 (UE4.21)",
    "V7": "V7 (UE4.22)",
    "V8A": "V8 (UE4.23)",
    "V8B": "V8 (UE4.24)",
    "V9": "V9 (UE4.25)",
    "V10": "V10 (UE4.26-4.27)",
    "V11": "V11 (UE4.27 / UE5)",
}


def pak_version_label(ver) -> str:
    name = str(ver).rsplit(".", 1)[-1]
    return _VERSION_NAMES.get(name, name)


def _norm_key(key: str) -> bytes | None:
    k = (key or "").strip().lower().replace("0x", "").replace(" ", "").replace("-", "")
    if not k:
        return None
    if len(k) != 64:
        raise PakError("AES 密钥应为 64 位十六进制（32 字节）")
    try:
        return bytes.fromhex(k)
    except ValueError:
        raise PakError("AES 密钥不是合法的十六进制字符串")


class PakSet:
    """一组 pak 的只读视图：统一路径 → 内容。"""

    def __init__(self, paths: list[str], aes_key: str = ""):
        if repak is None:
            raise PakError("缺少 repak 依赖，无法读取 UE pak")
        oodle_path()
        self.paths = [str(p) for p in paths]
        self.key = _norm_key(aes_key)
        self.readers: list[tuple[str, object]] = []
        self.versions: dict[str, str] = {}
        self.index: dict[str, int] = {}     # entry → readers 下标（后者覆盖前者）
        self._errors: list[str] = []
        self.oodle_failures = 0
        self._open_all()

    def _open_all(self):
        for p in self.paths:
            try:
                rd = (repak.PakBuilder().reader(p, aes_key=self.key) if self.key
                      else repak.PakBuilder().reader(p))
            except Exception as ex:
                self._errors.append(f"{Path(p).name}: {self._explain(ex)}")
                continue
            idx = len(self.readers)
            self.readers.append((p, rd))
            self.versions[p] = pak_version_label(getattr(rd, "version", "?"))
            for e in rd.entries():
                self.index[e] = idx
        if not self.readers:
            raise PakError(self._errors[0] if self._errors else "没有可读取的 pak")

    def _explain(self, ex: Exception) -> str:
        text = (str(ex) or ex.__class__.__name__).strip()
        low = text.lower()
        if "encrypt" in low and ("key" in low or "no key" in low or "aes" in low):
            return "pak 已加密，需要 AES 密钥（64 位十六进制）"
        if "oodle" in low or "oo2" in low:
            return "pak 使用 Oodle 压缩，需要 oo2core 动态库"
        if "version" in low:
            return f"pak 版本无法识别：{text[:80]}"
        return text[:140]

    @property
    def errors(self) -> list[str]:
        return list(self._errors)

    @property
    def encrypted(self) -> bool:
        return any("加密" in e for e in self._errors)

    @property
    def oodle_missing(self) -> bool:
        return any("Oodle" in e for e in self._errors)

    def entries(self) -> list[str]:
        return list(self.index.keys())

    def owner(self, entry: str) -> str:
        i = self.index.get(entry)
        return self.readers[i][0] if i is not None else ""

    def read(self, entry: str) -> bytes:
        i = self.index.get(entry)
        if i is None:
            raise PakError(f"pak 里没有 {entry}")
        return self.readers[i][1].get(entry)

    def read_optional(self, entry: str) -> bytes:
        try:
            return self.read(entry)
        except Exception:
            return b""

    def close(self):
        self.readers = []
        self.index = {}


def find_paks(root: str) -> list[str]:
    """在项目目录里找 pak（优先 Content/Paks），返回按名字排序的列表。"""
    p = Path(root)
    if p.is_file():
        return [str(p)] if p.suffix.lower() in (".pak", ".utoc") else []
    paks_dir = p / "Content" / "Paks"
    cand: list[Path] = []
    if paks_dir.is_dir():
        cand = sorted([f for f in paks_dir.iterdir() if f.suffix.lower() == ".pak"])
    if not cand:
        cand = sorted(p.rglob("*.pak"))
    return [str(f) for f in cand]


def probe_paks(paks: list[str], aes_key: str = "") -> dict:
    """轻量探测：能不能打开、版本、是否加密、是否缺 Oodle。"""
    if not paks:
        return {"ok": False, "error": "没有 pak", "encrypted": False, "oodle": False, "versions": []}
    try:
        ps = PakSet(paks, aes_key)
    except PakError as ex:
        msg = str(ex)
        return {"ok": False, "error": msg, "encrypted": "加密" in msg,
                "oodle": "Oodle" in msg, "versions": []}
    try:
        return {"ok": True, "error": "", "encrypted": bool(ps.encrypted),
                "oodle": bool(ps.oodle_missing),
                "versions": sorted(set(ps.versions.values())),
                "entry_count": len(ps.index)}
    finally:
        ps.close()

"""Unreal Engine 资源读取层（只读）。

P0 范围：
- pak / IoStore 容器读取（依赖 repak，AES 加密 pak 需要密钥）
- uasset 包头解析（summary / 名称表 / 导入表 / 导出表）
- 由导出表首个对象的类名推断资源类型

不做写回，不修改游戏文件。
"""
from __future__ import annotations

from .index import UEScanJob, get_saved_key, find_paks
from .pak import PakError, PakSet, pak_version_label
from .uasset import UAssetError, parse_uasset

__all__ = [
    "PakSet", "PakError", "pak_version_label", "find_paks",
    "UEScanJob", "get_saved_key", "UAssetError", "parse_uasset",
]

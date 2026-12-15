"""生成一个小型 UE4.27 测试 pak（zlib 压缩），用于只读链路自测。

内容：
- Game/Content/Test/T_Icon.uasset/.uexp   Texture2D PF_B8G8R8A8 64x64 渐变+棋盘
- Game/Content/Test/T_Dxt.uasset/.uexp    Texture2D PF_DXT1       64x64 同一画面的 BC1 压缩

用合成的 uasset 头（UE4.27 = 522）验证：pak 读取 → 包头解析 → 贴图解码 → 原包导出。
"""
from __future__ import annotations

import struct
from pathlib import Path

import repak

UE4 = 522
EXPORT_STRUCT = 44          # class/super/template/outer/name(8)/flags/size(8)/offset(8)


def _fstr(s: str) -> bytes:
    b = s.encode("utf-8") + b"\x00"
    return struct.pack("<i", len(b)) + b


def _fname(idx: int, num: int = 0) -> bytes:
    return struct.pack("<ii", idx, num)


def _bc1_encode(rgb: bytes, w: int, h: int) -> bytes:
    """朴素 BC1：每 4x4 块用对角两色做端点，块内统一取端点色（够验证解码链路）。"""
    out = bytearray()
    for by in range(0, h, 4):
        for bx in range(0, w, 4):
            px = []
            for y in range(4):
                for x in range(4):
                    i = ((by + y) * w + (bx + x)) * 3
                    px.append((rgb[i], rgb[i + 1], rgb[i + 2]))
            lo = min(px, key=sum)
            hi = max(px, key=sum)

            def to565(c):
                return ((c[0] >> 3) << 11) | ((c[1] >> 2) << 5) | (c[2] >> 3)

            c0, c1 = to565(hi), to565(lo)
            if c0 < c1:
                c0, c1 = c1, c0
            out += struct.pack("<HHI", c0, c1, 0)
    return bytes(out)


def build_uasset(entry_name: str, pixels: bytes, w: int, h: int, fmt: str) -> tuple[bytes, bytes]:
    """返回 (uasset, uexp)；uexp 里是导出数据（贴图平台数据 + 内联像素）。"""
    names = ["Texture2D", "/Script/Engine", entry_name, "Class", "Package"]
    name_blob = b"".join(_fstr(n) + struct.pack("<I", 0) for n in names)

    imports = (_fname(1) + _fname(4) + struct.pack("<i", 0) + _fname(1)   # /Script/Engine 这个包
               + _fname(1) + _fname(0) + struct.pack("<i", 0) + _fname(0))  # 类：Texture2D

    # ---- uexp: FTexturePlatformData ----
    body = bytearray()
    body += struct.pack("<iiI", w, h, 1)          # SizeX / SizeY / PackedData(NumSlices=1)
    body += _fstr(fmt)
    body += struct.pack("<i", 0)                  # FirstMipToSerialize
    body += struct.pack("<i", 1)                  # mipCount
    body += struct.pack("<B", 1)                  # cooked 标记（UE4 熟包）
    pixel_off = len(body) + 20 + 12               # flags+count+size+offset(8) + SizeX/Y/Z
    body += struct.pack("<II", 0x40, len(pixels))  # BULK_ForceInlinePayload / ElementCount
    body += struct.pack("<I", len(pixels))        # SizeOnDisk
    body += struct.pack("<q", pixel_off)          # OffsetInFile（uexp 内绝对位置）
    body += struct.pack("<iii", w, h, 1)          # Mip SizeX / SizeY / SizeZ
    assert len(body) == pixel_off, (len(body), pixel_off)
    body += pixels
    body += struct.pack("<B", 0)                  # bIsVirtual
    uexp = bytes(body)

    def summary(name_off: int, import_off: int, export_off: int, total_header: int) -> bytes:
        b = bytearray()
        b += struct.pack("<I", 0x9E2A83C1)        # tag
        b += struct.pack("<i", -7)                # legacy
        b += struct.pack("<i", 864)               # LegacyUE3Version
        b += struct.pack("<i", UE4)               # UE4Version
        b += struct.pack("<i", 0)                 # LicenseeVersion
        b += struct.pack("<i", 0)                 # CustomVersionCount
        b += struct.pack("<i", total_header)      # TotalHeaderSize
        b += _fstr("")                            # FolderName
        b += struct.pack("<I", 0x80000000)        # PackageFlags = PKG_FilterEditorOnly（熟包）
        b += struct.pack("<ii", len(names), name_off)
        # 熟包：PKG_FilterEditorOnly，因此不写 LocalizationId；Gatherable 仍照写
        b += struct.pack("<ii", 0, 0)             # GatherableTextData
        b += struct.pack("<ii", 1, export_off)    # ExportCount / Offset
        b += struct.pack("<ii", 2, import_off)    # ImportCount / Offset
        return bytes(b)

    # 迭代两次让偏移收敛
    head = summary(0, 0, 0, 0)
    name_off = len(head)
    import_off = name_off + len(name_blob)
    export_off = import_off + len(imports)
    head = summary(name_off, import_off, export_off, export_off + EXPORT_STRUCT)

    serial_offset = len(head) + len(name_blob) + len(imports) + EXPORT_STRUCT
    export = struct.pack("<iiii", -2, 0, 0, 0) + _fname(2) + struct.pack("<I", 0)
    export += struct.pack("<qq", len(uexp), serial_offset)
    assert len(export) == EXPORT_STRUCT, len(export)
    uasset = head + name_blob + imports + export
    assert len(uasset) == serial_offset, (len(uasset), serial_offset)
    return uasset, uexp


def _make_image(w: int = 64, h: int = 64):
    from PIL import Image
    img = Image.new("RGB", (w, h))
    for y in range(h):
        for x in range(w):
            img.putpixel((x, y), (x * 4 % 256, y * 4 % 256, 128 if (x // 8 + y // 8) % 2 else 60))
    return img


def make_sample_pak(out_pak: str | Path) -> Path:
    w = h = 64
    img = _make_image(w, h)
    bgra = bytearray()
    for y in range(h):
        for x in range(w):
            r, g, b = img.getpixel((x, y))
            bgra += bytes((b, g, r, 255))
    bc1 = _bc1_encode(img.tobytes(), w, h)

    a_u, a_x = build_uasset("T_Icon", bytes(bgra), w, h, "PF_B8G8R8A8")
    b_u, b_x = build_uasset("T_Dxt", bc1, w, h, "PF_DXT1")

    out = Path(out_pak)
    out.parent.mkdir(parents=True, exist_ok=True)
    writer = (repak.PakBuilder()
              .compression([repak.Compression.ZLIB])
              .writer(str(out), version=repak.Version.V11))
    writer.write_file("Game/Content/Test/T_Icon.uasset", a_u)
    writer.write_file("Game/Content/Test/T_Icon.uexp", a_x)
    writer.write_file("Game/Content/Test/T_Dxt.uasset", b_u)
    writer.write_file("Game/Content/Test/T_Dxt.uexp", b_x)
    writer.write_index()
    return out


if __name__ == "__main__":
    p = make_sample_pak(Path(__file__).with_name("out") / "ue_sample.pak")
    print("written", p, p.stat().st_size, "bytes")

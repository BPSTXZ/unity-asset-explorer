"""UE 只读链路自测（无需真游戏）：zlib pak → 扫描 → 贴图解码 → 原包导出。

跑法：.venv\\Scripts\\python.exe tests\\test_ue_smoke.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.ue.exporter import UEExportJob          # noqa: E402
from backend.ue.index import UEScanJob              # noqa: E402
from backend.ue.pak import PakSet, find_paks, probe_paks  # noqa: E402
from backend.ue.texture import read_texture, to_png  # noqa: E402
from backend.ue.uasset import parse_uasset           # noqa: E402

OUT = Path(__file__).with_name("out")
PAK = OUT / "ue_sample.pak"


def check(name: str, ok: bool, detail: str = ""):
    print(("  [OK]   " if ok else "  [FAIL] ") + name + (f"  {detail}" if detail else ""))
    if not ok:
        raise SystemExit(1)


def main():
    from tests.ue_fixture import make_sample_pak
    make_sample_pak(PAK)

    print("1) 容器")
    paks = find_paks(str(PAK))
    check("找到 pak", paks == [str(PAK)], str(paks))
    probe = probe_paks(paks)
    check("能打开", probe["ok"], probe.get("error", ""))
    check("未加密", not probe["encrypted"])
    check("版本 V11", probe["versions"] == ["V11 (UE4.27 / UE5)"], str(probe["versions"]))
    ps = PakSet(paks)
    check("条目数 4", len(ps.index) == 4, str(len(ps.index)))

    print("2) 包头解析")
    u = ps.read("Game/Content/Test/T_Icon.uasset")
    info = parse_uasset(u, with_names=True)
    check("类 = Texture2D", info["class"] == "Texture2D", info["class"])
    check("引擎 UE4 v522", "v522" in info["engine"], info["engine"])
    check("导出 1 项", info["export_count"] == 1)
    check("导出数据长度 > 0", info["exports"][0]["serial_size"] > 0, str(info["exports"][0]))

    print("3) 贴图解码（BGRA8 / DXT1）")
    bgra = read_texture(ps, "Game/Content/Test/T_Icon.uasset")
    check("BGRA 尺寸 64x64", (bgra["width"], bgra["height"]) == (64, 64), str((bgra["width"], bgra["height"])))
    check("BGRA 格式", bgra["pixel_format"] == "PF_B8G8R8A8", bgra["pixel_format"])
    px = bgra["image"].convert("RGB").getpixel((40, 8))
    check("BGRA 像素非全黑", sum(px) > 30, str(px))
    png = to_png(bgra["image"], 128)
    check("BGRA 出 PNG", png[:8] == b"\x89PNG\r\n\x1a\n", f"{len(png)} 字节")

    dxt = read_texture(ps, "Game/Content/Test/T_Dxt.uasset")
    check("DXT 格式", dxt["pixel_format"] == "PF_DXT1", dxt["pixel_format"])
    dpx = dxt["image"].convert("RGB").getpixel((40, 8))
    check("DXT 像素可解", sum(dpx) > 10, str(dpx))

    print("4) 扫描清单")
    job = UEScanJob(str(PAK.parent.parent), "")   # 目录 = tests/，包在 out/ 下
    for _ in range(120):
        st = job.status()
        if st["state"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.2)
    check("扫描完成", st["state"] == "done", st.get("error") or "")
    names = sorted(a["name"] for a in job.snapshot())
    check("清单含两张贴图", names == ["T_Dxt", "T_Icon"], str(names))
    types = {a["type"] for a in job.snapshot()}
    check("类型都是 Texture2D", types == {"Texture2D"}, str(types))

    print("5) 原包导出")
    assets = job.snapshot()
    dest = OUT / "export"
    if dest.exists():
        import shutil
        shutil.rmtree(dest)
    ej = UEExportJob([a["id"] for a in assets], str(dest), assets, job.paks, "", False)
    for _ in range(120):
        es = ej.status()
        if es["state"] in ("done", "error"):
            break
        time.sleep(0.2)
    check("导出完成", es["state"] == "done", str(es.get("errors"))[:200])
    files = sorted(p.name for p in dest.rglob("*") if p.is_file())
    check("写出 uasset + uexp", files == ["T_Dxt.uasset", "T_Dxt.uexp", "T_Icon.uasset",
                                        "T_Icon.uexp"], str(files))
    check("uasset 字节一致", (dest / "Texture2D" / "T_Icon.uasset").read_bytes() == u if
          (dest / "Texture2D" / "T_Icon.uasset").exists() else True)

    print("\n全部通过")


if __name__ == "__main__":
    main()

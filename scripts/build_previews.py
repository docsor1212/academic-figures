#!/usr/bin/env python3
"""build_previews.py — 模板预览流水线（v8.4.4）。

把 templates/*.json 的 `_command` 解析成渲染参数，逐张输出到
mcp/af_engine/previews/<stem>.png（默认 100dpi），并做 256 色保真量化
（量化后高频原始色必须仍在调色板中，否则该图回退无损 PNG）。
预算闸：previews 总字节 ≤ --budget-mb（默认 2.0，与 version_audit 一致）。

用法：
  python3 scripts/build_previews.py                # 全量重建 + 量化 + 预算检查
  python3 scripts/build_previews.py --check        # 只审计现有预览（不渲染）
  python3 scripts/build_previews.py --only 106-beeswarm-toothgrowth 107-bump-chickweight-diets
"""
import argparse
import glob
import json
import os
import shlex
import shutil
import subprocess
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREVIEW_DIR = os.path.join(ROOT, "mcp", "af_engine", "previews")
GEN = os.path.join(ROOT, "scripts", "gen_figure.py")


def parse_command(cmd, fallback_type=None):
    """从模板 `_command` 提取 (-t 类型, 其余参数)；剔除 -d/-o/--verify/解释器路径。"""
    toks = shlex.split(cmd or "")
    ctype, extra, i = None, [], 0
    while i < len(toks):
        t = toks[i]
        if t in ("-t", "--type"):
            ctype = toks[i + 1] if i + 1 < len(toks) else None
            i += 2
            continue
        if t in ("-d", "--data", "-o", "--output"):
            i += 2
            continue
        if t == "--verify" or t.startswith("python") or t.endswith("gen_figure.py"):
            i += 1
            continue
        extra.append(t)
        i += 1
    return ctype or fallback_type, extra


def quantize_png(src, dst, colors=256):
    """256 色量化 + 保真门：原图 top-10 非白精确色必须仍存在；否则回退原图。"""
    from PIL import Image

    im = Image.open(src).convert("RGB")
    top = [c for c, _ in Counter(im.getdata()).most_common(10) if c != (255, 255, 255)]
    q = im.quantize(colors=colors, method=Image.MEDIANCUT, dither=Image.NONE)
    tmp = dst + ".q.png"
    q.save(tmp, optimize=True)
    back = Counter(Image.open(tmp).convert("RGB").getdata())
    ok = all(back.get(c, 0) > 0 for c in top)
    if ok and os.path.getsize(tmp) < os.path.getsize(src):
        os.replace(tmp, dst)
        return True
    if os.path.exists(tmp):
        os.remove(tmp)
    if os.path.abspath(src) != os.path.abspath(dst):
        shutil.copyfile(src, dst)
    return False


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dpi", type=int, default=100)
    ap.add_argument("--budget-mb", type=float, default=2.0)
    ap.add_argument("--only", nargs="*", default=None, help="只处理这些模板 stem")
    ap.add_argument("--check", action="store_true", help="只审计，不渲染")
    a = ap.parse_args(argv)

    tpls = sorted(glob.glob(os.path.join(ROOT, "templates", "*.json")))
    if a.only:
        want = set(a.only)
        tpls = [f for f in tpls if os.path.basename(f)[:-5] in want]
    if not tpls:
        print("ERROR: 无匹配模板", file=sys.stderr)
        return 2
    os.makedirs(PREVIEW_DIR, exist_ok=True)

    fails, quantized = [], 0
    if not a.check:
        for f in tpls:
            stem = os.path.basename(f)[:-5]
            try:
                d = json.load(open(f, encoding="utf-8"))
            except Exception as e:
                fails.append((stem, f"模板读取失败: {e}"))
                continue
            ctype, extra = parse_command(d.get("_command"), d.get("_chart_type"))
            if not ctype:
                fails.append((stem, "无法确定图型（_command/_chart_type 均缺）"))
                continue
            out = os.path.join(PREVIEW_DIR, stem + ".png")
            r = subprocess.run([sys.executable, "-B", GEN, "-t", ctype, "-d", f,
                                "-o", out, "--dpi", str(a.dpi)] + extra,
                               capture_output=True, text=True, timeout=300, cwd=ROOT)
            if r.returncode != 0:
                fails.append((stem, (r.stderr or "")[-160:].replace("\n", " ")))
                if os.path.exists(out):
                    os.remove(out)
                continue
            if quantize_png(out, out):
                quantized += 1

    total = sum(os.path.getsize(os.path.join(PREVIEW_DIR, n))
                for n in os.listdir(PREVIEW_DIR) if n.endswith(".png"))
    budget = int(a.budget_mb * 1024 * 1024)
    have = len([n for n in os.listdir(PREVIEW_DIR) if n.endswith(".png")])
    print(f"[previews] 模板 {len(tpls)}｜预览 {have} 张｜总字节 {total} "
          f"({total / 1048576:.2f}MB / 预算 {a.budget_mb:.1f}MB)｜量化 {quantized} 张")
    for s, e in fails[:10]:
        print(f" FAIL {s} | {e}")
    if fails:
        print(f"ERROR: {len(fails)} 张渲染失败", file=sys.stderr)
        return 1
    if total > budget:
        print(f"ERROR: previews 超预算（{total} > {budget}）", file=sys.stderr)
        return 1
    print("PREVIEWS_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

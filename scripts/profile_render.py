#!/usr/bin/env python3
"""profile_render.py — 渲染性能剖析（v8.4.4）。

对一组代表性模板逐张计时（含解释器冷启动），输出 JSON：
  {"import_ms": ..., "charts": [{"stem","type","ms","bytes"}...], "total_ms": ...}
用途：发版前对比优化收益、定位慢图型；不参与渲染逻辑。

用法：
  python3 scripts/profile_render.py                     # 默认 8 张代表图
  python3 scripts/profile_render.py --repeat 3          # 每张重复 3 次取中位
  python3 scripts/profile_render.py --out /tmp/prof.json
"""
import argparse
import glob
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GEN = os.path.join(ROOT, "scripts", "gen_figure.py")

# 代表性图型（若模板缺失则跳过）：分类柱/折线/热图/流程/山脊/蜂群/bump/森林
DEFAULT_STEMS = [
    "01-meta-forest", "02-rct-baseline-bar", "05-correlation-heatmap",
    "04-diagnostic-roc", "106-beeswarm-toothgrowth", "107-bump-chickweight-diets",
    "89-composite-pbc", "flow",
]


def chart_type_of(path):
    d = json.load(open(path, encoding="utf-8"))
    cmd = d.get("_command", "")
    toks = cmd.split()
    for i, t in enumerate(toks):
        if t in ("-t", "--type") and i + 1 < len(toks):
            return toks[i + 1]
    return d.get("_chart_type") or "bar"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--stems", nargs="*", default=None)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)

    stems = a.stems or DEFAULT_STEMS
    have = {os.path.basename(p)[:-5]: p for p in glob.glob(os.path.join(ROOT, "templates", "*.json"))}
    picks = [(s, have[s]) for s in stems if s in have]
    if not picks:
        print("ERROR: 无可用模板", file=sys.stderr)
        return 2

    t0 = time.perf_counter()
    subprocess.run([sys.executable, "-B", "-c", "import sys; sys.path.insert(0, 'scripts'); import gen_figure"],
                   cwd=ROOT, capture_output=True, timeout=300)
    import_ms = round((time.perf_counter() - t0) * 1000, 1)

    charts, t_all = [], time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="afprof_") as td:
        for stem, path in picks:
            ctype = chart_type_of(path)
            times, size = [], 0
            for k in range(max(1, a.repeat)):
                out = os.path.join(td, f"{stem}_{k}.png")
                s = time.perf_counter()
                r = subprocess.run([sys.executable, "-B", GEN, "-t", ctype, "-d", path,
                                    "-o", out, "--dpi", "100"],
                                   cwd=ROOT, capture_output=True, text=True, timeout=300)
                ms = (time.perf_counter() - s) * 1000
                if r.returncode != 0:
                    ms = None
                    break
                times.append(ms)
                size = os.path.getsize(out)
            charts.append({"stem": stem, "type": ctype,
                           "ms": round(statistics.median(times), 1) if times else None,
                           "bytes": size, "ok": bool(times)})
            flag = "" if times else "  FAIL"
            print(f"  {stem:34s} {ctype:12s} "
                  f"{(str(round(statistics.median(times), 1)) + ' ms') if times else 'FAILED':>10s}{flag}")
    rep = {"import_ms": import_ms, "charts": charts,
           "total_ms": round((time.perf_counter() - t_all) * 1000, 1),
           "repeat": max(1, a.repeat), "python": sys.version.split()[0]}
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False, indent=1)
        print(f"[profile] → {a.out}")
    print(json.dumps(rep, ensure_ascii=False))
    return 0 if all(c["ok"] for c in charts) else 1


if __name__ == "__main__":
    sys.exit(main())

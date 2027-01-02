#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v9.3.0 视觉自审管线：出图即五镜机械闸（交付分辨率测量，hardcode 进保存路径）。

五镜判据全部来自 9.1.0/9.2.0 评审实锤：
  ① 边界墨迹   margin_ink   —— 图面四边 20px@交付dpi 无非白墨迹（AF-5 墨迹扫描法）
  ② 文本出格   text_escape  —— 文本 bbox ⊆ figure 画布 ±1px（块级出格由各图型终检负责，如 treemap）
  ③ 文字互压   text_overlap —— 同画布文本 bbox 两两相交 >35% 小方面积（同锚点/同源豁免）
  ④ 对比度     contrast     —— 文本色 vs 宿主面色 WCAG<3:1（大字域，gamma 展开）
  ⑤ 测量一致性 dpi_sync     —— 测量 dpi == 交付 dpi（AF-5：hinting 非线性盲区）

语义：默认只报不拦（违例→stderr 摘要+可选 JSON 报告，退出码不变）；
--self-audit-fail 时任何违例→调用方 exit 7。报告结构：
{"dpi":…, "checks": {"margin_ink":N, "text_escape":N, "text_overlap":N,
                     "contrast":N, "dpi_sync":"ok|violation"}, "violations":[…], "total":N}
确定性：自审不改任何 artist（只读量测），同输入同报告。
"""
from __future__ import annotations

import json
import re
import sys


def _rel_lum(rgb):
    """sRGB 相对亮度（WCAG，gamma 展开）——原始 sRGB 加权会高估金色等亮色（AF-2 教训）。"""
    def _lin(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = rgb[:3]
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast(c1, c2):
    a, b = _rel_lum(c1), _rel_lum(c2)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def _bbox_overlap_frac(a, b):
    """b 与 a 的相交面积占较小 bbox 的比例（0~1）。"""
    ix0, ix1 = max(a.x0, b.x0), min(a.x1, b.x1)
    iy0, iy1 = max(a.y0, b.y0), min(a.y1, b.y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    small = min((a.x1 - a.x0) * (a.y1 - a.y0), (b.x1 - b.x0) * (b.y1 - b.y0))
    return inter / small if small else 0.0


def _margin_ink(fig, dpi, band=20):
    """四边 20px@dpi 非白墨迹像素数（AF-5 墨迹扫描法）。"""
    import numpy as _np
    _d0 = fig.dpi
    fig.set_dpi(dpi)
    fig.canvas.draw()
    buf = _np.asarray(fig.canvas.buffer_rgba())[:, :, :3].astype(int)
    fig.set_dpi(_d0)
    h, w, _ = buf.shape
    b = min(band, h // 4, w // 4)
    edge = _np.ones((h, w), dtype=bool)
    edge[b:h - b, b:w - b] = False
    ink = buf.sum(axis=2) < 720
    return int((edge & ink).sum())


def _text_records(fig, ren):
    """收集 (text, bbox, color_rgb, face_rgb)——face=文本中心下方面色（patch 优先，缺省 axes/figure）。"""
    from matplotlib.colors import to_rgba
    recs = []
    for ax in fig.axes:
        patches = [(p.get_window_extent(renderer=ren), to_rgba(p.get_facecolor())[:3])
                   for p in ax.patches]
        ax_face = to_rgba(ax.get_facecolor())[:3]
        fig_face = to_rgba(fig.get_facecolor())[:3]
        for t in ax.texts:
            if not t.get_text().strip():
                continue
            tb = t.get_window_extent(renderer=ren)
            cx, cy = (tb.x0 + tb.x1) / 2, (tb.y0 + tb.y1) / 2
            face = fig_face
            for pb, pfc in patches:
                if pb.x0 <= cx <= pb.x1 and pb.y0 <= cy <= pb.y1:
                    face = pfc
                    break
            else:
                if ax_face[:3] != (0, 0, 0, 0) and ax_face[:3] != (1, 1, 1):
                    face = ax_face
            recs.append((t, tb, to_rgba(t.get_color())[:3], face))
    return recs


def self_audit(fig, dpi, report_path=None, fail=False):
    """五镜自审主入口（只读量测，不改 artist，同输入同报告）。返回违例总数。"""
    violations = []
    checks = {}
    _d0 = fig.dpi
    checks["dpi_sync"] = f"measurement-at-delivery-dpi({dpi})"  # AF-5：测量统一在交付分辨率（fig.dpi 非交付机制，信息性不计数）
    fig.set_dpi(int(dpi))
    fig.canvas.draw()
    ren = fig.canvas.get_renderer()
    fw, fh = fig.get_size_inches() * dpi

    # ① 边界墨迹
    n_ink = _margin_ink(fig, int(dpi))
    checks["margin_ink"] = n_ink
    if n_ink > 0:
        violations.append({"check": "margin_ink", "detail": f"四边 20px 墨迹 {n_ink}px"})

    recs = _text_records(fig, ren)
    # ② 文本出格（figure 画布 ±1px）
    n_escape = 0
    for t, tb, _, _f in recs:
        if tb.x0 < -1 or tb.x1 > fw + 1 or tb.y0 < -1 or tb.y1 > fh + 1:
            n_escape += 1
            violations.append({"check": "text_escape", "detail": f"'{t.get_text()[:14]}' 出画布"})
    checks["text_escape"] = n_escape
    # ③ 文字互压（相交 >35% 小方面积；同锚点豁免）
    n_overlap = 0
    for i in range(len(recs)):
        for j in range(i + 1, len(recs)):
            ta, ba, _, _fa = recs[i]
            tb_, bb, _, _fb = recs[j]
            ca = ((ba.x0 + ba.x1) / 2, (ba.y0 + ba.y1) / 2)
            cb = ((bb.x0 + bb.x1) / 2, (bb.y0 + bb.y1) / 2)
            if abs(ca[0] - cb[0]) < 1 and abs(ca[1] - cb[1]) < 1:
                continue  # 同锚点（双行标签等）
            if _bbox_overlap_frac(ba, bb) > 0.35:
                n_overlap += 1
                violations.append({"check": "text_overlap",
                                   "detail": f"'{ta.get_text()[:10]}' × '{tb_.get_text()[:10]}'"})
    checks["text_overlap"] = n_overlap
    # ④ 对比度（文本 vs 宿主面色，<3:1 计违例）
    n_contrast = 0
    for t, tb, tc, fc in recs:
        if _contrast(tc, fc) < 3.0:
            n_contrast += 1
            violations.append({"check": "contrast",
                               "detail": f"'{t.get_text()[:14]}' 对比 {_contrast(tc, fc):.2f}:1 <3:1"})
    checks["contrast"] = n_contrast

    fig.set_dpi(_d0)
    report = {"dpi": int(dpi), "checks": checks, "violations": violations,
              "total": len(violations)}
    if report_path:
        import json as _json
        import io as _io
        _io.open(report_path, "w", encoding="utf-8").write(
            _json.dumps(report, ensure_ascii=False, indent=1))
    n = len(violations)
    if n:
        print(f"自审五镜：违例 {n}（墨迹 {checks['margin_ink']} 出格 {checks['text_escape']} "
              f"互压 {checks['text_overlap']} 对比 {checks['contrast']} dpi {checks['dpi_sync']}）"
              + ("" if not fail else "；--self-audit-fail 生效"), file=sys.stderr)
        if fail:
            raise SystemExit(7)
    return n


def add_selfaudit_args(parser):
    """v9.3.0 自审旗标：--self-audit-report PATH（JSON 报告落盘）/ --self-audit-fail（违例→exit 7）。"""
    parser.add_argument("--self-audit-report", default=None, metavar="PATH",
                        help="五镜自审 JSON 报告落盘路径（默认仅 stderr 摘要）")
    parser.add_argument("--self-audit-fail", action="store_true",
                        help="自审违例→退出码 7（默认只报不拦）")

# ══════════════════════════════════════════════════════════════════════════
# v9.9.0 图意审校（Decision Review）——matplotgym（arXiv 2612.08586）六决策
# 维度启发：数据选择/聚合、编码、叠加层、面板、轴变换、系列覆盖。确定性机械
# 规则审校「审稿级/发表级」常见决策缺陷，不阻断渲染（--review 启用；--review-fail
# → 有 warn 时 exit 8；--review-out PATH 落 JSON）。
# 规则 13 条（另 internal review_error 内部异常标记→记为 warn 不进 A）：
#   missing_ylabel / missing_xlabel / dual_axis_labels / dual_axis_scale_gap /
#   truncated_baseline / series_color_overload / cvd_theme / log_scale_invalid /
#   high_density_scatter / sig_no_test / pct_no_denominator / crowded_bar / tiny_groups
# 分级：A=0 warn=B；B=1；C=2-3；D=4+（4 warn 可达：stacked_bar 无 ylabel+>8 系列+log+无分母）
# ══════════════════════════════════════════════════════════════════════════
# 数值型 y 轴需要 ylabel/单位的图型（分类轴横置型另算 xlabel）
_YLABEL_TYPES = {
    "bar", "grouped_bar", "stacked_bar", "line", "scatter", "box", "boxplot",
    "violin", "paired", "slope", "dumbbell", "lollipop", "waterfall", "swimmer",
    "ridgeline", "raincloud", "beeswarm",
}
_XLABEL_TYPES = {"hbar", "horizontal_bar"}
_DENSE_TYPES = {"scatter", "beeswarm", "raincloud"}


def _series_count(data):
    """估算系列数（多系列由颜色区分的图型）。groups 可为 dict（beeswarm 模板形态）或 list。"""
    if not isinstance(data, dict):
        return 0
    for k in ("series", "datasets"):
        v = data.get(k)
        if isinstance(v, dict):
            return len(v)
    v = data.get("groups")
    if isinstance(v, dict):
        return len(v)
    if isinstance(v, list):
        return len(set(str(x) for x in v))
    n = 0
    for k in ("left", "right"):
        v = data.get(k)
        if isinstance(v, dict):
            n += len(v)
    return n


def _iter_numbers(data):
    """递归遍历全部数值（list/dict 任意嵌套——forest/rcs 的 points:[{...}] 亦可）。"""
    if isinstance(data, dict):
        for v in data.values():
            for x in _iter_numbers(v):
                yield x
    elif isinstance(data, (list, tuple)):
        for v in data:
            for x in _iter_numbers(v):
                yield x
    elif isinstance(data, (int, float)) and not isinstance(data, bool):
        yield float(data)


def _nummax(vals):
    xs = [x for x in vals if isinstance(x, (int, float)) and not isinstance(x, bool)]
    return max(xs) if xs else 0


def run_review(chart_type, data, args=None, theme=None):
    """执行图意审校。永不抛异常（内部兜底）；返回结构化结果。"""
    findings = []

    def add(rule, severity, msg, hint=""):
        findings.append({"rule": rule, "severity": severity,
                         "message": msg, "hint": hint})

    try:
        ct = str(chart_type or "").strip().lower()
        d = data if isinstance(data, dict) else {}
        gargs = args

        def _arg(name, default=None):
            return getattr(gargs, name, default) if gargs is not None else default

        # --horizontal 的 bar/grouped_bar 等价 hbar（数值轴在 x 轴）：给轴标规则分流（W D4/R2）
        _eff = "hbar" if (ct in ("bar", "grouped_bar") and _arg("horizontal")) else ct

        # ① 轴标/单位 & 双轴 label（matplotgym D2 编码：轴角色）
        _yl = (str(d.get("ylabel") or d.get("y_label") or "").strip()
               or str(_arg("ylabel") or "").strip())
        _xl = (str(d.get("xlabel") or d.get("x_label") or "").strip()
               or str(_arg("xlabel") or "").strip())
        if _eff in _YLABEL_TYPES and not _yl:
            add("missing_ylabel", "warn",
                "数值 y 轴缺轴标题/单位——审稿人无法确认量纲",
                "加 --ylabel \"指标（单位）\" 或数据级 ylabel 字段")
        if _eff in _XLABEL_TYPES and not _xl:
            add("missing_xlabel", "warn",
                "横向条形图缺数值轴标题/单位",
                "加 --xlabel \"指标（单位）\" 或数据级 xlabel 字段")
        if ct == "dual_axis":
            _l = str(d.get("left_ylabel") or "").strip() or str(_arg("ylabel") or "").strip()
            _r = str(d.get("right_ylabel") or "").strip()
            if not _l or not _r:
                add("dual_axis_labels", "warn",
                    "双轴图左右轴均应标 ylabel（否则双轴读数无归属）",
                    "数据级 left_ylabel/right_ylabel 或必要时拆两图")
            _ls = d.get("left") if isinstance(d.get("left"), dict) else {}
            _rs = d.get("right") if isinstance(d.get("right"), dict) else {}
            _lmax = max([_nummax(v) for v in _ls.values()] or [0])
            _rmax = max([_nummax(v) for v in _rs.values()] or [0])
            if _lmax and _rmax and (_lmax / max(_rmax, 1e-9) > 50 or _rmax / max(_lmax, 1e-9) > 50):
                add("dual_axis_scale_gap", "info",
                    f"双轴量级差 >50×（左 {_lmax:g} / 右 {_rmax:g}）——双轴巧合易被误读为关联",
                    "考虑拆图或归一化（indexed）")

        # ② 截断基线：仅 dual_axis 的 left_floor 是引擎真字段（bar 无下限字段→不查；W D3）
        if ct == "dual_axis":
            v = d.get("left_floor")
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                add("truncated_baseline", "warn",
                    f"双轴左轴（柱）下限={v:g}>0——柱长比例失真（视觉夸大差异）",
                    "柱图基线保持 0；若必须截断，在标题/图注声明截断")

        # ③ 多系列仅靠颜色区分 / 色盲安全（matplotgym D2 编码）
        _ns = _series_count(d)
        if _ns > 8 and ct in ("grouped_bar", "line", "stacked_bar", "bar"):
            add("series_color_overload", "warn",
                f"{_ns} 个系列仅靠颜色区分——>8 系列难辨识且色盲不友好",
                "改为分面/子图、直接标注，或合并小类为「其他」")
        try:
            if theme is not None and _ns > 1 and not theme.get("colorblind_safe"):
                add("cvd_theme", "info",
                    "当前主题非色盲安全配色（多系列）",
                    "建议 --theme okabe-ito，或用 --palette 色盲友好板")
        except Exception:
            pass

        # ④ 对数轴非法值（matplotgym D5 轴变换）——W R1：按轴精确取数，不做全数据盲扫
        # （rcs 的 x=value 可为负合法；forest/subgroup 的 p 等元数据非轴值；默认对数轴按引擎推断）
        _lx, _ly = d.get("log_x"), d.get("log_y")
        if ct == "rcs" and _ly is None:
            _ly = True  # 引擎默认 log_y=True（af_draw rcs）
        if ct in ("forest", "subgroup") and _lx is None:
            _lab = str(d.get("est_label") or d.get("measure") or "HR").upper()
            _lx = _lab in ("HR", "OR", "RR")  # 引擎默认（比值效应量走对数轴）
        if ct in ("rcs", "forest", "subgroup") and _ly is None:
            _ly = False
        if ct in ("rcs", "forest", "subgroup") and _lx is None:
            _lx = False
        if _lx or _ly:
            def _allnums(obj):
                if isinstance(obj, (int, float)) and not isinstance(obj, bool):
                    yield float(obj)
                elif isinstance(obj, dict):
                    for v in obj.values():
                        yield from _allnums(v)
                elif isinstance(obj, (list, tuple)):
                    for v in obj:
                        yield from _allnums(v)

            def _collect_axis(obj, keys, out):
                """取 keys 指名子树下的全部数值（series:{name:[...]} 等嵌套形态全覆盖）。"""
                if isinstance(obj, dict):
                    for k in keys:
                        if k in obj:
                            out.extend(_allnums(obj[k]))
                    for k, v in obj.items():
                        if k not in keys and isinstance(v, (dict, list, tuple)):
                            _collect_axis(v, keys, out)
                elif isinstance(obj, (list, tuple)):
                    for v in obj:
                        if isinstance(v, (dict, list, tuple)):
                            _collect_axis(v, keys, out)
            _nums = []
            if ct in ("rcs", "forest", "subgroup"):
                # 效应轴数字：est/ci 家族（forest/subgroup 在 x；rcs 在 y）
                _collect_axis(d, ("est", "estimates", "ci_lo", "ci_hi", "ci_low", "ci_high"), _nums)
            else:
                if _ly:
                    _collect_axis(d, ("y", "values", "series", "datasets"), _nums)
                if _lx:
                    _collect_axis(d, ("x",), _nums)
            if _nums and any(v <= 0 for v in _nums):
                add("log_scale_invalid", "warn",
                    "对数轴数据含 ≤0 值（log 无定义）——会丢点或崩溃",
                    "过滤/替换非正值，或去掉 log_y/log_x 数据键改线性轴")

        # ⑤ 高密度散点（过绘）
        if ct in _DENSE_TYPES:
            n = 0
            if isinstance(d.get("x"), list) and isinstance(d.get("y"), list):
                n = min(len(d["x"]), len(d["y"]))
            elif isinstance(d.get("series"), dict):
                n = sum(len(v) for v in d["series"].values() if isinstance(v, list))
            if n > 2000:
                add("high_density_scatter", "warn",
                    f"散点 {n} 点过绘——单点不可辨、覆盖趋势被遮蔽",
                    "改 hexbin 密度图 / 分层抽样（--downsample）或分组分面")

        # ⑥ 显著性标注无检验名（统计卫生；W D7：查 --annotate 且英文 test 用词边界）
        sig_keys = [k for k in ("sig", "significance", "p_value", "stars", "p") if k in d]
        if sig_keys:
            has_test = any(k in d for k in ("test", "test_name", "method", "stat_test"))
            _ctx = (str(d.get("title") or "") + str(_arg("title") or "")
                    + str(_arg("annotate") or ""))
            _has_kw = any(k in _ctx for k in ("检验", "ANOVA", "卡方", "Wilcoxon",
                                              "log-rank", "秩和", "Mann-Whitney",
                                              "Kruskal", "Fisher"))
            if not _has_kw and not re.search(r"(?<![A-Za-z])test(?![A-Za-z])", _ctx, re.I):
                add("sig_no_test", "info",
                    f"数据含显著性标记（{','.join(sig_keys)}）但未见检验方法名",
                    "在标题/图注/--annotate 写明检验名（如 t 检验 / Wilcoxon）")

        # ⑦ 百分比堆叠无分母（W D5：词边界匹配 n=，防 mean=/min= 绕过；不截断）
        if ct == "stacked_bar" and d.get("percentage"):
            blob = (json.dumps(d, ensure_ascii=False) + str(_arg("title") or "")
                    + str(_arg("source") or ""))
            if not d.get("show_total") and not re.search(r"(?<![A-Za-z])[nN]\s*=", blob):
                add("pct_no_denominator", "warn",
                    "百分比堆叠未声明分母/样本量",
                    "加 show_total:true 或 --source 写明 N")

        # ⑧ 类别过密竖柱（编码可读性）
        if ct == "bar" and not _arg("horizontal"):
            cats = d.get("labels") or d.get("x")
            if isinstance(cats, list) and len(cats) > 18:
                add("crowded_bar", "info",
                    f"竖柱 {len(cats)} 类且需旋转刻度——横条/棒棒糖更易读",
                    "改 -t hbar 或 -t lollipop，或分面")

        # ⑨ 小组样本量（统计稳健性；W D8：含 groups dict 形态）
        if ct in ("box", "boxplot", "violin", "raincloud", "beeswarm"):
            _series = d.get("series") or d.get("datasets") or (
                d.get("groups") if isinstance(d.get("groups"), dict) else {})
            if isinstance(_series, dict):
                tiny = [k for k, v in _series.items()
                        if isinstance(v, list) and 0 < len(v) < 3]
                if tiny:
                    add("tiny_groups", "info",
                        f"组 {', '.join(map(str, tiny[:3]))} 样本 <3——分布统计脆弱",
                        "合并组或改原始点显示（beeswarm）")

    except Exception as _e:  # 审校自身永不影响渲染（W D6：内部异常记 warn，不降为 A）
        add("review_error", "warn", f"审校内部异常：{type(_e).__name__}: {_e}")

    warn = sum(1 for f in findings if f["severity"] == "warn")
    info = sum(1 for f in findings if f["severity"] == "info")
    grade = "A" if warn == 0 else ("B" if warn == 1 else ("C" if warn <= 3 else "D"))
    return {
        "chart_type": str(chart_type or ""),
        "grade": grade, "warn": warn, "info": info,
        "findings": findings,
    }


def format_review(result):
    """把审校结果格式化成 stderr 摘要块。"""
    try:
        r = result or {}
        fs = r.get("findings") or []
        head = f"[review] 图意审校 grade {r.get('grade', '?')}（warn {r.get('warn', 0)} / info {r.get('info', 0)}）"
        if not fs:
            return head + "—— 未见决策级缺陷"
        lines = [head]
        for f in fs:
            mark = "⚠" if f.get("severity") == "warn" else "·"
            line = f"  {mark} [{f.get('rule')}] {f.get('message')}"
            if f.get("hint"):
                line += f" → {f.get('hint')}"
            lines.append(line)
        return "\n".join(lines)
    except Exception:
        return "[review] 审校摘要生成失败"


def maybe_run_review(args, data, theme=None):
    """gen_figure 挂点：--review 时执行审校并打印/落盘；--review-fail 且有 warn → exit 8。"""
    if not getattr(args, "review", False):
        return None
    res = run_review(getattr(args, "type", ""), data, args, theme=theme)
    print(format_review(res), file=sys.stderr)
    out = getattr(args, "review_out", None)
    if out:
        try:
            with open(out, "w", encoding="utf-8") as fh:
                json.dump(res, fh, ensure_ascii=False, indent=1)
        except Exception as e:
            print(f"WARNING: review 报告写盘失败: {e}", file=sys.stderr)
    if getattr(args, "review_fail", False) and res.get("warn", 0) > 0:
        sys.exit(8)
    return res

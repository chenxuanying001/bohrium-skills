#!/usr/bin/env python3
"""Matplotlib figure loader, font fallback configurer, exact-canvas layout fitter, and source bitmap auditor."""
from __future__ import annotations

import importlib.util
import os
import re
import sys
import warnings
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.collections as mcoll
import matplotlib.colors as mcolors
import matplotlib.font_manager as fm
import matplotlib.image as mimage
import matplotlib.legend as mlegend
import matplotlib.lines as mlines
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import matplotlib.text as mtext
import numpy as np

from .spec_parser import ArtworkSpec, PT_PER_INCH
from .outline import outline_figure

SANS_EQUIVALENTS = [
    "Arial",
    "Helvetica",
    "Liberation Sans",
    "Arimo",
    "Nimbus Sans",
    "DejaVu Sans",
]
SERIF_EQUIVALENTS = [
    "Times New Roman",
    "Times",
    "Liberation Serif",
    "Tinos",
    "Nimbus Roman",
    "DejaVu Serif",
]
MONO_EQUIVALENTS = [
    "Courier New",
    "Courier",
    "Liberation Mono",
    "Cousine",
    "DejaVu Sans Mono",
]
CJK_FALLBACK_CANDIDATES = [
    "Noto Sans CJK SC",
    "Noto Sans SC",
    "Source Han Sans SC",
    "Source Han Sans CN",
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "Droid Sans Fallback",
    "Microsoft YaHei",
    "SimHei",
    "PingFang SC",
    "Noto Serif CJK SC",
    "Noto Serif SC",
    "Source Han Serif SC",
    "SimSun",
]


def register_custom_fonts(extra_dirs: list[Path] | None = None) -> list[str]:
    """Scan runtime /input and environment directories for bundled .ttf/.otf/.ttc fonts and register them."""
    registered: list[str] = []
    search_roots = list(extra_dirs or []) + [
        Path("/input"),
        Path("/app/environment"),
        Path("/environment"),
        Path("environment"),
    ]
    seen_files: set[str] = set()
    for root in search_roots:
        try:
            if not root.is_dir():
                continue
            for fp in root.rglob("*"):
                if fp.is_file() and fp.suffix.lower() in (".ttf", ".otf", ".ttc"):
                    fstr = str(fp.resolve())
                    if fstr in seen_files:
                        continue
                    seen_files.add(fstr)
                    try:
                        fm.fontManager.addfont(fstr)
                        registered.append(fstr)
                    except Exception:
                        pass
        except Exception:
            continue
    return registered


def get_installed_font_names() -> dict[str, str]:
    """Return mapping of lowercase font name -> canonical installed font name (excluding LastResort)."""
    installed: dict[str, str] = {}
    for entry in fm.fontManager.ttflist:
        name = getattr(entry, "name", "")
        if not name or "lastresort" in name.lower():
            continue
        installed.setdefault(name.lower(), name)
    return installed


def build_font_fallback_chain(requested_families: list[str]) -> tuple[list[str], dict[str, Any]]:
    """Construct an ordered list of installed font names enabling Matplotlib per-glyph multi-font fallback."""
    installed = get_installed_font_names()
    chain: list[str] = []
    exact_matches: list[str] = []
    substituted_from: dict[str, str] = {}

    def _add(name: str) -> bool:
        real = installed.get(name.lower())
        if real and real not in chain:
            chain.append(real)
            return True
        return False

    for req in requested_families:
        rl = req.strip().lower()
        if rl in installed:
            _add(req)
            exact_matches.append(installed[rl])
        elif rl in ("sans-serif", "sans"):
            for cand in SANS_EQUIVALENTS:
                if _add(cand):
                    exact_matches.append(chain[-1])
                    break
        elif rl in ("serif",):
            for cand in SERIF_EQUIVALENTS:
                if _add(cand):
                    exact_matches.append(chain[-1])
                    break
        elif rl in ("monospace", "mono"):
            for cand in MONO_EQUIVALENTS:
                if _add(cand):
                    exact_matches.append(chain[-1])
                    break
        else:
            # Find metric-compatible group if proprietary font is absent on Linux container
            equiv_group = SANS_EQUIVALENTS
            if any(k in rl for k in ("times", "serif", "georgia", "garamond", "palatino", "cambria", "song")):
                equiv_group = SERIF_EQUIVALENTS
            elif any(k in rl for k in ("courier", "mono", "consolas", "menlo", "fira")):
                equiv_group = MONO_EQUIVALENTS
            for cand in equiv_group:
                if cand.lower() in installed:
                    _add(cand)
                    substituted_from[req] = installed[cand.lower()]
                    break

    # Ensure crisp Latin + Greek/math superscripts/minus coverage
    if not chain:
        for cand in ("Arial", "Liberation Sans", "DejaVu Sans"):
            _add(cand)
    _add("DejaVu Sans")
    _add("STIXGeneral")

    # Use CJK fallback faces where available. Coverage depends on installed glyphs.
    cjk_added: list[str] = []
    # Prefer a regular text face over a thin-only variable font.
    regular = {x.name for x in fm.fontManager.ttflist if str(x.weight).lower() in {"normal", "regular", "400", "book"}}
    for cjk in sorted(CJK_FALLBACK_CANDIDATES, key=lambda name: name not in regular):
        if _add(cjk):
            cjk_added.append(chain[-1])
            if len(cjk_added) >= 3:
                break
    if not cjk_added:
        for low_name, real_name in installed.items():
            if any(k in low_name for k in ("cjk", "han", "hei", "song", "kai", "yahei", "wenquanyi", "noto sans sc")):
                if _add(real_name):
                    cjk_added.append(real_name)
                    if len(cjk_added) >= 2:
                        break

    meta = {
        "requested_families": requested_families,
        "resolved_chain": chain,
        "exact_requested_installed": exact_matches,
        "substitutions": substituted_from,
        "cjk_fallbacks": cjk_added,
    }
    return chain, meta


def configure_rcparams(spec: ArtworkSpec, font_chain: list[str]) -> None:
    plt.rcParams["pdf.use14corefonts"] = False
    plt.rcParams["ps.useafm"] = False
    plt.rcParams["pdf.fonttype"] = spec.pdf_fonttype
    plt.rcParams["ps.fonttype"] = spec.ps_fonttype
    plt.rcParams["svg.fonttype"] = "none"
    plt.rcParams["savefig.bbox"] = None
    plt.rcParams["savefig.pad_inches"] = 0.0
    plt.rcParams["axes.unicode_minus"] = True
    if font_chain:
        # Setting font.family to a concrete list enables Matplotlib 3.6+ per-glyph fallback!
        plt.rcParams["font.family"] = list(font_chain)
        plt.rcParams["font.sans-serif"] = list(font_chain)
    plt.rcParams["mathtext.fontset"] = "dejavusans"


def load_figure_from_script(script_path: Path) -> matplotlib.figure.Figure:
    resolved_script = script_path.resolve()
    if not resolved_script.is_file():
        raise FileNotFoundError(f"Plotting script not found: {resolved_script}")

    plt.close("all")
    orig_show = plt.show
    plt.show = lambda *a, **kw: None
    old_cwd = Path.cwd()
    script_dir = str(resolved_script.parent)
    added_path = False
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
        added_path = True

    try:
        os.chdir(script_dir)
        mod_name = "_user_artwork_script"
        spec_mod = importlib.util.spec_from_file_location(mod_name, str(resolved_script))
        if spec_mod is None or spec_mod.loader is None:
            raise RuntimeError(f"Could not create module spec for {resolved_script}")
        mod = importlib.util.module_from_spec(spec_mod)
        sys.modules[mod_name] = mod
        spec_mod.loader.exec_module(mod)

        fig = None
        if hasattr(mod, "make_figure") and callable(mod.make_figure):
            fig = mod.make_figure()
        elif hasattr(mod, "create_figure") and callable(mod.create_figure):
            fig = mod.create_figure()
        elif hasattr(mod, "plot") and callable(mod.plot):
            fig = mod.plot()

        if fig is None:
            fignums = plt.get_fignums()
            if fignums:
                fig = plt.figure(fignums[-1])
        if not isinstance(fig, matplotlib.figure.Figure):
            raise RuntimeError(
                f"Script {resolved_script.name} did not return a matplotlib.figure.Figure from make_figure()."
            )
        # OO Matplotlib Figure() has a non-rendering FigureCanvasBase by default.
        if not callable(getattr(fig.canvas, "get_renderer", None)):
            from matplotlib.backends.backend_agg import FigureCanvasAgg
            FigureCanvasAgg(fig)
        return fig
    finally:
        os.chdir(old_cwd)
        plt.show = orig_show
        if added_path and script_dir in sys.path:
            sys.path.remove(script_dir)


def apply_font_chain_to_figure(fig: matplotlib.figure.Figure, spec: ArtworkSpec, font_chain: list[str]) -> None:
    """Re-apply fonttype and per-glyph font fallback chain onto all Text artists created inside make_figure()."""
    plt.rcParams["pdf.use14corefonts"] = False
    plt.rcParams["ps.useafm"] = False
    plt.rcParams["pdf.fonttype"] = spec.pdf_fonttype
    plt.rcParams["ps.fonttype"] = spec.ps_fonttype
    installed = get_installed_font_names()
    enforce_requested = bool(spec.font_families_requested)

    for txt in fig.findobj(mtext.Text):
        existing = txt.get_fontfamily()
        if isinstance(existing, str):
            existing_list = [existing]
        else:
            existing_list = list(existing or [])

        merged: list[str] = []
        if enforce_requested:
            for f in font_chain:
                if f not in merged:
                    merged.append(f)
        else:
            for e in existing_list:
                el = e.lower()
                if el in installed and installed[el] not in merged:
                    merged.append(installed[el])
            for f in font_chain:
                if f not in merged:
                    merged.append(f)

        if merged:
            txt.set_fontfamily(merged)

        if spec.min_fontsize_pt is not None or spec.max_fontsize_pt is not None:
            if txt.get_visible() and txt.get_text().strip():
                fs = float(txt.get_fontsize())
                if spec.min_fontsize_pt is not None and fs < spec.min_fontsize_pt:
                    txt.set_fontsize(spec.min_fontsize_pt)
                if spec.max_fontsize_pt is not None and fs > spec.max_fontsize_pt:
                    txt.set_fontsize(spec.max_fontsize_pt)


def _artwork_objects(fig):
    """Include decoration patches not exposed as children on every Matplotlib release."""
    seen = set()
    for obj in fig.findobj():
        embedded = ()
        if isinstance(obj, mtext.Text):
            embedded = (obj.get_bbox_patch(), getattr(obj, "arrow_patch", None))
        for child in (obj, *embedded):
            if child is not None and id(child) not in seen:
                seen.add(id(child))
                yield child


def _white_rgba(values):
    """Keep masked slots absent. Blend all other rows once, after color mapping."""
    x = np.array(values, dtype=float, copy=True)
    if x.size == 0:
        return x
    a = x[..., 3:4].copy()
    x[..., :3] = x[..., :3] * a + (1.0 - a)
    x[..., 3] = np.where(a[..., 0] > 0, 1., 0.)
    return x


def _mapped_on_white(art):
    # A scalar mappable regenerates its colors at every draw. Apply the white
    # blend at read time on this instance only, retaining data and colorbars.
    if getattr(art, "_journal_mapped_white", False):
        return
    def capture(getter):
        def resolved():
            return _white_rgba(getter())
        return resolved
    for side in ("face", "edge"):
        key = "get_" + side + "color"
        wrapped = capture(getattr(art, key))
        setattr(art, key, wrapped)
        setattr(art, key+"s", wrapped)
    art._journal_mapped_white = True


def enforce_minimum_linewidth(fig: matplotlib.figure.Figure, min_lw_pt: float | None) -> dict[str, Any]:
    """Raise all positive visible vector stroke widths up to min_lw_pt."""
    if min_lw_pt is None or min_lw_pt <= 0:
        return {"enforced": False, "adjusted_count": 0}

    adjusted = 0
    observed_before: list[float] = []

    for line in fig.findobj(mlines.Line2D):
        if not line.get_visible():
            continue
        ls = line.get_linestyle()
        if ls not in ("None", "none", "", None):
            lw = float(line.get_linewidth())
            if lw > 0:
                observed_before.append(lw)
                if lw + 1e-6 < min_lw_pt:
                    line.set_linewidth(min_lw_pt)
                    adjusted += 1
        mk = line.get_marker()
        if mk not in ("None", "none", "", None):
            mew = float(line.get_markeredgewidth())
            if mew > 0:
                observed_before.append(mew)
                if mew + 1e-6 < min_lw_pt:
                    line.set_markeredgewidth(min_lw_pt)
                    adjusted += 1

    for ax in fig.axes:
        for sp in ax.spines.values():
            if sp.get_visible():
                lw = float(sp.get_linewidth())
                if lw > 0:
                    observed_before.append(lw)
                    if lw + 1e-6 < min_lw_pt:
                        sp.set_linewidth(min_lw_pt)
                        adjusted += 1
        for axis in (ax.xaxis, ax.yaxis):
            for kw_attr in ("_major_tick_kw", "_minor_tick_kw"):
                tkw = getattr(axis, kw_attr, None)
                if isinstance(tkw, dict) and isinstance(tkw.get("width"), (int, float)):
                    if 0 < float(tkw["width"]) + 1e-6 < min_lw_pt:
                        tkw["width"] = min_lw_pt
            for tick in list(axis.get_major_ticks()) + list(axis.get_minor_ticks()):
                for tl in (tick.tick1line, tick.tick2line):
                    if tl.get_visible():
                        mew = float(tl.get_markeredgewidth())
                        if mew > 0:
                            observed_before.append(mew)
                            if mew + 1e-6 < min_lw_pt:
                                tl.set_markeredgewidth(min_lw_pt)
                                adjusted += 1
                        lw = float(tl.get_linewidth())
                        if lw > 0 and lw + 1e-6 < min_lw_pt:
                            tl.set_linewidth(min_lw_pt)

    for patch in (x for x in _artwork_objects(fig) if isinstance(x, mpatches.Patch)):
        if patch is fig.patch or not patch.get_visible():
            continue
        lw = float(patch.get_linewidth())
        ec = patch.get_edgecolor()
        has_edge = not (isinstance(ec, tuple) and len(ec) == 4 and ec[3] == 0.0)
        if lw > 0 and has_edge:
            observed_before.append(lw)
            if lw + 1e-6 < min_lw_pt:
                patch.set_linewidth(min_lw_pt)
                adjusted += 1

    for coll in fig.findobj(mcoll.Collection):
        if not coll.get_visible():
            continue
        lws = coll.get_linewidths()
        if lws is not None and len(lws) > 0:
            new_lws = []
            changed = False
            for w in lws:
                wf = float(w)
                if wf > 0:
                    observed_before.append(wf)
                    if wf + 1e-6 < min_lw_pt:
                        new_lws.append(min_lw_pt)
                        changed = True
                        adjusted += 1
                    else:
                        new_lws.append(wf)
                else:
                    new_lws.append(wf)
            if changed:
                coll.set_linewidths(new_lws)

    return {
        "enforced": True,
        "min_required_pt": min_lw_pt,
        "min_before_pt": round(min(observed_before), 4) if observed_before else None,
        "adjusted_count": adjusted,
    }


def resize_and_fit_exact_canvas(
    fig: matplotlib.figure.Figure,
    spec: ArtworkSpec,
) -> dict[str, Any]:
    """Resize figure to exact target physical inches and fit all artists inside [0, w_in] x [0, h_in] without clipping."""
    orig_w, orig_h = [float(x) for x in fig.get_size_inches()]
    if spec.width_in is not None and spec.height_in is not None:
        target_w, target_h = spec.width_in, spec.height_in
    elif spec.width_in is not None:
        target_w = spec.width_in
        target_h = target_w * (orig_h / max(orig_w, 1e-6))
    elif spec.height_in is not None:
        target_h = spec.height_in
        target_w = target_h * (orig_w / max(orig_h, 1e-6))
    else:
        target_w, target_h = orig_w, orig_h

    # The publisher specifies a cap, not an exact height. Use the native aspect ratio wherever possible.
    if spec.raw.get("max_height_mm") is not None:
        cap = float(spec.raw["max_height_mm"]) / 25.4
        if not 0 < cap < float("inf"):
            raise ValueError("Maximum height must be finite and positive")
        if spec.target_format == "TIFF":
            cap = int(cap * spec.dpi + 1e-8) / spec.dpi
        elif spec.target_format == "EPS":
            cap = int(cap * PT_PER_INCH + 1e-8) / PT_PER_INCH
        else:
            cap = max(0.0, cap - 1.e-6)
        if cap <= 0:
            raise ValueError("No space for an artwork at this height")
        target_h = min(target_h, cap)
    # For TIFF, snap canvas inches to exact rounded target pixel dimensions / dpi so Agg produces exact integer pixels!
    if spec.target_format == "TIFF" and spec.dpi > 0:
        px_w = max(1, int(round(target_w * spec.dpi)))
        px_h = max(1, int(round(target_h * spec.dpi)))
        fig.set_dpi(min(200.0, spec.dpi))  # Bound working canvas memory; final Agg render uses requested dpi.
        canvas_w = px_w / spec.dpi
        canvas_h = px_h / spec.dpi
    else:
        canvas_w, canvas_h = target_w, target_h

    fig.set_size_inches(canvas_w, canvas_h, forward=True)
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    margin_in = min(3.0 / PT_PER_INCH, 0.04 * min(canvas_w, canvas_h))
    tol_in = 0.5 / PT_PER_INCH


    # get_tightbbox skips artists explicitly excluded from automatic layout.
    # They are still drawn, notably panel letters, annotations and outer legends.
    from matplotlib.transforms import Bbox
    legends = [leg for leg in fig.findobj(mlegend.Legend) if leg.get_visible()]
    loose_text = [t for ax in fig.axes if ax.get_visible() for t in ax.texts
                  if t.get_visible() and (not t.get_in_layout() or t.get_bbox_patch() is not None)]
    loose_text += [t for t in fig.texts if t.get_visible() and not t.get_in_layout()]
    reserved = [0., 0., 0., 0.]

    def _positive_box(artist):
        if artist is None or not artist.get_visible():
            return None
        try:
            bb = artist.get_tightbbox(renderer)
            # A clipped-out Matplotlib Annotation returns the unit-box sentinel.
            if isinstance(artist, mtext.Annotation) and bb is not None and tuple(bb.extents) == (0, 0, 1, 1):
                return None
            if bb is not None and bb.width > 0 and bb.height > 0 and np.isfinite(bb.extents).all():
                return bb
        except (AttributeError, TypeError, ValueError, RuntimeError):
            pass
        return None

    def _outer_legends():
        # Figure anchors are independent of axes positions. Move only legends
        # crossing the page boundary, then keep the axes clear of their band.
        reserved[:] = [0.] * 4
        for leg in fig.legends:
            box = _positive_box(leg)
            if box is None:
                continue
            w, h = fig.bbox.width, fig.bbox.height
            pad = margin_in * fig.dpi
            delta = [pad-box.x0, box.x1-w+pad, pad-box.y0, box.y1-h+pad]
            if max(delta) <= 1.e-4 and leg not in fixed_sides:
                continue
            side = fixed_sides.setdefault(leg, int(np.argmax(np.array(delta) /
                                                [box.width, box.width, box.height, box.height])))
            if box.width > w-2*pad or box.height > h-2*pad:
                # A long legend can otherwise occupy the whole page.
                scale = min((w-2*pad)/box.width, (h-2*pad)/box.height) * .94
                for txt in [leg.get_title(), *leg.get_texts()]:
                    if txt.get_fontsize() > floor_pt:
                        txt.set_fontsize(max(floor_pt, txt.get_fontsize()*scale))
                box = _positive_box(leg)
                if box is None:
                    continue
                delta = [pad-box.x0, box.x1-w+pad, pad-box.y0, box.y1-h+pad]
            dx = max(0.,delta[0])-max(0.,delta[1])
            dy = max(0.,delta[2])-max(0.,delta[3])
            if abs(dx)+abs(dy)>1.e-5:
                newbox = leg.get_bbox_to_anchor().translated(dx,dy).transformed(fig.transFigure.inverted())
                leg.set_bbox_to_anchor(newbox, transform=fig.transFigure)
                box = _positive_box(leg)
                if box is None:
                    continue
            clearance = [box.x1, w-box.x0, box.y1, h-box.y0][side] / fig.dpi
            reserved[side] = max(reserved[side], clearance)

    def _drawing_extent():
        # Keep all distances in inches until returning the final transform.
        full = fig.get_tightbbox(renderer)
        extras = []
        for entry in [*legends, *loose_text]:
            bb = _positive_box(entry)
            if bb is not None:
                extras.append(bb)
                if isinstance(entry,mtext.Text):
                    patch = _positive_box(entry.get_bbox_patch())
                    if patch is not None:
                        extras.append(patch)
        if any(reserved):
            axes = [bb for a in fig.axes if a.get_visible()
                    for bb in [a.get_tightbbox(renderer)] if bb is not None]
            if axes:
                ab = Bbox.union(axes)
                left,right,bottom,top = [v * fig.dpi for v in reserved]
                extras.append(Bbox.from_extents(ab.x0-left,ab.y0-bottom,ab.x1+right,ab.y1+top))
        if extras:
            other = Bbox.union(extras).transformed(fig.dpi_scale_trans.inverted())
            full = Bbox.union([full,other]) if full is not None else other
        return full

    fixed_sides = {}
    tb0 = _drawing_extent()

    def _overflow(tb: Any) -> tuple[float, float, float, float]:
        if tb is None:
            return 0.0, 0.0, 0.0, 0.0
        ol = max(0.0, margin_in - float(tb.x0))
        or_ = max(0.0, float(tb.x1) - (canvas_w - margin_in))
        ob = max(0.0, margin_in - float(tb.y0))
        ot = max(0.0, float(tb.y1) - (canvas_h - margin_in))
        return ol, or_, ob, ot

    ol, or_, ob, ot = _overflow(tb0)
    had_initial_overflow = max(ol, or_, ob, ot) > tol_in
    iterations_run = 0
    font_scaled = 1.0

    if spec.auto_fit_layout and fig.axes and had_initial_overflow:
        # Disable auto layout engines before deterministic affine bounding-box fitting
        try:
            fig.set_layout_engine("none")
        except Exception:
            pass

        floor_pt = spec.min_fontsize_pt if spec.min_fontsize_pt is not None else 4.5

        def _fit_wide_texts_to_canvas() -> bool:
            changed_any = False
            max_tw = max(0.25, canvas_w - 3.0 * margin_in)
            max_th = max(0.25, canvas_h - 3.0 * margin_in)
            for txt in fig.findobj(mtext.Text):
                if not txt.get_visible() or not txt.get_text().strip():
                    continue
                try:
                    bb = txt.get_window_extent(renderer)
                except Exception:
                    continue
                tw_in = float(bb.width) / float(fig.dpi)
                th_in = float(bb.height) / float(fig.dpi)
                if tw_in > max_tw or th_in > max_th:
                    ratio = 0.93 * min(max_tw / max(tw_in, 1e-6), max_th / max(th_in, 1e-6))
                    cur_fs = float(txt.get_fontsize())
                    new_fs = max(floor_pt, cur_fs * ratio)
                    if new_fs + 0.05 < cur_fs:
                        txt.set_fontsize(new_fs)
                        changed_any = True
            return changed_any

        # First ensure no individual text string is physically wider/taller than the target canvas itself
        if _fit_wide_texts_to_canvas():
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            tb0 = _drawing_extent()
            ol, or_, ob, ot = _overflow(tb0)

        # If figure was dramatically shrunk (e.g. 10x8 in -> 85x60 mm) and text overflows > 30% of canvas,
        # gently scale oversized fonts first while respecting min_fontsize_pt.
        if (ol + or_) > 0.30 * canvas_w or (ob + ot) > 0.30 * canvas_h:
            scale_ratio = max(0.68, min(0.88, min(canvas_w / max(orig_w, 1e-6), canvas_h / max(orig_h, 1e-6)) ** 0.45))
            if scale_ratio < 0.96:
                for txt in fig.findobj(mtext.Text):
                    if txt.get_visible() and txt.get_text().strip():
                        cur_fs = float(txt.get_fontsize())
                        new_fs = max(floor_pt, cur_fs * scale_ratio)
                        txt.set_fontsize(new_fs)
                font_scaled = round(scale_ratio, 4)
                fig.canvas.draw()
                renderer = fig.canvas.get_renderer()
                tb0 = _drawing_extent()
                ol, or_, ob, ot = _overflow(tb0)

        _outer_legends()
        ol, or_, ob, ot = _overflow(_drawing_extent())
        for step in range(8):
            if max(ol, or_, ob, ot) <= tol_in:
                break
            iterations_run += 1
            tb_cur = _drawing_extent()
            if tb_cur is None:
                break

            positions = [ax.get_position().frozen() for ax in fig.axes if ax.get_visible()]
            if not positions:
                break
            u_x0 = min(p.x0 for p in positions)
            u_y0 = min(p.y0 for p in positions)
            u_x1 = max(p.x1 for p in positions)
            u_y1 = max(p.y1 for p in positions)
            u_w = max(u_x1 - u_x0, 1e-4)
            u_h = max(u_y1 - u_y0, 1e-4)

            # Decoration overhang outside the axes union rectangle in normalized [0, 1] units
            dec_l = max(0.0, u_x0 - float(tb_cur.x0) / canvas_w)
            dec_r = max(0.0, float(tb_cur.x1) / canvas_w - u_x1)
            dec_b = max(0.0, u_y0 - float(tb_cur.y0) / canvas_h)
            dec_t = max(0.0, float(tb_cur.y1) / canvas_h - u_y1)

            m_x = margin_in / canvas_w
            m_y = margin_in / canvas_h

            target_ux0 = dec_l + m_x
            target_ux1 = 1.0 - dec_r - m_x
            target_uy0 = dec_b + m_y
            target_uy1 = 1.0 - dec_t - m_y

            # Guard minimum axes span so plots never collapse
            if target_ux1 - target_ux0 < 0.22:
                mid_x = 0.5 * (target_ux0 + target_ux1)
                target_ux0 = max(m_x, mid_x - 0.11)
                target_ux1 = min(1.0 - m_x, mid_x + 0.11)
            if target_uy1 - target_uy0 < 0.22:
                mid_y = 0.5 * (target_uy0 + target_uy1)
                target_uy0 = max(m_y, mid_y - 0.11)
                target_uy1 = min(1.0 - m_y, mid_y + 0.11)

            # Damped update for stability with dynamic tick relabeling
            damp = 0.9 if step < 3 else 0.7
            new_ux0 = u_x0 + damp * (target_ux0 - u_x0)
            new_ux1 = u_x1 + damp * (target_ux1 - u_x1)
            new_uy0 = u_y0 + damp * (target_uy0 - u_y0)
            new_uy1 = u_y1 + damp * (target_uy1 - u_y1)
            new_uw = max(new_ux1 - new_ux0, 1e-4)
            new_uh = max(new_uy1 - new_uy0, 1e-4)

            for ax in fig.axes:
                if not ax.get_visible():
                    continue
                p = ax.get_position().frozen()
                nx0 = new_ux0 + ((p.x0 - u_x0) / u_w) * new_uw
                nx1 = new_ux0 + ((p.x1 - u_x0) / u_w) * new_uw
                ny0 = new_uy0 + ((p.y0 - u_y0) / u_h) * new_uh
                ny1 = new_uy0 + ((p.y1 - u_y0) / u_h) * new_uh
                ax.set_position([nx0, ny0, max(1e-4, nx1 - nx0), max(1e-4, ny1 - ny0)])

            # Nudge figure-level texts and protruding axes titles inside safe canvas margins
            for ftxt in list(fig.texts):
                if not ftxt.get_visible() or not ftxt.get_text().strip():
                    continue
                try:
                    bb = ftxt.get_window_extent(renderer)
                    bx0, by0 = bb.x0 / fig.dpi, bb.y0 / fig.dpi
                    bx1, by1 = bb.x1 / fig.dpi, bb.y1 / fig.dpi
                    fx, fy = ftxt.get_position()
                    dx = 0.0
                    dy = 0.0
                    if bx0 < margin_in:
                        dx = (margin_in - bx0) / canvas_w
                    elif bx1 > canvas_w - margin_in:
                        dx = -((bx1 - (canvas_w - margin_in)) / canvas_w)
                    if by0 < margin_in:
                        dy = (margin_in - by0) / canvas_h
                    elif by1 > canvas_h - margin_in:
                        dy = -((by1 - (canvas_h - margin_in)) / canvas_h)
                    if abs(dx) > 1e-4 or abs(dy) > 1e-4:
                        transform = ftxt.get_transform()
                        old_px = transform.transform((fx, fy))
                        offset = (dx * canvas_w * fig.dpi, dy * canvas_h * fig.dpi)
                        pos = transform.inverted().transform(old_px + offset)
                        if np.isfinite(pos).all():
                            ftxt.set_position(tuple(pos))
                except Exception:
                    pass

            if step >= 1:
                for ax in fig.axes:
                    for t_art in (ax.title, ax._left_title, ax._right_title):
                        if not t_art.get_visible() or not t_art.get_text().strip():
                            continue
                        try:
                            bb = t_art.get_window_extent(renderer)
                            bx0, bx1 = bb.x0 / fig.dpi, bb.x1 / fig.dpi
                            tw = bx1 - bx0
                            if tw > canvas_w - 2.5 * margin_in:
                                t_art.set_fontsize(max(floor_pt, float(t_art.get_fontsize()) * 0.88))
                            else:
                                ax_w_in = max(ax.get_position().width * canvas_w, 1e-4)
                                tx, ty = t_art.get_position()
                                if bx1 > canvas_w - margin_in and bx0 > margin_in:
                                    shift = min(bx0 - margin_in, bx1 - (canvas_w - margin_in))
                                    t_art.set_position((tx - shift / ax_w_in, ty))
                                elif bx0 < margin_in and bx1 < canvas_w - margin_in:
                                    shift = min((canvas_w - margin_in) - bx1, margin_in - bx0)
                                    t_art.set_position((tx + shift / ax_w_in, ty))
                        except Exception:
                            pass

            fig.set_size_inches(canvas_w, canvas_h, forward=True)
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            _fit_wide_texts_to_canvas()
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            _outer_legends()
            tb_after = _drawing_extent()
            ol, or_, ob, ot = _overflow(tb_after)

    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    tb_final = _drawing_extent()
    ol_f, or_f, ob_f, ot_f = _overflow(tb_final)

    return {
        "orig_size_in": [round(orig_w, 5), round(orig_h, 5)],
        "target_size_in": [round(target_w, 5), round(target_h, 5)],
        "canvas_size_in": [round(canvas_w, 6), round(canvas_h, 6)],
        "had_initial_overflow": had_initial_overflow,
        "layout_fit_iterations": iterations_run,
        "font_scale_applied": font_scaled,
        "fitted_page_legends": len(fixed_sides),
        "tight_bbox_in": (
            [round(float(tb_final.x0), 5), round(float(tb_final.y0), 5), round(float(tb_final.x1), 5), round(float(tb_final.y1), 5)]
            if tb_final is not None
            else None
        ),
        "remaining_edge_overflow_pt": round(max(ol_f, or_f, ob_f, ot_f) * PT_PER_INCH, 3),
    }


def audit_source_bitmaps(fig: matplotlib.figure.Figure, spec: ArtworkSpec) -> list[dict[str, Any]]:
    """Inspect source AxesImage artists on the finalized layout to record true native effective DPI."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    records: list[dict[str, Any]] = []

    img_cls = getattr(mimage, "_ImageBase", mimage.AxesImage)
    for idx, im_art in enumerate(fig.findobj(img_cls)):
        if not im_art.get_visible():
            continue
        arr = im_art.get_array()
        if arr is None:
            continue
        shape = tuple(int(x) for x in np.shape(arr))
        if len(shape) < 2:
            continue
        ny, nx = shape[0], shape[1]
        ax = im_art.axes
        ax_label = ax.get_label() if ax is not None else ""

        try:
            bbox = im_art.get_window_extent(renderer)
            disp_w_in = max(float(bbox.width) / float(fig.dpi), 1e-6)
            disp_h_in = max(float(bbox.height) / float(fig.dpi), 1e-6)
        except Exception:
            disp_w_in, disp_h_in = 1.0, 1.0

        eff_dpi_x = nx / disp_w_in
        eff_dpi_y = ny / disp_h_in
        min_eff_dpi = min(eff_dpi_x, eff_dpi_y)

        # Classify colorbar gradient vs small discrete colormapped data matrix vs continuous bitmap image
        is_colorbar = (ax_label == "<colorbar>")
        has_attached_cbar = getattr(im_art, "colorbar", None) is not None
        interp = (im_art.get_interpolation() or "antialiased").lower()
        is_discrete_matrix = (
            not is_colorbar
            and len(shape) == 2
            and max(nx, ny) <= 30
            and (
                has_attached_cbar
                or interp == "nearest"
                or (ax is not None and ax.axison and (len(ax.get_xticks()) >= 2 or len(ax.get_yticks()) >= 2))
            )
        )

        kind = "colorbar_gradient" if is_colorbar else ("discrete_data_matrix" if is_discrete_matrix else "continuous_bitmap")

        # Crucial honesty rule for PDF: never silently upsample/interpolate a low-DPI continuous bitmap
        # to fake a higher XObject DPI in PDF readback!
        req_threshold = spec.min_dpi_required or spec.dpi_required
        prevented_fake_upsample = False
        if (
            kind == "continuous_bitmap"
            and spec.target_format == "PDF"
            and req_threshold is not None
            and min_eff_dpi + 0.01 < req_threshold
            and interp in ("antialiased", "auto", "none")
        ):
            im_art.set_interpolation("none")
            prevented_fake_upsample = True

        records.append(
            {
                "index": idx,
                "kind": kind,
                "pixel_shape": list(shape),
                "display_size_in": [round(disp_w_in, 4), round(disp_h_in, 4)],
                "native_effective_dpi_x": round(eff_dpi_x, 2),
                "native_effective_dpi_y": round(eff_dpi_y, 2),
                "min_native_effective_dpi": round(min_eff_dpi, 2),
                "interpolation": im_art.get_interpolation(),
                "prevented_fake_upsample": prevented_fake_upsample,
            }
        )
    return records


def _rgba_to_gray_rgba(rgba: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    r, g, b, a = rgba
    y = max(0.0, min(1.0, 0.2126 * r + 0.7152 * g + 0.0722 * b))
    return (y, y, y, a)


def _blend_on_white(rgba: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    r, g, b, a = rgba
    if a >= 1.0:
        return (r, g, b, 1.0)
    return (a * r + (1.0 - a), a * g + (1.0 - a), a * b + (1.0 - a), 1.0)


def convert_figure_to_grayscale(fig: matplotlib.figure.Figure) -> None:
    """Convert all Matplotlib artists and colormaps to perceptual luminance grayscale."""
    for patch in (x for x in _artwork_objects(fig) if isinstance(x, mpatches.Patch)):
        fc = mcolors.to_rgba(patch.get_facecolor())
        if fc[3] > 0:
            patch.set_facecolor(_rgba_to_gray_rgba(fc))
        ec = mcolors.to_rgba(patch.get_edgecolor())
        if ec[3] > 0:
            patch.set_edgecolor(_rgba_to_gray_rgba(ec))

    for line in fig.findobj(mlines.Line2D):
        c = mcolors.to_rgba(line.get_color())
        line.set_color(_rgba_to_gray_rgba(c))
        mfc = line.get_markerfacecolor()
        if mfc not in ("none", "None", None):
            try:
                line.set_markerfacecolor(_rgba_to_gray_rgba(mcolors.to_rgba(mfc)))
            except Exception:
                pass
        mec = line.get_markeredgecolor()
        if mec not in ("none", "None", None):
            try:
                line.set_markeredgecolor(_rgba_to_gray_rgba(mcolors.to_rgba(mec)))
            except Exception:
                pass

    for txt in fig.findobj(mtext.Text):
        c = mcolors.to_rgba(txt.get_color())
        txt.set_color(_rgba_to_gray_rgba(c))

    for coll in fig.findobj(mcoll.Collection):
        if getattr(coll, "get_array", lambda: None)() is not None:
            coll.set_cmap("gray")
        fcs = coll.get_facecolor()
        if fcs is not None and len(fcs) > 0:
            coll.set_facecolor([_rgba_to_gray_rgba(tuple(float(x) for x in c)) for c in fcs])
        ecs = coll.get_edgecolor()
        if ecs is not None and len(ecs) > 0:
            coll.set_edgecolor([_rgba_to_gray_rgba(tuple(float(x) for x in c)) for c in ecs])

    for im_art in fig.findobj(mimage.AxesImage):
        arr = np.asarray(im_art.get_array())
        if arr.ndim == 3 and arr.shape[2] in (3, 4):
            af = arr.astype(np.float32)
            scale = 255.0 if af.max() > 1.05 else 1.0
            y = 0.2126 * af[..., 0] + 0.7152 * af[..., 1] + 0.0722 * af[..., 2]
            if arr.shape[2] == 4:
                out = np.stack([y, y, y, af[..., 3]], axis=-1)
            else:
                out = np.stack([y, y, y], axis=-1)
            im_art.set_data(out.astype(arr.dtype) if scale == 255.0 else np.clip(out, 0.0, 1.0))
        else:
            im_art.set_cmap("gray")


def handle_figure_transparency(fig: matplotlib.figure.Figure, spec: ArtworkSpec) -> dict[str, Any]:
    """Inspect semi-transparent artists and flatten or preserve transparency according to spec and format."""
    translucent_artists: list[Any] = []

    for art in _artwork_objects(fig):
        if not getattr(art, "get_visible", lambda: True)():
            continue
        if isinstance(art, mcoll.Collection) and art.get_array() is not None:
            art.update_scalarmappable()
        a = getattr(art, "get_alpha", lambda: None)()
        if isinstance(a, (int, float)) and 0.0 < float(a) < 1.0:
            translucent_artists.append(art)
            continue
        if isinstance(art, (mtext.Text, mlines.Line2D)):
            cols = [art.get_color()]
            if isinstance(art, mlines.Line2D):
                cols.extend([art.get_markerfacecolor(), art.get_markeredgecolor()])
            if any(0 < mcolors.to_rgba(c)[3] < 1.0 for c in cols if mcolors.is_color_like(c)):
                translucent_artists.append(art)
        elif isinstance(art, mpatches.Patch) and art is not fig.patch:
            fc = mcolors.to_rgba(art.get_facecolor())
            ec = mcolors.to_rgba(art.get_edgecolor())
            if (0.0 < fc[3] < 1.0) or (0.0 < ec[3] < 1.0):
                translucent_artists.append(art)
        elif isinstance(art, mcoll.Collection):
            fcs = art.get_facecolor()
            ecs = art.get_edgecolor()
            if (fcs is not None and any(0.0 < float(c[3]) < 1.0 for c in fcs)) or (
                ecs is not None and any(0.0 < float(c[3]) < 1.0 for c in ecs)
            ):
                translucent_artists.append(art)

    must_flatten = (spec.allow_transparency is False) or (spec.target_format == "EPS") or (
        spec.target_format == "TIFF" and spec.color_mode != "RGBA" and not spec.transparent_background
    )

    if spec.transparent_background and not must_flatten:
        fig.patch.set_alpha(0.0)
        for ax in fig.axes:
            ax.patch.set_alpha(0.0)
        return {
            "source_translucent_artist_count": len(translucent_artists),
            "flattened": False,
            "strategy": "preserve_transparent_background",
        }

    # Ensure opaque white canvas when transparency is not requested as transparent background
    if not spec.transparent_background or must_flatten:
        fig.patch.set_facecolor("white")
        fig.patch.set_alpha(1.0)

    if not must_flatten:
        # For TIFF, Agg renders full RGBA accurately and Pillow composites onto white in exporters.py!
        return {
            "source_translucent_artist_count": len(translucent_artists),
            "flattened": bool(must_flatten),
            "strategy": "pillow_white_composite" if spec.target_format == "TIFF" else "native_pdf_alpha",
        }

    # For PDF (when allow_transparency == False) or EPS (PostScript lacks native alpha):
    if not translucent_artists:
        return {
            "source_translucent_artist_count": 0,
            "flattened": True,
            "strategy": "already_opaque_pure_vector",
        }

    # A journal can specify white-background equivalence for each individual mark.
    # Never collapse axes, curve layers or other artists into bitmaps to simulate transparency.
    for art in translucent_artists:
        _flatten_single_artist_color_on_white(art)
    return {"source_translucent_artist_count": len(translucent_artists),
            "flattened": True, "strategy": "opaque_white_preblended_pure_vector",
            "mixed_mode_axes": 0, "vector_blended_artists": len(translucent_artists)}


def _flatten_single_artist_color_on_white(art: Any) -> None:
    alpha_val = getattr(art, "get_alpha", lambda: None)()
    a_mult = float(alpha_val) if isinstance(alpha_val, (int, float)) else 1.0

    def _flat_premultiplied(c: Any) -> tuple[float, float, float, float]:
        # Patch.get_facecolor() and Collection.get_facecolor() already include art.get_alpha() in c[3]
        r, g, b, a = mcolors.to_rgba(c)
        if a <= 0.0:
            return (1.0, 1.0, 1.0, 0.0)
        return _blend_on_white((r, g, b, a))

    def _flat_unmultiplied(c: Any) -> tuple[float, float, float, float]:
        # Line2D.get_color() and Text.get_color() do not apply art.get_alpha() into c[3]
        r, g, b, a = mcolors.to_rgba(c)
        # Matplotlib applies explicit artist alpha in preference to RGBA.
        eff_a = a_mult if alpha_val is not None else a
        if isinstance(c, str) and c.lower() == "none":
            eff_a = 0.0
        if eff_a <= 0.0:
            return (1.0, 1.0, 1.0, 0.0)
        return _blend_on_white((r, g, b, eff_a))

    if isinstance(art, mpatches.Patch):
        fc = mcolors.to_rgba(art.get_facecolor())
        ec = mcolors.to_rgba(art.get_edgecolor())
        art.set_alpha(None)
        art.set_facecolor(_flat_premultiplied(fc) if fc[3] else "none")
        art.set_edgecolor(_flat_premultiplied(ec) if ec[3] else "none")
    elif isinstance(art, mlines.Line2D):
        c = mcolors.to_rgba(art.get_color())
        face, edge = art.get_markerfacecolor(), art.get_markeredgecolor()
        art.set_alpha(None)
        art.set_color(_flat_unmultiplied(art.get_color()))
        if mcolors.is_color_like(face):
            art.set_markerfacecolor(_flat_unmultiplied(face))
        if mcolors.is_color_like(edge):
            art.set_markeredgecolor(_flat_unmultiplied(edge))
    elif isinstance(art, mcoll.Collection):
        if art.get_array() is not None:
            _mapped_on_white(art)
            return
        fcs = np.array(art.get_facecolor(), copy=True)
        ecs = np.array(art.get_edgecolor(), copy=True)
        art.set_alpha(None)
        if fcs is not None and len(fcs) > 0:
            art.set_facecolor([_flat_premultiplied(tuple(float(x) for x in c)) for c in fcs])
        if ecs is not None and len(ecs) > 0:
            art.set_edgecolor([_flat_premultiplied(tuple(float(x) for x in c)) for c in ecs])
    elif isinstance(art, mtext.Text):
        c = mcolors.to_rgba(art.get_color())
        art.set_alpha(None)
        art.set_color(_flat_unmultiplied(art.get_color()))


def _extract_plain_verifiable_segments(raw_label: str) -> list[str]:
    """Strip Matplotlib $...$ mathtext and LaTeX macros, returning plain literal text tokens >= 2 chars."""
    if not raw_label or not raw_label.strip():
        return []
    # Remove $...$ mathtext segments because Matplotlib renders math symbols/subscripts into separate glyph spans
    no_math = re.sub(r"\$[^$]*\$", " ", raw_label)
    no_macro = re.sub(r"\\[A-Za-z]+", " ", no_math)
    no_braces = re.sub(r"[{}^_]", " ", no_macro)
    segments: list[str] = []
    for chunk in re.split(r"\s+", no_braces.strip()):
        clean = chunk.strip("()[].,;:|-—/\\\"'")
        if len(clean) >= 2:
            segments.append(clean)
    return segments


def collect_expected_figure_texts(fig: matplotlib.figure.Figure) -> list[str]:
    """Collect plain non-mathtext author label tokens (titles, axis labels, suptitles, legends) for survival checks."""
    raw_texts: list[str] = []
    renderer = fig.canvas.get_renderer()
    for ftxt in fig.texts:
        if ftxt.get_visible() and ftxt.get_text().strip():
            raw_texts.append(ftxt.get_text().strip())
    for ax in fig.axes:
        if not ax.get_visible():
            continue
        labels = [ax.title, ax._left_title, ax._right_title]
        if ax.axison:
            labels.extend(axis.get_label() for axis in [ax.xaxis, ax.yaxis] if axis.get_visible())
        for index, label in enumerate([*labels, *ax.texts]):
            if not label.get_visible() or not label.get_text().strip():
                continue
            # An intentionally clipped annotation outside the data range
            # is not expected on the exported page.
            if index >= len(labels):
                try:
                    bbox = label.get_tightbbox(renderer)
                    if bbox is None or bbox.width <= 1 or bbox.height <= 1:
                        continue
                    if label.get_clip_on() and label.get_clip_box() is not None:
                        continue
                except (AttributeError, ValueError, RuntimeError):
                    continue
            raw_texts.append(label.get_text().strip())
    for leg in fig.findobj(mlegend.Legend):
        if leg.get_visible():
            for ltxt in [leg.get_title(), *leg.get_texts()]:
                if ltxt.get_visible() and ltxt.get_text().strip():
                    raw_texts.append(ltxt.get_text().strip())

    plain_tokens: list[str] = []
    for rt in raw_texts:
        for seg in _extract_plain_verifiable_segments(rt):
            if seg not in plain_tokens:
                plain_tokens.append(seg)
    return plain_tokens


def prepare_figure(script_path: Path, spec: ArtworkSpec) -> tuple[matplotlib.figure.Figure, dict[str, Any]]:
    """End-to-end deterministic figure preparation returning (fig, preparation_provenance)."""
    registered_fonts = register_custom_fonts([script_path.resolve().parent])
    font_chain, font_meta = build_font_fallback_chain(spec.font_families_requested)
    font_meta["registered_custom_fonts"] = registered_fonts
    configure_rcparams(spec, font_chain)

    with warnings.catch_warnings(record=True) as load_warnings:
        warnings.simplefilter("always")
        fig = load_figure_from_script(script_path)

    # A plotting script can reset export settings. Preserve its artists, reapply the requested backend settings.
    configure_rcparams(spec, font_chain)

    if spec.target_format in ("PDF", "EPS"):
        for ax in fig.axes:
            ax.set_rasterization_zorder(None)
        for artist in fig.findobj():
            if artist.get_rasterized():
                artist.set_rasterized(False)
    apply_font_chain_to_figure(fig, spec, font_chain)
    stroke_floor = spec.min_linewidth_pt
    if stroke_floor is not None and spec.target_format in ("PDF","EPS"):
        stroke_floor += 0.005  # allow for coordinate rounding in vector serializers
    stroke_meta = enforce_minimum_linewidth(fig, stroke_floor)

    if spec.color_mode == "Grayscale":
        convert_figure_to_grayscale(fig)

    trans_meta = handle_figure_transparency(fig, spec)
    layout_meta = resize_and_fit_exact_canvas(fig, spec)
    # Re-apply font chain and stroke floor onto any ticks/labels dynamically regenerated during canvas resize
    apply_font_chain_to_figure(fig, spec, font_chain)
    post_stroke = enforce_minimum_linewidth(fig, stroke_floor)
    if post_stroke.get("enforced"):
        stroke_meta["adjusted_count"] = int(stroke_meta.get("adjusted_count", 0)) + int(post_stroke.get("adjusted_count", 0))
    bitmap_records = audit_source_bitmaps(fig, spec)
    expected_texts = collect_expected_figure_texts(fig)

    provenance = {
        "strict_exact_font": spec.raw.get("strict_exact_font") is True or spec.raw.get("allow_font_substitution") is False,
        "font_preparation": font_meta,
        "stroke_preparation": stroke_meta,
        "transparency_preparation": trans_meta,
        "layout_preparation": layout_meta,
        "source_bitmaps": bitmap_records,
        "expected_texts": expected_texts,
        "script_load_warnings": [str(w.message) for w in load_warnings],
    }
    if spec.target_format in ("PDF","EPS") and spec.raw.get("fonts") == "outline":
        outline_figure(fig, spec)
    return fig, provenance

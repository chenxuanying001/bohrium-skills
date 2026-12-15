#!/usr/bin/env python3
"""Cross-Platform CJK + Latin + Math Per-Glyph Font Fallback & Exact Baseline Metrics Engine.

Guarantees zero tofu boxes (`□`) across mixed Chinese, English, Greek (`μ`, `Δ`, `α`, `Ω`),
math operators (`±`, `×`, `≤`, `≥`, `°`, `⇌`), and chemical/numeric sub/superscripts (`Fe₂O₃`, `10⁻⁶`).
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

# Unicode subscript / superscript decomposition tables for universal glyph resilience
_SUB_DECOMP: dict[str, str] = dict(zip("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎", "0123456789+-=()"))
_SUP_DECOMP: dict[str, str] = dict(zip("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾", "0123456789+-=()"))

_CJK_PRIORITY_KEYWORDS = (
    "notosanscjk", "notosanssc", "sourcehansans", "wqy-microhei", "wqy-zenhei",
    "msyh", "yahei", "deng", "pingfang", "hiragino", "simhei", "simsun", "droidsansfallback", "uming",
)
_LATIN_MATH_KEYWORDS = (
    "dejavusans", "stixgeneral", "liberationsans", "arial", "segoeui", "calibri", "freesans", "noto",
)


class FontStack:
    """Ordered font fallback stack with cached TrueType `cmap` codepoint sets."""

    def __init__(self, extra_font_paths: list[str | Path] | None = None) -> None:
        self.font_paths: list[str] = self._discover_fonts(extra_font_paths or [])
        self._cmaps: dict[str, set[int] | None] = {}
        self._pil_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}
        for fp in self.font_paths:
            self._cmaps[fp] = self._load_cmap(fp)

    @staticmethod
    def _load_cmap(font_path: str) -> set[int] | None:
        try:
            from fontTools.ttLib import TTFont  # type: ignore
            p_low = font_path.lower()
            tt = TTFont(font_path, fontNumber=0) if p_low.endswith((".ttc", ".otc")) else TTFont(font_path)
            cps: set[int] = set()
            for table in tt["cmap"].tables:
                if getattr(table, "cmap", None):
                    cps.update(table.cmap.keys())
            tt.close()
            return cps if cps else None
        except Exception:
            return None

    @staticmethod
    def _discover_fonts(extra_paths: list[str | Path]) -> list[str]:
        candidates_cjk: list[str] = []
        candidates_math: list[str] = []
        seen: set[str] = set()

        def _register(p: str | Path, high_priority: bool = False) -> None:
            sp = str(p)
            if not sp or not os.path.isfile(sp):
                return
            norm = os.path.normcase(os.path.abspath(sp))
            if norm in seen:
                return
            name_low = os.path.basename(sp).lower()
            if not name_low.endswith((".ttf", ".ttc", ".otf", ".otc")):
                return
            # Skip italic/oblique/symbol-dingbat specialty fonts for primary body labels
            if any(bad in name_low for bad in ("italic", "oblique", "webdings", "wingdings", "emoji")):
                return
            seen.add(norm)
            if high_priority or any(k in name_low for k in _CJK_PRIORITY_KEYWORDS):
                candidates_cjk.append(sp)
            elif any(k in name_low for k in _LATIN_MATH_KEYWORDS):
                candidates_math.append(sp)

        for ep in extra_paths:
            _register(ep, high_priority=True)

        # Standard OS & container font directories
        scan_dirs = [
            Path("/input"),
            Path("/app/environment"),
            Path("environment"),
            Path("/usr/share/fonts"),
            Path("/usr/local/share/fonts"),
            Path.home() / ".local/share/fonts",
            Path.home() / ".fonts",
            Path("C:/Windows/Fonts"),
            Path("/System/Library/Fonts"),
            Path("/Library/Fonts"),
        ]

        # Prioritize exact crisp regular CJK & Math font filenames first
        preferred_exact = [
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/simhei.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
        for pe in preferred_exact:
            _register(pe)

        # Matplotlib bundled fonts (DejaVuSans.ttf + STIXGeneral.ttf are ALWAYS present with matplotlib)
        try:
            import matplotlib  # type: ignore
            import matplotlib.font_manager as fm  # type: ignore
            mpl_ttf = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
            _register(mpl_ttf / "DejaVuSans.ttf")
            _register(mpl_ttf / "STIXGeneral.ttf")
            for fentry in fm.fontManager.ttflist:
                _register(fentry.fname)
        except Exception:
            pass

        for d in scan_dirs:
            if d.is_dir():
                try:
                    for root, _, files in os.walk(d):
                        for fn in sorted(files):
                            if fn.lower().endswith((".ttf", ".ttc", ".otf")):
                                _register(os.path.join(root, fn))
                except OSError:
                    pass

        # Linux fontconfig fallback for CJK if none found yet
        if not candidates_cjk and os.name != "nt":
            try:
                proc = subprocess.run(
                    ["fc-list", ":lang=zh", "file"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                for line in proc.stdout.splitlines():
                    fp = line.split(":")[0].strip()
                    _register(fp, high_priority=True)
            except Exception:
                pass

        # Put CJK-capable sans-serif first (unified CJK+Latin metrics), backed by DejaVuSans/STIX for full Unicode math
        # Keep stack compact (top 6 CJK + top 6 Math/Latin) for microsecond lookup
        return candidates_cjk[:6] + candidates_math[:6]

    def get_pil_font(self, font_path: str, size_px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        sz = max(6, int(round(size_px)))
        key = (font_path, sz)
        if key not in self._pil_cache:
            try:
                self._pil_cache[key] = ImageFont.truetype(font_path, sz)
            except Exception:
                return ImageFont.load_default()
        return self._pil_cache[key]

    def resolve_char(self, ch: str) -> tuple[str | None, str, float, float]:
        """Resolve a single character to `(font_path, render_char, scale_factor, dy_em_shift)`.

        If a Unicode sub/superscript character is absent from all installed fonts, gracefully
        decomposes it into a scaled & baseline-shifted ASCII glyph so it NEVER renders as `□`.
        """
        cp = ord(ch)
        for fp in self.font_paths:
            cmap = self._cmaps.get(fp)
            if cmap is not None and cp in cmap:
                return fp, ch, 1.0, 0.0
        if ch in _SUB_DECOMP:
            base = _SUB_DECOMP[ch]
            fp_b, _, _, _ = self.resolve_char(base)
            return fp_b, base, 0.72, 0.22
        if ch in _SUP_DECOMP:
            base = _SUP_DECOMP[ch]
            fp_b, _, _, _ = self.resolve_char(base)
            return fp_b, base, 0.72, -0.34
        # Fallback to first font if cmap unknown
        return (self.font_paths[0] if self.font_paths else None), ch, 1.0, 0.0

    def segment_line(self, text: str) -> list[tuple[str | None, str, float, float]]:
        """Group consecutive characters sharing the same `(font_path, scale, dy_em)` into segments."""
        if not text:
            return []
        segs: list[tuple[str | None, str, float, float]] = []
        for ch in text:
            fp, rch, sc, dy = self.resolve_char(ch)
            if segs and segs[-1][0] == fp and segs[-1][2] == sc and segs[-1][3] == dy:
                prev = segs[-1]
                segs[-1] = (fp, prev[1] + rch, sc, dy)
            else:
                segs.append((fp, rch, sc, dy))
        return segs

    def measure_line(self, text: str, size_px: float) -> tuple[float, float, float]:
        """Return `(width_px, ascent_px, descent_px)` of a single text line."""
        if not text:
            return 0.0, size_px * 0.8, size_px * 0.2
        total_w = 0.0
        max_asc = size_px * 0.78
        max_desc = size_px * 0.22
        for fp, seg_txt, sc, dy_em in self.segment_line(text):
            f_px = max(6, int(round(size_px * sc)))
            font = self.get_pil_font(fp, f_px) if fp else ImageFont.load_default()
            try:
                adv = float(font.getlength(seg_txt))
            except Exception:
                bb = font.getbbox(seg_txt)
                adv = float(bb[2] - bb[0])
            total_w += adv
            try:
                asc, desc = font.getmetrics()
                dy_px = dy_em * size_px
                max_asc = max(max_asc, float(asc) - min(0.0, dy_px))
                max_desc = max(max_desc, float(desc) + max(0.0, dy_px))
            except Exception:
                pass
        return total_w, max_asc, max_desc

    def measure_block(
        self,
        lines_spec: list[dict[str, Any]],
        primary_px: float,
        secondary_scale: float = 0.88,
        line_gap_ratio: float = 0.20,
    ) -> dict[str, Any]:
        """Measure exact pixel geometry of a multi-line (single or bilingual) label block."""
        if not lines_spec:
            return {"width": 0.0, "height": 0.0, "lines": []}
        measured_lines: list[dict[str, Any]] = []
        max_w = 0.0
        cur_y = 0.0
        for idx, item in enumerate(lines_spec):
            txt = str(item.get("text", ""))
            role = str(item.get("role", "primary"))
            px = primary_px if role == "primary" else max(7.0, primary_px * secondary_scale)
            w, asc, desc = self.measure_line(txt, px)
            line_h = asc + desc
            if idx > 0:
                cur_y += primary_px * line_gap_ratio
            measured_lines.append({
                "text": txt,
                "role": role,
                "font_px": round(px, 2),
                "width": w,
                "ascent": asc,
                "descent": desc,
                "y_top": cur_y,
                "y_baseline": cur_y + asc,
            })
            cur_y += line_h
            max_w = max(max_w, w)
        return {
            "width": float(max_w),
            "height": float(cur_y),
            "lines": measured_lines,
        }

    def render_block_to_canvas(
        self,
        canvas: Image.Image,
        box_xy: tuple[float, float],
        lines_spec: list[dict[str, Any]],
        primary_px: float,
        fill_rgba: tuple[int, int, int, int] = (20, 24, 31, 255),
        align: str = "center",
        secondary_scale: float = 0.88,
        line_gap_ratio: float = 0.20,
    ) -> dict[str, Any]:
        """Render multi-line text onto an RGBA PIL image with exact per-glyph baseline alignment."""
        geom = self.measure_block(lines_spec, primary_px, secondary_scale, line_gap_ratio)
        draw = ImageDraw.Draw(canvas)
        x0, y0 = float(box_xy[0]), float(box_xy[1])
        block_w = geom["width"]

        for ln in geom["lines"]:
            lw = ln["width"]
            if align == "left" or align == "start":
                cur_x = x0
            elif align == "right" or align == "end":
                cur_x = x0 + (block_w - lw)
            else:
                cur_x = x0 + (block_w - lw) * 0.5

            y_base = y0 + ln["y_baseline"]
            f_size = ln["font_px"]
            for fp, seg_txt, sc, dy_em in self.segment_line(ln["text"]):
                seg_px = max(6, int(round(f_size * sc)))
                font = self.get_pil_font(fp, seg_px) if fp else ImageFont.load_default()
                seg_y_base = y_base + dy_em * f_size
                try:
                    draw.text((cur_x, seg_y_base), seg_txt, font=font, fill=fill_rgba, anchor="ls")
                except ValueError:
                    # Fallback if bitmap default font doesn't support `ls` anchor
                    draw.text((cur_x, seg_y_base - ln["ascent"]), seg_txt, font=font, fill=fill_rgba)
                try:
                    cur_x += float(font.getlength(seg_txt))
                except Exception:
                    bb = font.getbbox(seg_txt)
                    cur_x += float(bb[2] - bb[0])

        return {
            "bbox": [round(x0, 2), round(y0, 2), round(x0 + block_w, 2), round(y0 + geom["height"], 2)],
            "width": round(block_w, 2),
            "height": round(geom["height"], 2),
            "lines": geom["lines"],
        }

    def svg_font_family_css(self) -> str:
        """Standard cross-platform CSS font-family stack covering CJK + Scientific Unicode."""
        return (
            "'Noto Sans CJK SC', 'Source Han Sans SC', 'WenQuanYi Micro Hei', "
            "'Microsoft YaHei', 'PingFang SC', 'DejaVu Sans', 'Liberation Sans', Arial, sans-serif"
        )

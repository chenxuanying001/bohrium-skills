#!/usr/bin/env python3
"""Rule-Driven, Reversible, 50-Digit Decimal Scientific Data Cleaning Engine (v3.0).

Aligned with Organizer Concrete Cleaning Revision 2 & Round-3 Audit Hardening:
1. Published aggregate tables, NOT raw IID experiments: NEVER infers population statistics,
   NEVER imputes column mean/median/mode, NEVER performs unauthorized complementary cell fills,
   and NEVER runs 3-sigma/IQR clipping.
2. Workorder-driven table operations (`append`, keyed `join` with `many_to_one`/`one_to_one`/`one_to_many`
   cardinality & unmatched-row policy, `reference_only`, `query_only`) + complete `table_coverage` accounting.
   Never silently excludes candidate lookup tables or accepts partial invalid `include_table_ids`.
3. Unified 50-digit `Decimal` arithmetic context across unit conversion, dispersion scaling, physical bounds,
   duplicate tolerances, formatting, and subtotal summation.
4. Immutable source-unit annotations: separates 1:1 dimensional unit normalization (`μg/mL -> mg/L`),
   numeric dimensional conversion, and custom workorder calibration as distinct ledger events with
   rational affine coefficients where decimal expansions repeat.
5. Source-literal zero accounting (`true_zero` defined strictly from original parsed literal BEFORE opt-in
   IEEE-754 float repair, separating `shifted_from_source_zero`, `exact_affine_zero`, and `rounded_to_zero`)
   and strict typed Primary Key validation (`bad-id` in integer PK -> `invalid_fault`).
6. Component-scoped subtotal reconciliation on pre-global-dedup snapshots using unified typed key binding,
   source-precision tolerances, and distinct `published_output_rows` vs `analytical_detail_rows`.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, ROUND_HALF_UP, localcontext
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ingest_profiler import (
    normalize_unit_glyphs,
    FULLWIDTH_TRANSLATION,
    INVISIBLE_CHARS_RE,
    POSITIVE_UNIT_TOKEN_RE,
    SPECIAL_SPACES_RE,
    SUMMARY_ROW_KEYWORDS,
    WORKORDER_BOOL_DEFAULTS,
    classify_cell_token,
    parse_bool_strict,
    parse_bool_token,
    parse_list_tokens,
    parse_locale_numeric_literal,
    repair_mojibake_string,
    resolve_table_id_reference,
)

WORKING_DECIMAL_PREC = 50

# Case-sensitive SI unit tokens checked BEFORE any lowercase normalization (prevents mJ -> MJ 10^9 error!)
CASE_SENSITIVE_UNITS: dict[str, str] = {
    "J": "J",
    "mJ": "mJ",
    "kJ": "kJ",
    "MJ": "MJ",
    "GJ": "GJ",
    "Pa": "Pa",
    "mPa": "mPa",
    "hPa": "hPa",
    "kPa": "kPa",
    "MPa": "MPa",
    "GPa": "GPa",
    "g": "g",
    "mg": "mg",
    "kg": "kg",
    "Mg": "Mg",
    "ug": "μg",
    "µg": "μg",
    "μg": "μg",
    "ng": "ng",
    "L": "L",
    "dL": "dL",
    "mL": "mL",
    "ML": "ML",
    "uL": "μL",
    "µL": "μL",
    "μL": "μL",
    "s": "s",
    "ms": "ms",
    "Ms": "Ms",
    "m": "m",
    "km": "km",
    "cm": "cm",
    "mm": "mm",
    "um": "μm",
    "µm": "μm",
    "μm": "μm",
    "nm": "nm",
    "M": "mol/L",
    "mM": "mmol/L",
    "uM": "μmol/L",
    "µM": "μmol/L",
    "μM": "μmol/L",
    "nM": "nmol/L",
    "pM": "pmol/L",
    "K": "K",
    "C": "°C",
    "°C": "°C",
    "℃": "°C",
    "F": "°F",
    "°F": "°F",
}

UNIT_SYNONYMS: dict[str, str] = {
    "mg/l": "mg/L",
    "mg l-1": "mg/L",
    "mg l^-1": "mg/L",
    "mg·l-1": "mg/L",
    "mg·l^-1": "mg/L",
    "mg l⁻¹": "mg/L",
    "mg·l⁻¹": "mg/L",
    "mg/dm3": "mg/L",
    "mg/dm^3": "mg/L",
    "mg/dm³": "mg/L",
    "g/m3": "g/m3",
    "g/m^3": "g/m3",
    "g/m³": "g/m3",
    "ug/ml": "μg/mL",
    "µg/ml": "μg/mL",
    "μg/ml": "μg/mL",
    "mcg/ml": "μg/mL",
    "ug ml-1": "μg/mL",
    "µg ml-1": "μg/mL",
    "μg ml-1": "μg/mL",
    "μg ml⁻¹": "μg/mL",
    "μg·ml⁻¹": "μg/mL",
    "ng/ul": "ng/μL",
    "ng/µl": "ng/μL",
    "ng/μl": "ng/μL",
    "g/l": "g/L",
    "g l-1": "g/L",
    "g l⁻¹": "g/L",
    "g·l⁻¹": "g/L",
    "kg/m3": "kg/m3",
    "kg/m^3": "kg/m3",
    "kg/m³": "kg/m3",
    "mg/ml": "mg/mL",
    "g/ml": "g/mL",
    "g/cm3": "g/cm3",
    "g/cm^3": "g/cm3",
    "g/cm³": "g/cm3",
    "g cm-3": "g/cm3",
    "g cm⁻³": "g/cm3",
    "g·cm⁻³": "g/cm3",
    "ug/l": "μg/L",
    "µg/l": "μg/L",
    "μg/l": "μg/L",
    "mcg/l": "μg/L",
    "ug l-1": "μg/L",
    "μg l-1": "μg/L",
    "μg l⁻¹": "μg/L",
    "μg·l⁻¹": "μg/L",
    "ng/ml": "ng/mL",
    "ng ml-1": "ng/mL",
    "ng ml⁻¹": "ng/mL",
    "mg/m3": "mg/m3",
    "mg/m^3": "mg/m3",
    "mg/m³": "mg/m3",
    "ng/l": "ng/L",
    "ng l-1": "ng/L",
    "ng l⁻¹": "ng/L",
    "pg/ml": "pg/mL",
    "ug/m3": "μg/m3",
    "µg/m3": "μg/m3",
    "μg/m3": "μg/m3",
    "μg/m³": "μg/m3",
    "mg/kg": "mg/kg",
    "mg kg-1": "mg/kg",
    "mg kg⁻¹": "mg/kg",
    "mg·kg⁻¹": "mg/kg",
    "ug/g": "μg/g",
    "µg/g": "μg/g",
    "μg/g": "μg/g",
    "μg g⁻¹": "μg/g",
    "g/kg": "g/kg",
    "g kg-1": "g/kg",
    "g kg⁻¹": "g/kg",
    "g·kg⁻¹": "g/kg",
    "mg/g": "mg/g",
    "ug/kg": "μg/kg",
    "µg/kg": "μg/kg",
    "μg/kg": "μg/kg",
    "ng/g": "ng/g",
    "wt%": "wt%",
    "w/w%": "wt%",
    "%": "%",
    "pct": "%",
    "percent": "%",
    "‰": "‰",
    "permil": "‰",
    "ppm": "ppm",
    "ppb": "ppb",
    "fraction": "fraction",
    "ratio": "fraction",
    "mol/l": "mol/L",
    "mol l-1": "mol/L",
    "mol l⁻¹": "mol/L",
    "mol·l⁻¹": "mol/L",
    "mmol/l": "mmol/L",
    "mmol l-1": "mmol/L",
    "mmol l⁻¹": "mmol/L",
    "mmol·l⁻¹": "mmol/L",
    "umol/l": "μmol/L",
    "µmol/l": "μmol/L",
    "μmol/l": "μmol/L",
    "μmol l⁻¹": "μmol/L",
    "μmol·l⁻¹": "μmol/L",
    "nmol/l": "nmol/L",
    "pmol/l": "pmol/L",
    "g/mol": "g/mol",
    "g mol-1": "g/mol",
    "g mol⁻¹": "g/mol",
    "g·mol⁻¹": "g/mol",
    "da": "g/mol",
    "dalton": "g/mol",
    "kg/mol": "kg/mol",
    "kg mol-1": "kg/mol",
    "kg mol⁻¹": "kg/mol",
    "mg/mol": "mg/mol",
    "kelvin": "K",
    "°c": "°C",
    "degc": "°C",
    "celsius": "°C",
    "°f": "°F",
    "degf": "°F",
    "fahrenheit": "°F",
    "pa": "Pa",
    "hpa": "hPa",
    "kpa": "kPa",
    "gpa": "GPa",
    "bar": "bar",
    "mbar": "mbar",
    "atm": "atm",
    "mmhg": "mmHg",
    "torr": "mmHg",
    "psi": "psi",
    "m3": "m3",
    "m^3": "m3",
    "m³": "m3",
    "dm3": "L",
    "cm3": "mL",
    "cm³": "mL",
    "cc": "mL",
    "d": "d",
    "day": "d",
    "days": "d",
    "h": "h",
    "hr": "h",
    "hrs": "h",
    "hour": "h",
    "hours": "h",
    "min": "min",
    "mins": "min",
    "sec": "s",
    "kj": "kJ",
    "gj": "GJ",
    "cal": "cal",
    "kcal": "kcal",
}

with localcontext() as _init_ctx:
    _init_ctx.prec = WORKING_DECIMAL_PREC
    LINEAR_UNIT_FAMILIES: dict[str, dict[str, Decimal]] = {
        "mass_per_volume": {
            "mg/L": Decimal("1"),
            "g/m3": Decimal("1"),
            "μg/mL": Decimal("1"),
            "ng/μL": Decimal("1"),
            "g/L": Decimal("1000"),
            "kg/m3": Decimal("1000"),
            "mg/mL": Decimal("1000"),
            "g/mL": Decimal("1000000"),
            "g/cm3": Decimal("1000000"),
            "μg/L": Decimal("0.001"),
            "ng/mL": Decimal("0.001"),
            "mg/m3": Decimal("0.001"),
            "ng/L": Decimal("0.000001"),
            "pg/mL": Decimal("0.000001"),
            "μg/m3": Decimal("0.000001"),
        },
        "mass_fraction": {
            "mg/kg": Decimal("1"),
            "μg/g": Decimal("1"),
            "g/kg": Decimal("1000"),
            "mg/g": Decimal("1000"),
            "wt%": Decimal("10000"),
            "μg/kg": Decimal("0.001"),
            "ng/g": Decimal("0.001"),
        },
        "dimensionless": {
            "fraction": Decimal("1"),
            "%": Decimal("0.01"),
            "‰": Decimal("0.001"),
            "ppm": Decimal("0.000001"),
            "ppb": Decimal("0.000000001"),
        },
        "molar_concentration": {
            "mol/L": Decimal("1000"),
            "mmol/L": Decimal("1"),
            "μmol/L": Decimal("0.001"),
            "nmol/L": Decimal("0.000001"),
            "pmol/L": Decimal("0.000000001"),
        },
        "molar_mass": {
            "kg/mol": Decimal("1000"),
            "g/mol": Decimal("1"),
            "mg/mol": Decimal("0.001"),
        },
        "pressure": {
            "mPa": Decimal("0.000001"),
            "Pa": Decimal("0.001"),
            "hPa": Decimal("0.1"),
            "mbar": Decimal("0.1"),
            "kPa": Decimal("1"),
            "bar": Decimal("100"),
            "MPa": Decimal("1000"),
            "GPa": Decimal("1000000"),
            "atm": Decimal("101.325"),
            "mmHg": Decimal("101.325") / Decimal("760"),
            "psi": Decimal("6.894757293168361"),
        },
        "mass": {
            "Mg": Decimal("1000000"),
            "kg": Decimal("1000"),
            "g": Decimal("1"),
            "mg": Decimal("0.001"),
            "μg": Decimal("0.000001"),
            "ng": Decimal("0.000000001"),
        },
        "volume": {
            "ML": Decimal("1000000"),
            "m3": Decimal("1000"),
            "L": Decimal("1"),
            "dL": Decimal("0.1"),
            "mL": Decimal("0.001"),
            "μL": Decimal("0.000001"),
        },
        "time": {
            "Ms": Decimal("1000000"),
            "d": Decimal("86400"),
            "h": Decimal("3600"),
            "min": Decimal("60"),
            "s": Decimal("1"),
            "ms": Decimal("0.001"),
        },
        "length": {
            "km": Decimal("1000"),
            "m": Decimal("1"),
            "cm": Decimal("0.01"),
            "mm": Decimal("0.001"),
            "μm": Decimal("0.000001"),
            "nm": Decimal("0.000000001"),
        },
        "energy": {
            "GJ": Decimal("1000000000"),
            "MJ": Decimal("1000000"),
            "kJ": Decimal("1000"),
            "J": Decimal("1"),
            "mJ": Decimal("0.001"),
            "cal": Decimal("4.184"),
            "kcal": Decimal("4184"),
        },
    }

# Matches IEEE-754 binary float export drift (including sub-1e-12 residual near zero like 0.0000000000000000555 when opted in)
IEEE754_ARTIFACT_RE = re.compile(
    r"^[+-]?(?:\d+\.\d*[1-9](?:0{10,}\d{1,3}|9{10,}\d{1,3})|0\.0{14,}[1-9]\d{0,3})$"
)
MONTH_ABBR = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}

ALLOWED_POLICY_ENUMS: dict[str, set[str]] = {
    "normalize_pk_case": {"upper", "lower", "preserve", "none"},
    "dedup_strategy": {"source_priority_then_completeness", "most_complete_first", "highest_precision_first"},
    "conflict_policy": {"flag_retain_both", "source_priority", "keep_preferred", "nullify_conflicting_cells"},
    "summary_row_policy": {"separate", "exclude", "keep_flagged", "treat_as_detail"},
    "censor_policy": {"null_with_companion_flags", "preserve_token"},
    "qc_violation_policy": {"flag_retain", "nullify_invalid", "exclude_row"},
    "unit_source_precedence": {
        "strict", "inline", "inline_first", "inline_override",
        "unit_column", "helper", "unit_column_first", "helper_override",
    },
    "number_locale": {"auto", "standard", "eu"},
}


def canonicalize_unit(raw_unit: str | None) -> str | None:
    """Canonicalize unit spellings while strictly protecting case-sensitive SI prefixes (m vs M)."""
    if not raw_unit:
        return None
    repaired, _ = repair_mojibake_string(str(raw_unit))
    u = INVISIBLE_CHARS_RE.sub("", repaired).translate(FULLWIDTH_TRANSLATION).strip().strip("[]()")
    u = normalize_unit_glyphs(u)
    u = re.sub(r"\s+", " ", u)
    if not u or u.lower() in {"-", "—", "–", "none", "na", "n/a", "dimensionless", "无量纲"}:
        return None
    if u in CASE_SENSITIVE_UNITS:
        return CASE_SENSITIVE_UNITS[u]
    if re.search(r"(?:^|[/\s·])(?:ML|MJ|MPa|Mg|Ms)(?:$|[/\s·\^⁻0-9])", u):
        return u
    if u in ("mpa", "mj", "ml", "mg"):
        if u == "ml":
            return "mL"
        if u == "mg":
            return "mg"
        return u
    low = u.lower()
    return UNIT_SYNONYMS.get(low, u)


def are_units_dimensionally_equivalent_1to1(u1: str | None, u2: str | None) -> bool:
    """Strictly check physical 1:1 dimensional identity (e.g. `μg/mL <-> mg/L`) WITHOUT custom calibrations."""
    c1 = canonicalize_unit(u1)
    c2 = canonicalize_unit(u2)
    if not c1 or not c2:
        return False
    if c1 == c2:
        return True
    for fam_map in LINEAR_UNIT_FAMILIES.values():
        if c1 in fam_map and c2 in fam_map:
            return fam_map[c1] == fam_map[c2]
    return False


def _resolve_mw_to_g_per_mol(mw_raw: Any, mw_unit: str | None) -> tuple[Decimal | None, str | None]:
    if mw_raw is None or str(mw_raw).strip() == "":
        return None, None
    with localcontext() as ctx:
        ctx.prec = WORKING_DECIMAL_PREC
        try:
            mw_d = Decimal(str(mw_raw).strip())
        except InvalidOperation:
            return None, f"Invalid molecular weight literal: {mw_raw!r}"
        if not mw_d.is_finite() or mw_d <= 0:
            return None, f"Molecular weight must be positive finite, got {mw_raw!r}"
        if not mw_unit:
            return mw_d, None
        cu = canonicalize_unit(mw_unit) or str(mw_unit).strip()
        mm_fam = LINEAR_UNIT_FAMILIES["molar_mass"]
        if cu not in mm_fam:
            return None, f"Incompatible molecular weight unit '{mw_unit}' (expected g/mol, kg/mol, or mg/mol)"
        return mw_d * mm_fam[cu], None


def analyze_numeric_precision(num_str: str) -> dict[str, int]:
    """Compute significant figures and decimal places of a raw normalized numeric literal."""
    s = num_str.strip().lstrip("+-")
    if "e" in s.lower():
        mantissa, exp_s = re.split(r"[eE]", s, maxsplit=1)
        exp = int(exp_s)
    else:
        mantissa, exp = s, 0

    if "." in mantissa:
        int_p, frac_p = mantissa.split(".", 1)
        raw_dec_places = max(0, len(frac_p) - exp)
        digits = (int_p + frac_p).lstrip("0")
        sig_figs = max(1, len(digits))
    else:
        raw_dec_places = max(0, -exp)
        core_digits = mantissa.lstrip("0").rstrip("0")
        sig_figs = max(1, len(core_digits))
    return {"sig_figs": sig_figs, "decimal_places": raw_dec_places}


def repair_ieee754_float_noise(num_str: str) -> tuple[str, bool]:
    """Opt-in repair for IEEE-754 float export artifacts like 0.30000000000000004 -> 0.3."""
    s = num_str.strip()
    if not IEEE754_ARTIFACT_RE.match(s):
        return num_str, False
    with localcontext() as ctx:
        ctx.prec = WORKING_DECIMAL_PREC
        d = Decimal(s)
        cleaned = f"{d:.12f}".rstrip("0").rstrip(".")
        if cleaned in ("", "-0", "+0"):
            cleaned = "0"
        return cleaned, cleaned != s


def format_cleaned_decimal(
    val: Decimal,
    target_decimals: int | None = None,
    preserved_decimals: int | None = None,
    preserved_sig_figs: int | None = None,
    scale_applied: Decimal = Decimal("1"),
    offset_applied: Decimal = Decimal("0"),
    rounding_mode: str = "ROUND_HALF_UP",
) -> str:
    """Format Decimal cleanly under 50-digit working precision (safe for 30+ digit finite integers)."""
    with localcontext() as ctx:
        ctx.prec = WORKING_DECIMAL_PREC
        rmode = ROUND_HALF_EVEN if rounding_mode == "ROUND_HALF_EVEN" else ROUND_HALF_UP
        t_dec = int(target_decimals) if target_decimals is not None else None
        p_dec = int(preserved_decimals) if preserved_decimals is not None else None
        p_sig = int(preserved_sig_figs) if preserved_sig_figs is not None else None

        if val == 0:
            dec = t_dec if t_dec is not None else (p_dec if p_dec is not None else 0)
            if dec and dec > 0:
                return str(Decimal("0").quantize(Decimal(10) ** (-dec), rounding=rmode))
            return "0"

        if t_dec is not None:
            q = Decimal(10) ** (-t_dec)
            return f"{val.quantize(q, rounding=rmode):f}"

        if scale_applied == Decimal("1") and offset_applied == Decimal("0") and p_dec is not None:
            q = Decimal(10) ** (-p_dec)
            return f"{val.quantize(q, rounding=rmode):f}"

        if scale_applied == Decimal("1") and offset_applied != Decimal("0") and p_dec is not None:
            off_norm = offset_applied.normalize()
            off_exp = off_norm.as_tuple().exponent
            off_dec = max(0, -int(off_exp)) if isinstance(off_exp, int) else 2
            eff_dec = max(p_dec, off_dec) if (val != val.to_integral_value()) else p_dec
            q = Decimal(10) ** (-eff_dec)
            return f"{val.quantize(q, rounding=rmode):f}"

        if p_sig is not None and val != 0:
            adj = val.adjusted()
            dec_needed = max(0, p_sig - 1 - adj)
            if dec_needed <= 18:
                q = Decimal(10) ** (-dec_needed)
                rounded = val.quantize(q, rounding=rmode)
                if (val - rounded).copy_abs() <= Decimal("1e-28"):
                    return f"{rounded:f}"
                s_exact = f"{val:f}".rstrip("0").rstrip(".")
                if len(s_exact) <= 45:
                    return s_exact
                return f"{rounded:f}"

        s = f"{val:f}"
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return s


def _reverse_censor_op(op: str) -> str:
    return {"<": ">", "<=": ">=", ">": "<", ">=": "<="}.get(op, op)


def convert_unit_decimal(
    val: Decimal,
    from_unit: str,
    to_unit: str,
    mw_g_per_mol: float | str | Decimal | None = None,
    mw_unit: str | None = None,
    ppm_basis: str | None = None,
    allow_aqueous_ppm: bool = False,
    custom_conversions: list[dict[str, Any]] | None = None,
    column_name: str | None = None,
) -> dict[str, Any]:
    """Convert `val` from immutable `from_unit` to `to_unit` using 50-digit Decimal precision & rational metadata."""
    u_from = canonicalize_unit(from_unit) or from_unit
    u_to = canonicalize_unit(to_unit) or to_unit

    with localcontext() as ctx:
        ctx.prec = WORKING_DECIMAL_PREC

        # 1. Explicit custom conversion / calibration rules matching exact `u_from -> u_to`
        for idx, rule in enumerate(custom_conversions or []):
            rule_col = rule.get("column") or rule.get("metric") or rule.get("field")
            if rule_col and column_name and str(rule_col).strip().lower() != column_name.strip().lower():
                continue
            rf = canonicalize_unit(str(rule.get("from") or rule.get("from_unit") or ""))
            rt = canonicalize_unit(str(rule.get("to") or rule.get("to_unit") or ""))
            if rf == u_from and rt == u_to:
                sc_raw = str(rule.get("scale", rule.get("factor", "1"))).strip()
                off_raw = str(rule.get("offset", "0")).strip()
                try:
                    sc = Decimal(sc_raw)
                    off = Decimal(off_raw)
                except InvalidOperation:
                    return {"ok": False, "error": f"Invalid non-numeric factor/offset in custom conversion rule #{idx + 1}"}
                if not sc.is_finite() or sc == 0 or not off.is_finite():
                    return {"ok": False, "error": f"Custom conversion factor must be finite and non-zero (got scale={sc}, offset={off})"}
                ev_type = "custom_same_unit_calibration" if u_from == u_to else "custom_unit_conversion"
                return {
                    "ok": True,
                    "event_type": ev_type,
                    "value": (val * sc) + off,
                    "scale": sc,
                    "offset": off,
                    "scale_rational": sc_raw,
                    "offset_rational": off_raw,
                    "working_precision": WORKING_DECIMAL_PREC,
                    "rule_id": str(rule.get("rule_id") or f"workorder_custom_unit_{idx + 1}"),
                    "reversible_formula": f"x_raw = (x_unrounded_clean - ({off_raw})) / ({sc_raw})",
                }

        if u_from == u_to:
            return {
                "ok": True,
                "event_type": "unit_identity",
                "value": val,
                "scale": Decimal("1"),
                "offset": Decimal("0"),
                "scale_rational": "1",
                "offset_rational": "0",
                "working_precision": WORKING_DECIMAL_PREC,
                "rule_id": f"unit_identity:{u_from}",
                "reversible_formula": "x_raw = x_unrounded_clean",
            }

        # 2. Temperature affine family (exact cancellation order + rational coefficients for repeating expansions!)
        temp_units = {"K", "°C", "°F"}
        if u_from in temp_units and u_to in temp_units:
            if u_from == "°C" and u_to == "K":
                sc, off, out_v = Decimal("1"), Decimal("273.15"), val + Decimal("273.15")
                sc_rat, off_rat, rev_f = "1", "273.15", "x_raw = x_unrounded_clean - 273.15"
            elif u_from == "K" and u_to == "°C":
                sc, off, out_v = Decimal("1"), Decimal("-273.15"), val - Decimal("-273.15") * Decimal("-1")
                out_v = val - Decimal("273.15")
                sc_rat, off_rat, rev_f = "1", "-273.15", "x_raw = x_unrounded_clean + 273.15"
            elif u_from == "°F" and u_to == "°C":
                sc = Decimal("5") / Decimal("9")
                off = Decimal("-160") / Decimal("9")
                out_v = (val - Decimal("32")) * Decimal("5") / Decimal("9")
                sc_rat, off_rat, rev_f = "5/9", "-160/9", "x_raw = (x_unrounded_clean * 9 / 5) + 32"
            elif u_from == "°C" and u_to == "°F":
                sc = Decimal("9") / Decimal("5")
                off = Decimal("32")
                out_v = (val * Decimal("9") / Decimal("5")) + Decimal("32")
                sc_rat, off_rat, rev_f = "9/5", "32", "x_raw = (x_unrounded_clean - 32) * 5 / 9"
            elif u_from == "°F" and u_to == "K":
                sc = Decimal("5") / Decimal("9")
                off = (Decimal("-160") / Decimal("9")) + Decimal("273.15")
                out_v = ((val - Decimal("32")) * Decimal("5") / Decimal("9")) + Decimal("273.15")
                sc_rat, off_rat = "5/9", "459.67*5/9"
                rev_f = "x_raw = ((x_unrounded_clean - 273.15) * 9 / 5) + 32"
            else:
                sc = Decimal("9") / Decimal("5")
                off = (Decimal("-273.15") * Decimal("9") / Decimal("5")) + Decimal("32")
                out_v = ((val - Decimal("273.15")) * Decimal("9") / Decimal("5")) + Decimal("32")
                sc_rat, off_rat = "9/5", "-459.67"
                rev_f = "x_raw = ((x_unrounded_clean - 32) * 5 / 9) + 273.15"
            return {
                "ok": True,
                "event_type": "dimensional_unit_conversion",
                "value": out_v,
                "scale": sc,
                "offset": off,
                "scale_rational": sc_rat,
                "offset_rational": off_rat,
                "working_precision": WORKING_DECIMAL_PREC,
                "rule_id": f"affine_temperature:{u_from}->{u_to}",
                "reversible_formula": rev_f,
            }

        # 3. Same linear unit family
        for fam_name, fam_map in LINEAR_UNIT_FAMILIES.items():
            if u_from in fam_map and u_to in fam_map:
                scale = fam_map[u_from] / fam_map[u_to]
                is_1to1 = (scale == Decimal("1"))
                if u_from == "mmHg" or u_to == "mmHg":
                    sc_rat = f"({fam_map[u_from]})/({fam_map[u_to]})" if u_from != "mmHg" else f"101.325/(760*{fam_map[u_to]})"
                else:
                    sc_rat = f"{scale:f}".rstrip("0").rstrip(".") if "." in f"{scale:f}" else f"{scale:f}"
                return {
                    "ok": True,
                    "event_type": "unit_normalization_1to1" if is_1to1 else "dimensional_unit_conversion",
                    "value": val if is_1to1 else (val * scale),
                    "scale": scale,
                    "offset": Decimal("0"),
                    "scale_rational": "1" if is_1to1 else sc_rat,
                    "offset_rational": "0",
                    "working_precision": WORKING_DECIMAL_PREC,
                    "rule_id": f"unit_1to1_{fam_name}:{u_from}->{u_to}" if is_1to1 else f"linear_{fam_name}:{u_from}->{u_to}",
                    "reversible_formula": "x_raw = x_unrounded_clean" if is_1to1 else f"x_raw = x_unrounded_clean / ({sc_rat})",
                }

        # 4. Mass-fraction <-> Dimensionless ONLY when ppm_basis == 'mass'
        mf = LINEAR_UNIT_FAMILIES["mass_fraction"]
        dm = LINEAR_UNIT_FAMILIES["dimensionless"]
        if ppm_basis == "mass":
            if u_from in dm and u_to in mf:
                scale = (dm[u_from] * Decimal("1000000")) / mf[u_to]
                is_1to1 = (scale == Decimal("1"))
                return {
                    "ok": True,
                    "event_type": "unit_normalization_1to1" if is_1to1 else "dimensional_unit_conversion",
                    "value": val * scale,
                    "scale": scale,
                    "offset": Decimal("0"),
                    "scale_rational": str(scale),
                    "offset_rational": "0",
                    "working_precision": WORKING_DECIMAL_PREC,
                    "rule_id": f"declared_mass_basis_bridge:{u_from}->{u_to}",
                    "reversible_formula": f"x_raw = x_unrounded_clean / ({scale})",
                }
            if u_from in mf and u_to in dm:
                scale = (mf[u_from] / Decimal("1000000")) / dm[u_to]
                is_1to1 = (scale == Decimal("1"))
                return {
                    "ok": True,
                    "event_type": "unit_normalization_1to1" if is_1to1 else "dimensional_unit_conversion",
                    "value": val * scale,
                    "scale": scale,
                    "offset": Decimal("0"),
                    "scale_rational": str(scale),
                    "offset_rational": "0",
                    "working_precision": WORKING_DECIMAL_PREC,
                    "rule_id": f"declared_mass_basis_bridge:{u_from}->{u_to}",
                    "reversible_formula": f"x_raw = x_unrounded_clean / ({scale})",
                }

        # 5. Aqueous ppm/ppb <-> mass_per_volume ONLY when authorized
        mpv = LINEAR_UNIT_FAMILIES["mass_per_volume"]
        if (ppm_basis == "aqueous") or (ppm_basis is None and allow_aqueous_ppm):
            aq_map = {"ppm": Decimal("1"), "ppb": Decimal("0.001")}
            if u_from in aq_map and u_to in mpv:
                scale = aq_map[u_from] / mpv[u_to]
                is_1to1 = (scale == Decimal("1"))
                return {
                    "ok": True,
                    "event_type": "unit_normalization_1to1" if is_1to1 else "dimensional_unit_conversion",
                    "value": val * scale,
                    "scale": scale,
                    "offset": Decimal("0"),
                    "scale_rational": str(scale),
                    "offset_rational": "0",
                    "working_precision": WORKING_DECIMAL_PREC,
                    "rule_id": f"authorized_aqueous_ppm_bridge:{u_from}->{u_to}",
                    "reversible_formula": f"x_raw = x_unrounded_clean / ({scale})",
                }
            if u_from in mpv and u_to in aq_map:
                scale = mpv[u_from] / aq_map[u_to]
                is_1to1 = (scale == Decimal("1"))
                return {
                    "ok": True,
                    "event_type": "unit_normalization_1to1" if is_1to1 else "dimensional_unit_conversion",
                    "value": val * scale,
                    "scale": scale,
                    "offset": Decimal("0"),
                    "scale_rational": str(scale),
                    "offset_rational": "0",
                    "working_precision": WORKING_DECIMAL_PREC,
                    "rule_id": f"authorized_aqueous_ppm_bridge:{u_from}->{u_to}",
                    "reversible_formula": f"x_raw = x_unrounded_clean / ({scale})",
                }

        # 6. Molar concentration <-> Mass per volume via declared molecular weight (normalized to g/mol)
        mol_fam = LINEAR_UNIT_FAMILIES["molar_concentration"]
        mw_dec, mw_err = _resolve_mw_to_g_per_mol(mw_g_per_mol, mw_unit)
        if mw_err:
            return {"ok": False, "error": mw_err}
        if mw_dec is not None and mw_dec > 0:
            if u_from in mol_fam and u_to in mpv:
                scale = (mol_fam[u_from] * mw_dec) / mpv[u_to]
                return {
                    "ok": True,
                    "event_type": "dimensional_unit_conversion",
                    "value": val * scale,
                    "scale": scale,
                    "offset": Decimal("0"),
                    "scale_rational": f"({mol_fam[u_from]}*{mw_dec})/({mpv[u_to]})",
                    "offset_rational": "0",
                    "working_precision": WORKING_DECIMAL_PREC,
                    "rule_id": f"molar_to_mass_conc(MW_g_mol={mw_dec}):{u_from}->{u_to}",
                    "reversible_formula": f"x_raw = x_unrounded_clean / ({scale})",
                }
            if u_from in mpv and u_to in mol_fam:
                scale = (mpv[u_from] / mw_dec) / mol_fam[u_to]
                return {
                    "ok": True,
                    "event_type": "dimensional_unit_conversion",
                    "value": val * scale,
                    "scale": scale,
                    "offset": Decimal("0"),
                    "scale_rational": f"({mpv[u_from]})/({mw_dec}*{mol_fam[u_to]})",
                    "offset_rational": "0",
                    "working_precision": WORKING_DECIMAL_PREC,
                    "rule_id": f"mass_to_molar_conc(MW_g_mol={mw_dec}):{u_from}->{u_to}",
                    "reversible_formula": f"x_raw = x_unrounded_clean * ({mw_dec}*{mol_fam[u_to]}) / ({mpv[u_from]})",
                }

    extra_hint = ""
    if (u_from in mol_fam and u_to in mpv) or (u_from in mpv and u_to in mol_fam):
        extra_hint = " (explicit mw_g_per_mol required)"
    elif u_from in ("ppm", "ppb", "%") or u_to in ("ppm", "ppb", "%"):
        extra_hint = " (explicit ppm_basis='aqueous'|'mass' or custom_unit_conversions required)"
    return {"ok": False, "error": f"Incompatible or unauthorized unit conversion: '{u_from}' -> '{u_to}'{extra_hint}"}


def normalize_date_or_timestamp(
    raw_token: str,
    date_order_preference: str | None = None,
    target_tz: str = "UTC",
) -> dict[str, Any]:
    """Normalize unambiguous dates/timestamps to ISO-8601 (preserving fractional seconds & validating tz offsets)."""
    s = INVISIBLE_CHARS_RE.sub("", repair_mojibake_string(raw_token)[0]).translate(FULLWIDTH_TRANSLATION).strip()

    m_cn = re.match(r"^(\d{4})年(\d{1,2})月(\d{1,2})日(?:\s+(\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?)?$", s)
    if m_cn:
        y, mo, d = int(m_cn.group(1)), int(m_cn.group(2)), int(m_cn.group(3))
        try:
            if m_cn.group(4) is not None:
                hh, mm, ss = int(m_cn.group(4)), int(m_cn.group(5)), int(m_cn.group(6) or 0)
                frac = m_cn.group(7)
                dt_obj = dt.datetime(y, mo, d, hh, mm, ss)
                base_iso = dt_obj.strftime("%Y-%m-%dT%H:%M:%S")
                return {"ok": True, "iso": f"{base_iso}.{frac}" if frac else base_iso, "has_time": True}
            return {"ok": True, "iso": dt.date(y, mo, d).isoformat(), "has_time": False}
        except ValueError as exc:
            return {"ok": False, "reason": f"invalid_calendar_date:{exc}"}

    m_ymd = re.match(
        r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T\s](\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?\s*(Z|[+-]\d{2}:?\d{2})?)?$",
        s,
    )
    if m_ymd:
        y, mo, d = int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))
        try:
            if m_ymd.group(4) is None:
                return {"ok": True, "iso": dt.date(y, mo, d).isoformat(), "has_time": False}
            hh, mm, ss = int(m_ymd.group(4)), int(m_ymd.group(5)), int(m_ymd.group(6) or 0)
            frac = m_ymd.group(7)
            tz_s = m_ymd.group(8)
            if tz_s:
                if tz_s.upper() == "Z":
                    tz: dt.tzinfo = dt.timezone.utc
                else:
                    tz_clean = tz_s.replace(":", "")
                    sign = 1 if tz_clean[0] == "+" else -1
                    off_h = int(tz_clean[1:3])
                    off_min = int(tz_clean[3:5])
                    if off_h > 23 or off_min > 59:
                        return {"ok": False, "reason": f"invalid_timezone_offset:{tz_s}"}
                    tz = dt.timezone(dt.timedelta(minutes=sign * (off_h * 60 + off_min)))
                aware = dt.datetime(y, mo, d, hh, mm, ss, tzinfo=tz)
                if target_tz.upper() == "UTC":
                    conv = aware.astimezone(dt.timezone.utc)
                    base_s = conv.strftime("%Y-%m-%dT%H:%M:%S")
                    return {"ok": True, "iso": f"{base_s}.{frac}Z" if frac else f"{base_s}Z", "has_time": True}
                if target_tz.upper() in ("KEEP", "PRESERVE"):
                    base_s = aware.strftime("%Y-%m-%dT%H:%M:%S")
                    off_fmt = aware.strftime("%z")
                    off_iso = "Z" if off_fmt == "+0000" else f"{off_fmt[:3]}:{off_fmt[3:]}"
                    return {"ok": True, "iso": f"{base_s}.{frac}{off_iso}" if frac else f"{base_s}{off_iso}", "has_time": True}
                try:
                    zinfo = ZoneInfo(target_tz)
                    conv = aware.astimezone(zinfo)
                    base_s = conv.strftime("%Y-%m-%dT%H:%M:%S")
                    off_fmt = conv.strftime("%z")
                    off_iso = "Z" if off_fmt == "+0000" else f"{off_fmt[:3]}:{off_fmt[3:]}"
                    return {"ok": True, "iso": f"{base_s}.{frac}{off_iso}" if frac else f"{base_s}{off_iso}", "has_time": True}
                except ZoneInfoNotFoundError:
                    return {"ok": False, "reason": f"unknown_target_timezone:{target_tz}"}
            naive = dt.datetime(y, mo, d, hh, mm, ss)
            base_s = naive.strftime("%Y-%m-%dT%H:%M:%S")
            return {"ok": True, "iso": f"{base_s}.{frac}" if frac else base_s, "has_time": True}
        except ValueError as exc:
            return {"ok": False, "reason": f"invalid_ymd_datetime:{exc}"}

    m_dmony = re.match(r"^(\d{1,2})[-\s]([A-Za-z]{3,9})[-\s](\d{4})$", s)
    if m_dmony and m_dmony.group(2)[:3].lower() in MONTH_ABBR:
        d = int(m_dmony.group(1))
        mo = MONTH_ABBR[m_dmony.group(2)[:3].lower()]
        y = int(m_dmony.group(3))
        try:
            return {"ok": True, "iso": dt.date(y, mo, d).isoformat(), "has_time": False}
        except ValueError as exc:
            return {"ok": False, "reason": f"invalid_date:{exc}"}

    m_dmy = re.match(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{4})$", s)
    if m_dmy:
        a, b, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if a > 12 and b <= 12:
            d, mo = a, b
        elif b > 12 and a <= 12:
            mo, d = a, b
        elif a == b and a <= 12:
            mo, d = a, b
        elif date_order_preference and str(date_order_preference).upper() in ("DMY", "MDY"):
            mo, d = (b, a) if str(date_order_preference).upper() == "DMY" else (a, b)
        else:
            return {"ok": False, "reason": f"ambiguous_date_order_dmy_vs_mdy:{s}"}
        try:
            return {"ok": True, "iso": dt.date(y, mo, d).isoformat(), "has_time": False}
        except ValueError as exc:
            return {"ok": False, "reason": f"invalid_calendar_date:{exc}"}

    return {"ok": False, "reason": f"unrecognized_date_format:{s}"}


def _strip_verified_inline_unit_from_header(col: str) -> str:
    m_u = re.match(r"^(.*?)\s*[\[\(]([A-Za-zμµ°℃%/0-9·\-^⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹\s]+)[\]\)]\s*$", col)
    if m_u and m_u.group(1).strip() and POSITIVE_UNIT_TOKEN_RE.match(m_u.group(2).strip()):
        return m_u.group(1).strip()
    return col.strip()


def _non_empty_str_or_default(d: dict[str, Any], key: str, default: str) -> str:
    v = d.get(key)
    if v is None or (isinstance(v, str) and v.strip() == ""):
        return default
    return str(v).strip()


def _canonicalize_pk_token(raw: str, case_mode: str = "upper", norm_delims: bool = True) -> str:
    repaired, _ = repair_mojibake_string(raw)
    s = INVISIBLE_CHARS_RE.sub("", repaired)
    s = SPECIAL_SPACES_RE.sub(" ", s).translate(FULLWIDTH_TRANSLATION).strip()
    s = re.sub(r"\s+", " ", s)
    if norm_delims:
        s = re.sub(r"(?<=[A-Za-z0-9])[\s_–—]+(?=[A-Za-z0-9])", "-", s)
    cm = str(case_mode or "upper").lower()
    if cm == "upper":
        s = s.upper()
    elif cm == "lower":
        s = s.lower()
    return s


def _bind_single_typed_key_component(
    raw_val: Any,
    kcol: str,
    columns_spec: dict[str, dict[str, Any]],
    spec: dict[str, Any],
    global_extra_missing: set[str],
    is_summary_row: bool = False,
    is_explicit_null: bool = False,
) -> tuple[bool, str, str | None]:
    """Unified typed key binder shared across row Primary Keys, join keys, and subtotal `component_keys`."""
    kspec = columns_spec.get(kcol, {"name": kcol, "type": "string"})
    ktype = str(kspec.get("type") or "string").strip().lower()
    k_loc = str(kspec.get("number_locale") or spec.get("number_locale") or "auto")
    k_raw = "" if raw_val is None else str(raw_val)
    k_extra_m = global_extra_missing | set(parse_list_tokens(kspec.get("missing_tokens")))
    k_allowed = set(parse_list_tokens(kspec.get("allowed_values")))

    ktok = classify_cell_token(
        k_raw,
        is_explicit_null=(is_explicit_null or raw_val is None),
        extra_missing_tokens=k_extra_m,
        is_identifier=True,
        number_locale=k_loc,
        allowed_values=k_allowed,
    )
    if ktok["category"] == "missing_entry" and not is_summary_row:
        return False, "", "missing_entry"
    if ktok["category"] == "invalid_fault":
        return False, "", "invalid_fault"

    if ktype in ("date", "datetime", "timestamp") and not is_summary_row:
        dres = normalize_date_or_timestamp(
            k_raw,
            date_order_preference=spec.get("date_order_preference"),
            target_tz=str(spec.get("target_timezone") or "UTC"),
        )
        if dres["ok"]:
            return True, dres["iso"], None
        return False, "", "invalid_date_pk"

    if ktype in ("integer", "int") and not is_summary_row:
        k_stripped = INVISIBLE_CHARS_RE.sub("", repair_mojibake_string(k_raw)[0]).translate(FULLWIDTH_TRANSLATION).strip()
        p_int = parse_locale_numeric_literal(k_stripped, number_locale=k_loc)
        if not p_int["ok"]:
            return False, "", "non_integer_pk"
        with localcontext() as ctx:
            ctx.prec = WORKING_DECIMAL_PREC
            d_pk = Decimal(p_int["normalized"])
            if d_pk != d_pk.to_integral_value():
                return False, "", "fractional_integer_pk"
            raw_digits = k_stripped.lstrip("+-")
            if d_pk == 0:
                return True, "0", None
            if raw_digits.isdigit() and raw_digits.startswith("0") and len(raw_digits) > 1:
                return True, raw_digits, None
            return True, f"{d_pk.to_integral_value():f}", None

    norm_s = _canonicalize_pk_token(
        k_raw,
        case_mode=str(spec.get("normalize_pk_case") or "upper"),
        norm_delims=parse_bool_token(spec.get("normalize_pk_delimiters"), True),
    )
    if norm_s == "" and not is_summary_row:
        return False, "", "missing_entry"
    return True, norm_s, None


def _format_pk_display(pk_tuple: tuple[str, ...]) -> str:
    if len(pk_tuple) == 1:
        return pk_tuple[0]
    if all("|" not in part for part in pk_tuple):
        return "|".join(pk_tuple)
    return json.dumps(list(pk_tuple), ensure_ascii=False)


def _bind_long_dictionary(spec, tables, dictionary):
    """Compile declared metric rows only for unambiguous, homogeneous long tables."""
    sources = dictionary.get("metric_sources", {})
    if not sources or not tables:
        return
    cols = spec["columns"]
    headers = {h.casefold() for table in tables for h in table["headers"]}
    # Never remove a physical field, a mapped field or a declared primary key.
    refs = {k for k in sources if k in cols and k.casefold() not in headers
            and not cols[k].get("aliases") and k not in spec["primary_key"]}
    if not refs:
        return
    groups = ({"metric", "metric_id", "metric_code", "indicator", "指标", "指标编码"},
              {"value", "stored_value", "value_raw", "raw_value", "reported_value", "数值", "测量值", "原值"},
              {"unit", "stored_unit", "unit_raw", "raw_unit", "value_unit", "单位", "原始单位"})
    shared = set.intersection(*(set(t["headers"]) for t in tables))
    matches = [[k for k in shared if k.casefold() in g and k in cols] for g in groups]
    if any(len(m) != 1 for m in matches):
        return
    key, val, unit = [m[0] for m in matches]
    counts = {}
    for table in tables:
        for row in table["rows"]:
            label = str(row["cells"].get(key, "")).strip()
            counts[label] = counts.get(label, 0) + 1
    if not refs.intersection(counts):
        return
    audit = spec["draft_metric_binding"] = dict(selector=key, value=val, unit=unit,
        source_rows_by_metric=counts, sources={k:sources[k] for k in sorted(refs)},
        unresolved=sorted(set(counts)-refs), unused=sorted(refs-set(counts)), review=[])
    rules = {}
    for label in sorted(refs):
        rule = copy.deepcopy(cols[label])
        for ignored in ("name","type","aliases","is_primary_key"):
            rule.pop(ignored, None)
        if "target_unit" not in rule:
            audit["review"].append(f"{label}: specify a target unit before preflight")
        if len(sources[label]) > 1:
            snapshots = [r["normalized_value"] for r in dictionary["instruction_resolutions"]
                         if r["target"] == "field."+label]
            if any(s != snapshots[-1] for s in snapshots):
                audit["review"].append(f"{label}: reconcile the dictionary entries before preflight")
                rule.pop("target_unit", None)
        rule["rule_source"] = sources[label]
        rules[label] = rule
    for label in refs:
        del cols[label]
    for name in (key, unit):
        cols[name]["type"] = "string"
    cols[val].update(type="numeric", metric_by=key, unit_column=unit, metric_rules=rules)
    if key not in spec["primary_key"]:
        audit["review"].append(f"Check whether {key} is part of the deduplication key.")


def build_auto_cleaning_spec(ingest_bundle: dict[str, Any]) -> dict[str, Any]:
    """Synthesize a normalized draft cleaning_spec WITHOUT silently excluding candidate lookup tables."""
    dict_info = ingest_bundle.get("dictionary_and_workorder", {})
    fields_map: dict[str, dict[str, Any]] = {k: dict(v) for k, v in (dict_info.get("fields") or {}).items()}
    wo: dict[str, Any] = dict(dict_info.get("workorder_rules", {}))
    profiles: list[dict[str, Any]] = ingest_bundle.get("table_profiles", [])
    tables: list[dict[str, Any]] = ingest_bundle.get("loaded_tables", [])

    alias_to_canon: dict[str, str] = {}
    for fname, fspec in fields_map.items():
        if "type" in fspec and fspec["type"] is not None:
            fspec["type"] = str(fspec["type"]).strip().lower()
        if "disable_negative_sentinels" in fspec:
            fspec["disable_negative_sentinels"] = parse_bool_token(fspec["disable_negative_sentinels"], False)
        if "is_primary_key" in fspec:
            fspec["is_primary_key"] = parse_bool_token(fspec["is_primary_key"], False)
        alias_to_canon[fname.lower()] = fname
        for al in parse_list_tokens(fspec.get("aliases")):
            alias_to_canon[str(al).lower()] = fname

    explicit_inc_raw = parse_list_tokens(wo.get("include_table_ids"))
    resolved_explicit_inc: list[str] = []
    for raw_tid in explicit_inc_raw:
        ok_r, canon_tid, _ = resolve_table_id_reference(raw_tid, ingest_bundle)
        resolved_explicit_inc.append(canon_tid if (ok_r and canon_tid) else raw_tid)

    table_suggestions: list[dict[str, Any]] = []
    for t in ingest_bundle.get("table_inventory", []):
        table_suggestions.append(
            {
                "table_id": t["table_id"],
                "display_id": t.get("display_id", t["table_id"]),
                "suggested_role": t.get("suggested_role"),
                "role_reasons": t.get("role_reasons", []),
                "row_count": t.get("row_count", 0),
            }
        )

    raw_table_ops: dict[str, str] = {}
    for op_src_key in ("table_roles", "table_operations"):
        if isinstance(wo.get(op_src_key), dict):
            for tk, tv in wo[op_src_key].items():
                ok_t, c_tid, _ = resolve_table_id_reference(str(tk), ingest_bundle)
                raw_table_ops[c_tid if (ok_t and c_tid) else str(tk)] = str(tv).strip().lower()

    joins_list: list[dict[str, Any]] = [dict(j) for j in (wo.get("joins") or []) if isinstance(j, dict)]
    join_right_ids: set[str] = set()
    for j in joins_list:
        if j.get("right_table"):
            ok_rt, c_rt, _ = resolve_table_id_reference(str(j["right_table"]), ingest_bundle)
            if ok_rt and c_rt:
                j["right_table"] = c_rt
                join_right_ids.add(c_rt)
        if j.get("left_table") and str(j["left_table"]) != "*":
            ok_lt, c_lt, _ = resolve_table_id_reference(str(j["left_table"]), ingest_bundle)
            if ok_lt and c_lt:
                j["left_table"] = c_lt

    active_schema_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for p, t in zip(profiles, tables):
        tid = t["table_id"]
        t_op = raw_table_ops.get(tid, "")
        if t_op in ("reference_only", "query_only", "exclude", "ignore"):
            continue
        if resolved_explicit_inc and tid not in set(resolved_explicit_inc) and tid not in join_right_ids:
            continue
        active_schema_pairs.append((p, t))
    if not active_schema_pairs:
        active_schema_pairs = list(zip(profiles, tables))

    canonical_columns: dict[str, dict[str, Any]] = {fname: dict(fspec) for fname, fspec in fields_map.items()}
    for prof, tbl in active_schema_pairs:
        for col, cprof in prof.get("columns", {}).items():
            base_col = _strip_verified_inline_unit_from_header(col)
            canon = alias_to_canon.get(col.lower()) or alias_to_canon.get(base_col.lower()) or base_col
            cspec = canonical_columns.setdefault(canon, {"name": canon, "aliases": []})
            alias_to_canon.setdefault(canon.lower(), canon)
            if col != canon and col not in cspec.get("aliases", []):
                cspec.setdefault("aliases", []).append(col)
                alias_to_canon[col.lower()] = canon
            if "type" not in cspec or not cspec["type"]:
                sq_t = str((tbl.get("sqlite_column_types") or {}).get(col) or "").upper()
                role = cprof.get("inferred_role", "categorical_or_text")
                if role == "numeric_metric":
                    cspec["type"] = (
                        "integer"
                        if (
                            "INT" in sq_t
                            and cprof.get("subkinds", {}).get("plain_number", 0) > 0
                            and all("." not in s for s in cprof.get("samples", []))
                        )
                        else "numeric"
                    )
                elif role == "date_or_timestamp":
                    cspec["type"] = "date"
                else:
                    cspec["type"] = "string"
            else:
                cspec["type"] = str(cspec["type"]).strip().lower()
            if "target_unit" not in cspec:
                hu = canonicalize_unit(cprof.get("header_unit"))
                emb_u = [canonicalize_unit(u) for u in cprof.get("embedded_units_seen", {}).keys()]
                emb_u_clean = [u for u in dict.fromkeys(emb_u) if u]
                if hu:
                    cspec["target_unit"] = hu
                elif len(emb_u_clean) == 1:
                    cspec["target_unit"] = emb_u_clean[0]

    append_tables = [t for _, t in active_schema_pairs if t["table_id"] not in join_right_ids] or [t for _, t in active_schema_pairs]
    pk_cols: list[str] = []
    pk_explicitly_disabled = False
    if "primary_key" in wo and wo["primary_key"] is not None:
        if isinstance(wo["primary_key"], list) and len(wo["primary_key"]) == 0:
            pk_cols = []
            pk_explicitly_disabled = True
        else:
            raw_pks = parse_list_tokens(wo["primary_key"])
            if not raw_pks:
                pk_explicitly_disabled = True
            else:
                pk_cols = [alias_to_canon.get(str(k).lower(), str(k)) for k in raw_pks]
    else:
        pk_cols = [fn for fn, fs in canonical_columns.items() if parse_bool_token(fs.get("is_primary_key"), False)]
        if not pk_cols:
            for tbl in append_tables:
                if tbl.get("sqlite_declared_pk"):
                    mapped_sq_pk = [alias_to_canon.get(str(k).lower(), str(k)) for k in tbl["sqlite_declared_pk"]]
                    if all(k in canonical_columns for k in mapped_sq_pk):
                        pk_cols = mapped_sq_pk
                        break

    pk_case_mode = _non_empty_str_or_default(wo, "normalize_pk_case", "upper").lower()
    pk_norm_delims = parse_bool_token(wo.get("normalize_pk_delimiters"), WORKORDER_BOOL_DEFAULTS["normalize_pk_delimiters"])

    if not pk_cols and not pk_explicitly_disabled and canonical_columns:
        id_cands = [
            fn
            for fn in canonical_columns
            if re.search(r"(?:^|_)(?:id|code|sample|subject|station|record|stratum|编号|样品|样本|站点)(?:$|_)", fn, re.IGNORECASE)
        ]
        batch_cands = [
            fn
            for fn in canonical_columns
            if re.search(r"(?:^|_)(?:batch|lot|group|period|year|replicate|批次|分组|年份)(?:$|_)", fn, re.IGNORECASE)
        ]
        if id_cands:
            icol = id_cands[0]
            pk_cols = [icol]
            if batch_cands and append_tables:
                bcol = batch_cands[0]
                seen_pairs: dict[str, set[str]] = {}
                for t in append_tables:
                    raw_i_hdr = next(
                        (
                            h
                            for h in t.get("headers", [])
                            if (alias_to_canon.get(h.lower()) or alias_to_canon.get(_strip_verified_inline_unit_from_header(h).lower()) or h) == icol
                        ),
                        None,
                    )
                    raw_b_hdr = next(
                        (
                            h
                            for h in t.get("headers", [])
                            if (alias_to_canon.get(h.lower()) or alias_to_canon.get(_strip_verified_inline_unit_from_header(h).lower()) or h) == bcol
                        ),
                        None,
                    )
                    if not raw_i_hdr or not raw_b_hdr:
                        continue
                    for r in t.get("rows", []):
                        iv = _canonicalize_pk_token(r["cells"].get(raw_i_hdr, ""), case_mode=pk_case_mode, norm_delims=pk_norm_delims)
                        bv = _canonicalize_pk_token(r["cells"].get(raw_b_hdr, ""), case_mode=pk_case_mode, norm_delims=pk_norm_delims)
                        if iv and bv and iv.lower() not in SUMMARY_ROW_KEYWORDS:
                            seen_pairs.setdefault(iv, set()).add(bv)
                if any(len(bset) > 1 for bset in seen_pairs.values()):
                    pk_cols.append(bcol)

    spec_out: dict[str, Any] = {
        "spec_version": "3.0",
        "organizer_mode": "published_aggregate_table_no_imputation",
        "allow_imputation": False,
        "output_csv_name": _non_empty_str_or_default(wo, "output_csv_name", "cleaned_data.csv"),
        "include_table_ids": resolved_explicit_inc,
        "table_operations": raw_table_ops,
        "joins": joins_list,
        "table_suggestions": table_suggestions,
        "file_overrides": dict(wo.get("file_overrides") or {}),
        "drop_columns": parse_list_tokens(wo.get("drop_columns")),
        "primary_key": pk_cols,
        "normalize_pk_case": pk_case_mode,
        "normalize_pk_delimiters": pk_norm_delims,
        "allow_full_row_dedup_without_pk": parse_bool_token(
            wo.get("allow_full_row_dedup_without_pk"), WORKORDER_BOOL_DEFAULTS["allow_full_row_dedup_without_pk"]
        ),
        "dedup_strategy": _non_empty_str_or_default(wo, "dedup_strategy", "source_priority_then_completeness").lower(),
        "source_priority": parse_list_tokens(wo.get("source_priority")),
        "merge_complementary_duplicates": parse_bool_token(
            wo.get("merge_complementary_duplicates"), WORKORDER_BOOL_DEFAULTS["merge_complementary_duplicates"]
        ),
        "dedup_numeric_rel_tolerance": _non_empty_str_or_default(wo, "dedup_numeric_rel_tolerance", "1e-6"),
        "dedup_numeric_abs_tolerance": _non_empty_str_or_default(wo, "dedup_numeric_abs_tolerance", "0"),
        "conflict_policy": _non_empty_str_or_default(wo, "conflict_policy", "flag_retain_both").lower(),
        "summary_row_policy": _non_empty_str_or_default(wo, "summary_row_policy", "separate").lower(),
        "summary_row_selectors": wo.get("summary_row_selectors") if isinstance(wo.get("summary_row_selectors"), dict) else {},
        "summary_checks": list(wo.get("summary_checks") or []) if isinstance(wo.get("summary_checks"), list) else [],
        "censor_policy": _non_empty_str_or_default(wo, "censor_policy", "null_with_companion_flags").lower(),
        "emit_companion_status_columns": parse_bool_token(
            wo.get("emit_companion_status_columns"), WORKORDER_BOOL_DEFAULTS["emit_companion_status_columns"]
        ),
        "emit_companion_status_columns_in_main_csv": parse_bool_token(
            wo.get("emit_companion_status_columns_in_main_csv"), WORKORDER_BOOL_DEFAULTS["emit_companion_status_columns_in_main_csv"]
        ),
        "qc_violation_policy": _non_empty_str_or_default(wo, "qc_violation_policy", "flag_retain").lower(),
        "unit_source_precedence": _non_empty_str_or_default(wo, "unit_source_precedence", "strict").lower(),
        "allow_aqueous_ppm": parse_bool_token(wo.get("allow_aqueous_ppm"), WORKORDER_BOOL_DEFAULTS["allow_aqueous_ppm"]),
        "repair_float_artifacts": parse_bool_token(wo.get("repair_float_artifacts"), WORKORDER_BOOL_DEFAULTS["repair_float_artifacts"]),
        "render_stratum_plot": parse_bool_token(wo.get("render_stratum_plot"), WORKORDER_BOOL_DEFAULTS["render_stratum_plot"]) or bool(wo.get("plot_spec")),
        "plot_spec": dict(wo.get("plot_spec") or {}) if isinstance(wo.get("plot_spec"), dict) else {},
        "contract_exports": dict(wo.get("contract_exports") or {}) if isinstance(wo.get("contract_exports"), dict) else {},
        "number_locale": _non_empty_str_or_default(wo, "number_locale", "auto").lower(),
        "date_order_preference": wo.get("date_order_preference"),
        "target_timezone": _non_empty_str_or_default(wo, "target_timezone", "UTC"),
        "missing_tokens": sorted(set(parse_list_tokens(wo.get("missing_tokens")))),
        "custom_unit_conversions": list(wo.get("custom_unit_conversions") or []) if isinstance(wo.get("custom_unit_conversions"), list) else [],
        "cross_column_rules": list(wo.get("cross_column_rules") or []) if isinstance(wo.get("cross_column_rules"), list) else [],
        "columns": canonical_columns,
    }
    _bind_long_dictionary(spec_out, append_tables, dict_info)
    return spec_out


def compile_and_validate_cleaning_spec(
    base_spec: dict[str, Any],
    ingest_bundle: dict[str, Any],
    overlay: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Merge optional compact overlay onto `base_spec`, normalize booleans/numbers, and return actionable errors."""
    spec = copy.deepcopy(base_spec)
    errors: list[str] = []

    if isinstance(overlay, dict):
        settings_ov = overlay.get("settings") if isinstance(overlay.get("settings"), dict) else {}
        for k_s, v_s in settings_ov.items():
            spec[k_s] = copy.deepcopy(v_s)
        for k_top, v_top in overlay.items():
            if k_top in ("settings", "columns", "table_operations", "table_roles", "_note", "_comment"):
                continue
            spec[k_top] = copy.deepcopy(v_top)
        for op_k in ("table_roles", "table_operations"):
            if isinstance(overlay.get(op_k), dict):
                spec.setdefault("table_operations", {}).update(copy.deepcopy(overlay[op_k]))
        if isinstance(overlay.get("columns"), dict):
            cols_dst = spec.setdefault("columns", {})
            for col_k, col_ov in overlay["columns"].items():
                if isinstance(col_ov, dict):
                    cols_dst.setdefault(col_k, {"name": col_k}).update(copy.deepcopy(col_ov))

    # 1. Organizer Revision 2 no-imputation check
    b_imp, err_imp = parse_bool_strict(spec.get("allow_imputation", False), default=False)
    if err_imp or b_imp:
        errors.append(f"allow_imputation={spec.get('allow_imputation')!r}: source-value imputation is forbidden per Organizer Revision 2")
    spec["allow_imputation"] = False

    # 2. Strict boolean validation (prevents `bool('false') == True` and rejects invalid tokens like `'maybe'`)
    for b_key, b_def in WORKORDER_BOOL_DEFAULTS.items():
        if b_key in spec:
            b_val, b_err = parse_bool_strict(spec[b_key], default=b_def)
            if b_err:
                errors.append(f"{b_key}: {b_err}")
            spec[b_key] = b_val
        else:
            spec[b_key] = b_def

    # 3. Policy enum validation
    for enum_k, allowed_set in ALLOWED_POLICY_ENUMS.items():
        cur_e = str(spec.get(enum_k) or "").strip().lower()
        if cur_e:
            if cur_e not in allowed_set:
                errors.append(f"{enum_k}='{spec.get(enum_k)}' is invalid; allowed={sorted(allowed_set)}")
            else:
                spec[enum_k] = cur_e

    # 4. Tolerance & list/complex container checks
    with localcontext() as ctx:
        ctx.prec = WORKING_DECIMAL_PREC
        for tol_k in ("dedup_numeric_rel_tolerance", "dedup_numeric_abs_tolerance"):
            if spec.get(tol_k) is not None:
                try:
                    dtol = Decimal(str(spec[tol_k]).strip())
                    if not dtol.is_finite() or dtol < 0:
                        errors.append(f"{tol_k}={spec[tol_k]!r} must be a finite non-negative number")
                except InvalidOperation:
                    errors.append(f"{tol_k}={spec[tol_k]!r} is not a valid Decimal")

    for l_key in ("summary_checks", "cross_column_rules", "custom_unit_conversions", "joins"):
        if spec.get(l_key) is not None:
            if not isinstance(spec[l_key], list) or not all(isinstance(x, dict) for x in spec[l_key]):
                errors.append(f"{l_key} must be a list of JSON objects, got {type(spec[l_key]).__name__}")

    # 5. Validate every declared table ID in `include_table_ids`, `table_operations`, and `joins`!
    raw_inc = spec.get("include_table_ids")
    norm_inc: list[str] = []
    if raw_inc is not None:
        inc_tokens = raw_inc if isinstance(raw_inc, list) else parse_list_tokens(raw_inc)
        for tid_ref in inc_tokens:
            ok_t, canon_t, t_err = resolve_table_id_reference(str(tid_ref), ingest_bundle)
            if not ok_t or not canon_t:
                errors.append(f"include_table_ids: {t_err}")
            elif canon_t not in norm_inc:
                norm_inc.append(canon_t)
    spec["include_table_ids"] = norm_inc

    raw_ops = spec.get("table_operations") if isinstance(spec.get("table_operations"), dict) else {}
    if isinstance(spec.get("table_roles"), dict):
        merged_ops = dict(spec["table_roles"])
        merged_ops.update(raw_ops)
        raw_ops = merged_ops
    norm_ops: dict[str, str] = {}
    allowed_table_ops = {"append", "join_right", "reference_only", "query_only", "exclude"}
    for tk, tv in raw_ops.items():
        ok_t, canon_t, t_err = resolve_table_id_reference(str(tk), ingest_bundle)
        if not ok_t or not canon_t:
            errors.append(f"table_operations['{tk}']: {t_err}")
            continue
        op_s = str(tv).strip().lower()
        if op_s == "ignore":
            op_s = "exclude"
        if op_s not in allowed_table_ops:
            errors.append(f"table_operations['{tk}']='{tv}' invalid; allowed={sorted(allowed_table_ops)}")
            continue
        norm_ops[canon_t] = op_s
    spec["table_operations"] = norm_ops

    norm_joins: list[dict[str, Any]] = []
    for idx_j, j_raw in enumerate(spec.get("joins") or []):
        if not isinstance(j_raw, dict):
            continue
        j_obj = dict(j_raw)
        rt_ref = str(j_obj.get("right_table") or "").strip()
        ok_rt, canon_rt, rt_err = resolve_table_id_reference(rt_ref, ingest_bundle)
        if not ok_rt or not canon_rt:
            errors.append(f"joins[{idx_j}].right_table: {rt_err}")
        else:
            j_obj["right_table"] = canon_rt

        lt_ref = str(j_obj.get("left_table") or "*").strip()
        if lt_ref and lt_ref != "*":
            ok_lt, canon_lt, lt_err = resolve_table_id_reference(lt_ref, ingest_bundle)
            if not ok_lt or not canon_lt:
                errors.append(f"joins[{idx_j}].left_table: {lt_err}")
            else:
                j_obj["left_table"] = canon_lt
        else:
            j_obj["left_table"] = "*"

        on_val = j_obj.get("on")
        if isinstance(on_val, str) and on_val.strip():
            j_obj["on"] = parse_list_tokens(on_val)
        elif not (
            (isinstance(on_val, list) and len(on_val) > 0)
            or (isinstance(on_val, dict) and len(on_val) > 0)
        ):
            errors.append(f"joins[{idx_j}].on must be a non-empty key list or {{left_col: right_col}} object")

        how_v = str(j_obj.get("how") or "left").strip().lower()
        if how_v not in {"left", "inner"}:
            errors.append(f"joins[{idx_j}].how='{how_v}' invalid (expected left|inner)")
        j_obj["how"] = how_v

        card_v = str(j_obj.get("cardinality") or "many_to_one").strip().lower()
        if card_v not in {"many_to_one", "one_to_one", "one_to_many"}:
            errors.append(f"joins[{idx_j}].cardinality='{card_v}' invalid (expected many_to_one|one_to_one|one_to_many)")
        j_obj["cardinality"] = card_v

        def_unm = "null_fill" if how_v == "left" else "drop_left"
        unm_v = str(j_obj.get("unmatched_policy") or def_unm).strip().lower()
        if unm_v not in {"null_fill", "flag_retain", "error", "drop_left"}:
            errors.append(f"joins[{idx_j}].unmatched_policy='{unm_v}' invalid (expected null_fill|flag_retain|error|drop_left)")
        j_obj["unmatched_policy"] = unm_v
        norm_joins.append(j_obj)
    spec["joins"] = norm_joins

    # 6. Validate per-column domain settings (especially `decimal_places: "2"` coercion & validation!)
    cols_map = spec.get("columns")
    if not isinstance(cols_map, dict):
        errors.append("columns must be an object mapping canonical column names to column specs")
    else:
        for cname, cspec in cols_map.items():
            if not isinstance(cspec, dict):
                errors.append(f"columns['{cname}'] must be an object")
                continue
            if cspec.get("decimal_places") is not None and str(cspec.get("decimal_places")).strip() != "":
                raw_dp = cspec["decimal_places"]
                if isinstance(raw_dp, bool):
                    errors.append(f"columns['{cname}'].decimal_places cannot be boolean")
                else:
                    s_dp = str(raw_dp).strip()
                    if s_dp.lstrip("+").isdigit():
                        dp_int = int(s_dp)
                        if dp_int < 0 or dp_int > 30:
                            errors.append(f"columns['{cname}'].decimal_places={dp_int} out of supported range [0, 30]")
                        else:
                            cspec["decimal_places"] = dp_int
                    else:
                        errors.append(f"columns['{cname}'].decimal_places={raw_dp!r} must be a non-negative integer")
            else:
                cspec.pop("decimal_places", None)

            for cb_k, cb_def in (("disable_negative_sentinels", False), ("is_primary_key", False), ("min_inclusive", True), ("max_inclusive", True)):
                if cb_k in cspec and cspec[cb_k] is not None:
                    bv, berr = parse_bool_strict(cspec[cb_k], default=cb_def)
                    if berr:
                        errors.append(f"columns['{cname}'].{cb_k}: {berr}")
                    else:
                        cspec[cb_k] = bv

            for ce_k in ("number_locale", "qc_violation_policy", "censor_policy", "unit_source_precedence"):
                if cspec.get(ce_k):
                    ev = str(cspec[ce_k]).strip().lower()
                    if ev not in ALLOWED_POLICY_ENUMS[ce_k]:
                        errors.append(f"columns['{cname}'].{ce_k}='{cspec[ce_k]}' invalid; allowed={sorted(ALLOWED_POLICY_ENUMS[ce_k])}")
                    else:
                        cspec[ce_k] = ev

            if cspec.get("mw_g_per_mol") is not None:
                _, mw_err = _resolve_mw_to_g_per_mol(cspec.get("mw_g_per_mol"), cspec.get("mw_unit"))
                if mw_err:
                    errors.append(f"columns['{cname}']: {mw_err}")

            # Long-form data: each metric gets an isolated rule dictionary.
            if 'metric_by' in cspec or 'metric_rules' in cspec:
                sel = cspec.get("metric_by")
                helper = cspec.get("unit_column")
                entries = cspec.get("metric_rules")
                prefix = f"columns[{cname}].metric_rules"
                if not isinstance(sel, str) or sel == cname or sel not in cols_map:
                    errors.append(f"{prefix}: metric_by must identify another declared column")
                    continue
                if not isinstance(helper, str) or helper in {cname, sel} or helper not in cols_map:
                    errors.append(f"{prefix}: declare a distinct output unit_column")
                elif (cols_map[helper] or {}).get("drop_helper") or helper in parse_list_tokens(spec.get("drop_columns")):
                    errors.append(f"{prefix}: retain unit_column to distinguish quantities")
                if str(cspec.get("type", "")).lower() not in {"numeric","float","decimal","number","integer","int"}:
                    errors.append(f"{prefix}: numeric value column required")
                if sel in parse_list_tokens(spec.get("drop_columns")):
                    errors.append(f"{prefix}: retain metric_by column")
                if str(cspec.get("aggregation_rule", "")).lower() == "sum" or any(
                    it.get("column") == cname for it in spec.get("summary_checks", []) if isinstance(it, dict)
                ):
                    errors.append(f"{prefix}: mixed metrics cannot be summed; calculate totals separately within a single metric")
                if spec.get("render_stratum_plot") and (spec.get("plot_spec") or {}).get("column") in (None, cname):
                    errors.append(f"{prefix}: split by metric before plotting")
                if not isinstance(entries, dict) or not entries:
                    errors.append(f"{prefix}: non-empty mapping required")
                    continue
                for key in ("target_unit","source_unit","default_source_unit","min_value","max_value","min_unit","max_unit",
                            "lod","loq","uloq","lod_unit","loq_unit","uloq_unit","decimal_places","mw_g_per_mol","mw_unit","ppm_basis"):
                    cspec.pop(key,None)  # Never inherit an inferred whole-column unit/limit.
                normalized = set()
                for label, item in entries.items():
                    path = f"{prefix}[{label!r}]"
                    if not isinstance(item,dict) or not isinstance(label,str) or not label.strip() or label != label.strip():
                        errors.append(f"{path}: use an exact nonblank trimmed label and a rule object")
                        continue
                    if sel in parse_list_tokens(spec.get("primary_key")):
                        norm = _canonicalize_pk_token(label, str(spec.get("normalize_pk_case","upper")), spec.get("normalize_pk_delimiters", True))
                        if norm in normalized:
                            errors.append(f"{path}: duplicate metric after key normalization; preserve case/delimiters")
                        normalized.add(norm)
                    unsupported = set(item) - {"target_unit","source_unit","min_value","max_value","min_inclusive","max_inclusive",
                        "lod","loq","uloq","lod_unit","loq_unit","uloq_unit","decimal_places","missing_tokens","invalid_tokens",
                        "not_detected_tokens","qc_violation_policy","disable_negative_sentinels","rule_source","mw_g_per_mol","mw_unit","ppm_basis",
                        "min_unit","max_unit","number_locale"}
                    if unsupported:
                        errors.append(f"{path}: unsupported keys {sorted(unsupported)}")
                    if not isinstance(item.get("target_unit"),str) or not item["target_unit"].strip():
                        errors.append(f"{path}: declare target_unit")
                        continue
                    if item.get("number_locale","auto") not in ("auto","standard","eu"):
                        errors.append(f"{path}: invalid number_locale")
                    for vk, uk in (("min_value","min_unit"),("max_value","max_unit")):
                        if uk not in item:
                            continue
                        try:
                            value = Decimal(str(item[vk]))
                            origin = canonicalize_unit(item[uk])
                            target = canonicalize_unit(item["target_unit"])
                            if not (origin and target and value.is_finite()):
                                raise ValueError
                            if origin != target:
                                result = convert_unit_decimal(value,origin,target,
                                    mw_g_per_mol=item.get("mw_g_per_mol"),mw_unit=item.get("mw_unit"),
                                    ppm_basis=item.get("ppm_basis"),allow_aqueous_ppm=spec["allow_aqueous_ppm"])
                                if not result["ok"] or result["scale"] <= 0:
                                    raise ValueError
                                item[vk] = str(result["value"])
                                item[uk] = item["target_unit"]
                        except (KeyError, ValueError, InvalidOperation, TypeError, AttributeError):
                            errors.append(f"{path}: cannot convert {vk} ({item.get(uk)!r}) to target unit")
                    if "decimal_places" in item and (type(item["decimal_places"]) is not int or not 0 <= item["decimal_places"] <= 30):
                        errors.append(f"{path}: decimal_places must be an integer 0–30")
                    if item.get("qc_violation_policy","flag_retain") not in ALLOWED_POLICY_ENUMS["qc_violation_policy"]:
                        errors.append(f"{path}: invalid qc_violation_policy")
                    for k in ("min_inclusive","max_inclusive","disable_negative_sentinels"):
                        if k in item and type(item[k]) is not bool:
                            errors.append(f"{path}: {k} must be boolean")
                    try:
                        limits = {k: Decimal(str(item[k])) for k in ("min_value","max_value","lod","loq","uloq") if k in item}
                        if not all(n.is_finite() for n in limits.values()) or (
                            "min_value" in limits and "max_value" in limits and limits["min_value"] > limits["max_value"]
                        ):
                            raise ValueError
                    except (ValueError,InvalidOperation):
                        errors.append(f"{path}: expected ordered finite bounds in target units and finite detection limits")
    return spec, errors


def _clear_cell_to_invalid(
    cname: str,
    row_values: dict[str, Any],
    row_decimals: dict[str, Decimal | None],
    row_unrounded: dict[str, Decimal | None],
    row_dispersions: dict[str, str | None],
    row_unrounded_disp: dict[str, Decimal | None],
    row_statuses: dict[str, str],
    row_censor_ops: dict[str, str | None],
    row_censor_limits: dict[str, str | None],
    row_unrounded_limits: dict[str, Decimal | None],
    row_rounded_to_zero: dict[str, bool],
    row_exact_affine_zero: dict[str, bool] | None = None,
    row_shifted_from_zero: dict[str, bool] | None = None,
    row_censor_meta: dict[str, dict[str, Any]] | None = None,
) -> None:
    row_values[cname] = None
    row_decimals[cname] = None
    row_unrounded[cname] = None
    row_dispersions[cname] = None
    row_unrounded_disp[cname] = None
    row_statuses[cname] = "invalid_fault"
    row_censor_ops[cname] = None
    row_censor_limits[cname] = None
    row_unrounded_limits[cname] = None
    row_rounded_to_zero[cname] = False
    if row_exact_affine_zero is not None:
        row_exact_affine_zero[cname] = False
    if row_shifted_from_zero is not None:
        row_shifted_from_zero[cname] = False
    if row_censor_meta is not None:
        row_censor_meta.pop(cname, None)


def _evaluate_cross_column_rules_on_row(
    rb: dict[str, Any],
    cross_rules: list[dict[str, Any]],
    qc_findings: list[dict[str, Any]],
    cell_ledger: list[dict[str, Any]] | None = None,
    uncertainty_items: list[dict[str, Any]] | None = None,
    stage_note: str = "row_eval",
) -> bool:
    """Evaluate cross-column rules using exact 50-digit unrounded Decimals and distinct `rule_id` tags."""
    exclude_row = False
    unrounded_map = rb["unrounded_decimals"]

    def _nullify_cols(cols_to_null: list[str], reason: str, rule_id: str) -> None:
        for nc in cols_to_null:
            if nc not in rb["values"]:
                continue
            raw_orig = rb["raw_snapshot"].get(nc, "")
            _clear_cell_to_invalid(
                nc,
                rb["values"],
                rb["decimals"],
                rb["unrounded_decimals"],
                rb["dispersions"],
                rb["unrounded_dispersions"],
                rb["statuses"],
                rb["censor_ops"],
                rb["censor_limits"],
                rb["unrounded_censor_limits"],
                rb["rounded_to_zero"],
                rb.get("exact_affine_zero"),
                rb.get("shifted_from_source_zero"),
                rb.get("censor_meta"),
            )
            if cell_ledger is not None:
                cell_ledger.append(
                    {
                        "record_id": rb["record_id"],
                        "table_id": rb["table_id"],
                        "source_file": rb["source_file"],
                        "source_row": rb["source_row"],
                        "primary_key": rb["primary_key"],
                        "column": nc,
                        "fault_category": "cross_column_qc_nullification",
                        "faults_detected": [reason],
                        "action": "nullify_invalid_per_cross_column_rule",
                        "raw_value": raw_orig,
                        "cleaned_value": None,
                        "rule_id": rule_id,
                    }
                )

    for idx_cc, cc_rule in enumerate(cross_rules, start=1):
        if not isinstance(cc_rule, dict):
            continue
        rtype = str(cc_rule.get("type") or "").lower()
        rule_id = str(cc_rule.get("rule_id") or cc_rule.get("id") or f"cc_rule_{idx_cc}_{rtype}")
        tol = Decimal(str(cc_rule.get("tolerance", "0.01")))
        act = str(cc_rule.get("action") or "flag_retain").lower()
        if act not in ("flag_retain", "exclude_row", "nullify_invalid") and uncertainty_items is not None:
            uncertainty_items.append(
                {"issue_type": "unsupported_cross_column_action", "rule_id": rule_id, "action": act, "detail": f"Unknown cross_column action '{act}'; treated as flag_retain."}
            )
        if rtype in ("lte", "less_or_equal"):
            lc, rc = str(cc_rule.get("left")), str(cc_rule.get("right"))
            lv, rv = unrounded_map.get(lc), unrounded_map.get(rc)
            tag = f"{rule_id}:cross_col_lte:{lc}<={rc}"
            if lv is not None and rv is not None and (lv - rv) > tol and tag not in rb["qc_flags"]:
                msg = f"Cross-column violation [{rule_id}] ({stage_note}): {lc} ({lv:f}) > {rc} ({rv:f}) beyond tolerance {tol}"
                rb["qc_flags"].append(tag)
                qc_findings.append(
                    {
                        "record_id": rb["record_id"],
                        "table_id": rb["table_id"],
                        "source_row": rb["source_row"],
                        "primary_key": rb["primary_key"],
                        "column": f"{lc},{rc}",
                        "rule_id": rule_id,
                        "rule_type": "cross_column_lte",
                        "action": act,
                        "detail": msg,
                    }
                )
                if act == "exclude_row":
                    exclude_row = True
                elif act == "nullify_invalid":
                    targets = [str(c) for c in (cc_rule.get("nullify_columns") or [lc, rc])]
                    _nullify_cols(targets, msg, rule_id)
        elif rtype == "sum_equals":
            comps = [str(c) for c in (cc_rule.get("components") or [])]
            comp_vals = [unrounded_map.get(c) for c in comps]
            tag = f"{rule_id}:sum_mismatch:{'+'.join(comps)}"
            if comps and all(v is not None for v in comp_vals) and tag not in rb["qc_flags"]:
                actual_sum = sum((v for v in comp_vals if v is not None), Decimal("0"))
                target_v = (
                    unrounded_map.get(str(cc_rule["target_col"]))
                    if cc_rule.get("target_col")
                    else Decimal(str(cc_rule.get("target", "100")))
                )
                if target_v is not None and (actual_sum - target_v).copy_abs() > tol:
                    msg = f"Sum [{rule_id}] of {comps} = {actual_sum:f} != expected {target_v:f} (tol={tol}, stage={stage_note})"
                    rb["qc_flags"].append(tag)
                    qc_findings.append(
                        {
                            "record_id": rb["record_id"],
                            "table_id": rb["table_id"],
                            "source_row": rb["source_row"],
                            "primary_key": rb["primary_key"],
                            "column": "+".join(comps),
                            "rule_id": rule_id,
                            "rule_type": "cross_column_sum_consistency",
                            "action": act,
                            "detail": msg,
                        }
                    )
                    if act == "exclude_row":
                        exclude_row = True
                    elif act == "nullify_invalid":
                        targets = [str(c) for c in (cc_rule.get("nullify_columns") or comps)]
                        _nullify_cols(targets, msg, rule_id)
        elif rtype and uncertainty_items is not None:
            uncertainty_items.append(
                {"issue_type": "unsupported_cross_column_rule_type", "rule_id": rule_id, "rule_type": rtype, "detail": f"Unrecognized cross_column_rules type '{rtype}'."}
            )
    return exclude_row


def execute_cleaning(
    ingest_bundle: dict[str, Any],
    spec: dict[str, Any],
    overlay: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run deterministic 50-digit Decimal cleaning, table joins, PK dedup, and component-scoped subtotal checks."""
    norm_spec, preflight_errors = compile_and_validate_cleaning_spec(spec, ingest_bundle, overlay=overlay)
    if preflight_errors:
        raise ValueError("Invalid cleaning specification:\n- " + "\n- ".join(preflight_errors))
    spec = norm_spec

    with localcontext() as root_ctx:
        root_ctx.prec = WORKING_DECIMAL_PREC
        return _execute_cleaning_under_50digit_ctx(ingest_bundle, spec)


def _execute_cleaning_under_50digit_ctx(
    ingest_bundle: dict[str, Any],
    spec: dict[str, Any],
) -> dict[str, Any]:
    all_tables: list[dict[str, Any]] = ingest_bundle.get("loaded_tables", [])
    tables_by_id: dict[str, dict[str, Any]] = {t["table_id"]: t for t in all_tables}
    inc_ids: list[str] = list(spec.get("include_table_ids") or [])
    table_ops: dict[str, str] = dict(spec.get("table_operations") or {})
    joins_spec: list[dict[str, Any]] = list(spec.get("joins") or [])
    join_right_ids = {str(j["right_table"]) for j in joins_spec if j.get("right_table")}

    # Determine confirmed operation for every analytical/lookup table in `loaded_tables`
    append_tables: list[dict[str, Any]] = []
    join_right_tables: list[dict[str, Any]] = []
    confirmed_table_plan: dict[str, dict[str, str]] = {}

    for tbl in all_tables:
        tid = tbl["table_id"]
        decl_op = table_ops.get(tid)
        if decl_op in ("reference_only", "query_only", "exclude"):
            confirmed_table_plan[tid] = {"operation": decl_op, "rationale": f"workorder_table_operation:{decl_op}"}
            continue
        if tid in join_right_ids and decl_op != "append":
            join_right_tables.append(tbl)
            confirmed_table_plan[tid] = {"operation": "join_right", "rationale": "declared_right_table_in_joins"}
            continue
        if decl_op == "join_right":
            join_right_tables.append(tbl)
            confirmed_table_plan[tid] = {"operation": "join_right", "rationale": "workorder_table_operation:join_right"}
            continue
        if inc_ids and tid not in set(inc_ids):
            confirmed_table_plan[tid] = {"operation": "excluded_by_workorder_selection", "rationale": "not_in_declared_include_table_ids"}
            continue
        append_tables.append(tbl)
        if tid in join_right_ids:
            join_right_tables.append(tbl)
        rationale = "declared_in_include_table_ids" if (inc_ids and tid in set(inc_ids)) else (
            "workorder_table_operation:append" if decl_op == "append" else "default_retain_all_non_rule_tables"
        )
        confirmed_table_plan[tid] = {"operation": "append", "rationale": rationale}

    if not append_tables and all_tables:
        raise ValueError("Table operation plan left 0 analytical 'append' tables to clean.")

    active_tables_for_columns = append_tables + [rt for rt in join_right_tables if rt not in append_tables]
    columns_spec: dict[str, dict[str, Any]] = {k: dict(v) for k, v in (spec.get("columns") or {}).items()}
    global_extra_missing = {str(x) for x in parse_list_tokens(spec.get("missing_tokens"))}
    emit_flags = parse_bool_token(spec.get("emit_companion_status_columns"), True)
    global_censor_policy = str(spec.get("censor_policy") or "null_with_companion_flags")
    summary_policy = str(spec.get("summary_row_policy") or "separate")
    summary_selectors = spec.get("summary_row_selectors") if isinstance(spec.get("summary_row_selectors"), dict) else {}
    default_qc_policy = str(spec.get("qc_violation_policy") or "flag_retain")
    global_unit_precedence = str(spec.get("unit_source_precedence") or "strict").lower()
    allow_aq_ppm = parse_bool_token(spec.get("allow_aqueous_ppm"), False)
    repair_floats = parse_bool_token(spec.get("repair_float_artifacts"), False)
    number_locale = str(spec.get("number_locale") or "auto")
    custom_units = list(spec.get("custom_unit_conversions") or [])
    cross_rules = list(spec.get("cross_column_rules") or [])

    raw_pk_cfg = {str(k).lower() for k in parse_list_tokens(spec.get("primary_key"))}
    dropped_cols_cfg = {str(c).lower() for c in parse_list_tokens(spec.get("drop_columns")) if str(c).lower() not in raw_pk_cfg}

    alias_map: dict[str, str] = {}
    ordered_canon_cols: list[str] = []
    for cname, cspec in list(columns_spec.items()):
        cspec["type"] = str(cspec.get("type") or "string").strip().lower()
        if cname.lower() in dropped_cols_cfg and not parse_bool_token(cspec.get("is_primary_key"), False):
            del columns_spec[cname]
            continue
        ordered_canon_cols.append(cname)
        alias_map[cname.lower()] = cname
        for al in parse_list_tokens(cspec.get("aliases")):
            if str(al).lower() not in alias_map:
                alias_map[str(al).lower()] = cname

    unit_helper_cols: set[str] = set()
    for tbl in active_tables_for_columns:
        for h in tbl.get("headers", []):
            base_h = _strip_verified_inline_unit_from_header(h)
            mapped_existing = alias_map.get(h.lower()) or alias_map.get(base_h.lower())
            if h.lower() in dropped_cols_cfg or (mapped_existing and mapped_existing.lower() in dropped_cols_cfg):
                continue
            if not mapped_existing:
                alias_map[h.lower()] = base_h
                columns_spec.setdefault(base_h, {"name": base_h, "type": "string"})
                columns_spec[base_h]["type"] = str(columns_spec[base_h].get("type") or "string").strip().lower()
                ordered_canon_cols.append(base_h)
            elif h.lower() not in alias_map:
                alias_map[h.lower()] = mapped_existing

    for cname, cspec in columns_spec.items():
        cspec["type"] = str(cspec.get("type") or "string").strip().lower()
        if cspec.get("unit_column"):
            resolved_u = alias_map.get(str(cspec["unit_column"]).lower(), str(cspec["unit_column"]))
            cspec["unit_column"] = resolved_u
            unit_helper_cols.add(resolved_u.lower())
        else:
            for cand_u in (f"{cname}_unit", f"{cname}_units", f"{cname}单位"):
                if cand_u.lower() in alias_map:
                    cspec["unit_column"] = alias_map[cand_u.lower()]
                    unit_helper_cols.add(cspec["unit_column"].lower())
                    break

    raw_pk_list = spec.get("primary_key")
    if isinstance(raw_pk_list, list) and len(raw_pk_list) == 0:
        pk_cols = []
    else:
        pk_cols = [alias_map.get(str(k).lower(), str(k)) for k in parse_list_tokens(raw_pk_list)]

    for cname, cspec in columns_spec.items():
        cspec["is_primary_key"] = cname in pk_cols
        cspec["is_unit_helper"] = cname.lower() in unit_helper_cols

    # Pre-convert unit-bearing physical bounds (`min_unit` / `max_unit`) into `target_unit`!
    for cname, cspec in columns_spec.items():
        t_unit = canonicalize_unit(cspec.get("target_unit"))
        for b_val_k, b_unit_k in (("min_value", "min_unit"), ("max_value", "max_unit")):
            b_raw = cspec.get(b_val_k)
            b_u = canonicalize_unit(cspec.get(b_unit_k))
            if b_raw is not None and b_u and t_unit and b_u != t_unit:
                b_conv = convert_unit_decimal(
                    Decimal(str(b_raw)),
                    b_u,
                    t_unit,
                    mw_g_per_mol=cspec.get("mw_g_per_mol"),
                    mw_unit=cspec.get("mw_unit"),
                    ppm_basis=cspec.get("ppm_basis"),
                    allow_aqueous_ppm=allow_aq_ppm,
                    custom_conversions=custom_units,
                    column_name=cname,
                )
                if not b_conv["ok"]:
                    raise ValueError(f"Cannot convert {b_val_k}='{b_raw} {b_u}' to target_unit '{t_unit}' on '{cname}': {b_conv['error']}")
                if b_conv["scale"] < 0:
                    raise ValueError(f"Negative scale conversion not supported on {b_val_k} bound for '{cname}'")
                cspec[f"{b_val_k}_in_source_unit"] = f"{b_raw} {b_u}"
                cspec[b_val_k] = f"{b_conv['value']:f}"
                cspec[b_unit_k] = t_unit

    known_units_vocab = (
        set(CASE_SENSITIVE_UNITS.values())
        | set(UNIT_SYNONYMS.values())
        | {u for fam in LINEAR_UNIT_FAMILIES.values() for u in fam}
        | {canonicalize_unit(str(cu.get("from") or cu.get("from_unit") or "")) for cu in custom_units}
        | {canonicalize_unit(str(cu.get("to") or cu.get("to_unit") or "")) for cu in custom_units}
    )

    tbl_col_has_eu_comma: dict[tuple[str, str], bool] = {}
    col_units_observed: dict[str, set[str]] = {c: set() for c in ordered_canon_cols}
    for tbl in active_tables_for_columns:
        tid_pre = tbl["table_id"]
        hdr_to_canon = {
            rh: alias_map.get(rh.lower(), rh)
            for rh in tbl.get("headers", [])
            if rh.lower() not in dropped_cols_cfg
        }
        canon_to_hdr = {cc: rh for rh, cc in hdr_to_canon.items()}
        for raw_h, cc in hdr_to_canon.items():
            col_loc = str(columns_spec.get(cc, {}).get("number_locale") or number_locale)
            hu = canonicalize_unit(tbl.get("header_units", {}).get(raw_h))
            if hu:
                col_units_observed.setdefault(cc, set()).add(hu)
            u_helper_canon = columns_spec.get(cc, {}).get("unit_column")
            u_helper_raw_h = canon_to_hdr.get(u_helper_canon) if u_helper_canon else None
            for r_obj in tbl.get("rows", []):
                ti = classify_cell_token(r_obj["cells"].get(raw_h, ""), number_locale=col_loc)
                if ti.get("has_eu_decimal_comma") or ti.get("subkind") == "european_decimal_comma":
                    tbl_col_has_eu_comma[(tid_pre, cc)] = True
                cu = canonicalize_unit(ti.get("unit"))
                if cu and cu in known_units_vocab:
                    col_units_observed.setdefault(cc, set()).add(cu)
                if u_helper_raw_h:
                    h_cu = canonicalize_unit(r_obj["cells"].get(u_helper_raw_h, ""))
                    if h_cu and h_cu in known_units_vocab:
                        col_units_observed.setdefault(cc, set()).add(h_cu)

    cell_ledger: list[dict[str, Any]] = []
    conversion_ledger: list[dict[str, Any]] = []
    qc_findings: list[dict[str, Any]] = []
    uncertainty_items: list[dict[str, Any]] = []
    aggregate_checks: list[dict[str, Any]] = []
    schema_alignment: list[dict[str, Any]] = []

    for ierr in ingest_bundle.get("ingest_errors", []):
        uncertainty_items.append(
            {
                "issue_type": "ingest_or_rule_parse_error",
                "severity": ierr.get("severity", "fatal"),
                "path": ierr.get("path"),
                "detail": ierr.get("error"),
            }
        )

    rec_seq = 0
    conv_seq = 0

    def _clean_single_table_rows(
        tbl: dict[str, Any],
        assign_main_record_ids: bool,
        active_key_cols: list[str],
    ) -> list[dict[str, Any]]:
        nonlocal rec_seq, conv_seq
        tid = tbl["table_id"]
        spath = tbl["source_path"]
        tbl_col_sources: dict[str, list[str]] = {}
        for h in tbl.get("headers", []):
            if h.lower() in dropped_cols_cfg:
                if assign_main_record_ids:
                    schema_alignment.append({"table_id": tid, "raw_column": h, "canonical_column": None, "action": "dropped_per_spec"})
                continue
            canon = alias_map.get(h.lower(), h)
            tbl_col_sources.setdefault(canon, []).append(h)
            if assign_main_record_ids:
                schema_alignment.append(
                    {
                        "table_id": tid,
                        "raw_column": h,
                        "canonical_column": canon,
                        "header_unit": tbl.get("header_units", {}).get(h),
                        "action": "renamed_alias" if h != canon else "retained",
                    }
                )

        for canon_c, raw_list in tbl_col_sources.items():
            if len(raw_list) > 1:
                uncertainty_items.append(
                    {
                        "issue_type": "intra_table_alias_collision",
                        "table_id": tid,
                        "canonical_column": canon_c,
                        "raw_columns": raw_list,
                        "detail": f"Multiple columns {raw_list} in {tid} map to '{canon_c}'; conflicting non-empty cells will be flagged.",
                    }
                )

        cleaned_tbl_bundles: list[dict[str, Any]] = []
        dim_seq = 0
        for r_obj in tbl.get("rows", []):
            if assign_main_record_ids:
                rec_seq += 1
                record_id = f"rec_{rec_seq:05d}"
            else:
                dim_seq += 1
                record_id = f"dim_{tid}_{dim_seq:05d}"
            src_row = r_obj["__source_row__"]
            raw_cells = r_obj["cells"]
            sql_nulls = set(r_obj.get("__sql_null_cols__", []))
            missing_json_keys = set(r_obj.get("__missing_key_cols__", []))

            canon_raw: dict[str, str] = {c: "" for c in ordered_canon_cols}
            canon_is_null: dict[str, bool] = {c: True for c in ordered_canon_cols}
            canon_is_missing_key: dict[str, bool] = {c: True for c in ordered_canon_cols}
            canon_header_unit: dict[str, str | None] = {}
            alias_conflict_cols: dict[str, list[str]] = {}

            for canon_c, raw_list in tbl_col_sources.items():
                non_empty_vals: list[tuple[str, str]] = []
                any_present_not_sql_null = False
                any_key_present = False
                for rh in raw_list:
                    rv = raw_cells.get(rh, "")
                    if rh not in missing_json_keys:
                        any_key_present = True
                    if rh not in sql_nulls and rh not in missing_json_keys:
                        any_present_not_sql_null = True
                    if rv.strip() != "":
                        non_empty_vals.append((rh, rv))
                canon_is_missing_key[canon_c] = not any_key_present
                if len(non_empty_vals) == 0:
                    canon_raw[canon_c] = ""
                    canon_is_null[canon_c] = not any_present_not_sql_null
                elif len(non_empty_vals) == 1:
                    rh0, rv0 = non_empty_vals[0]
                    canon_raw[canon_c] = rv0
                    canon_is_null[canon_c] = False
                    if tbl.get("header_units", {}).get(rh0):
                        canon_header_unit[canon_c] = tbl["header_units"][rh0]
                else:
                    distinct_trimmed = {rv.strip() for _, rv in non_empty_vals}
                    if len(distinct_trimmed) > 1:
                        alias_conflict_cols[canon_c] = [f"{rh}={rv!r}" for rh, rv in non_empty_vals]
                    rh0, rv0 = non_empty_vals[0]
                    canon_raw[canon_c] = rv0
                    canon_is_null[canon_c] = False
                    if tbl.get("header_units", {}).get(rh0):
                        canon_header_unit[canon_c] = tbl["header_units"][rh0]

            is_summary_row = False
            summary_label = ""
            sel_cols_raw = parse_list_tokens(summary_selectors.get("columns"))
            if sel_cols_raw:
                check_cols = [alias_map.get(c.lower(), c) for c in sel_cols_raw if alias_map.get(c.lower(), c) in ordered_canon_cols]
            else:
                non_num_lead = [
                    c for c in ordered_canon_cols[:3]
                    if columns_spec.get(c, {}).get("type", "string") not in ("numeric", "float", "decimal", "number")
                ]
                check_cols = list(dict.fromkeys((active_key_cols or []) + non_num_lead)) or ordered_canon_cols[:2]
            declared_sc_labels = {
                str(sc.get("summary_label")).strip().lower()
                for sc in (spec.get("summary_checks") or [])
                if isinstance(sc, dict) and str(sc.get("summary_label") or "").strip()
            }
            extra_sum_labels = {s.lower() for s in parse_list_tokens(summary_selectors.get("labels"))} | declared_sc_labels
            sum_prefixes = tuple(
                p.lower()
                for p in (parse_list_tokens(summary_selectors.get("prefixes")) or ["subtotal ", "sub-total ", "grand total ", "小计", "合计"])
            )
            if assign_main_record_ids and summary_policy != "treat_as_detail":
                for ck in check_cols:
                    v_clean = INVISIBLE_CHARS_RE.sub("", repair_mojibake_string(canon_raw.get(ck, ""))[0]).strip()
                    v_low = v_clean.lower()
                    if v_low in (SUMMARY_ROW_KEYWORDS | extra_sum_labels) or (
                        sum_prefixes and v_low.startswith(sum_prefixes) and "_" not in v_low
                    ):
                        is_summary_row = True
                        summary_label = v_clean
                        break

            row_values: dict[str, Any] = {}
            row_decimals: dict[str, Decimal | None] = {}
            row_unrounded: dict[str, Decimal | None] = {}
            row_dispersions: dict[str, str | None] = {}
            row_unrounded_disp: dict[str, Decimal | None] = {}
            row_statuses: dict[str, str] = {}
            row_censor_ops: dict[str, str | None] = {}
            row_censor_limits: dict[str, str | None] = {}
            row_unrounded_limits: dict[str, Decimal | None] = {}
            row_censor_syms: dict[str, str | None] = {}
            row_censor_meta: dict[str, dict[str, Any]] = {}
            row_rounded_to_zero: dict[str, bool] = {}
            row_exact_affine_zero: dict[str, bool] = {}
            row_shifted_from_zero: dict[str, bool] = {}
            row_source_sig_figs: dict[str, int] = {}
            row_source_dec_places: dict[str, int] = {}
            row_effective_raw_units: dict[str, str | None] = {}
            row_qc_flags: list[str] = []
            row_pending_conversions: list[dict[str, Any]] = []
            row_pending_ledger: list[dict[str, Any]] = []
            row_pending_qc: list[dict[str, Any]] = []

            helper_unit_targets: dict[str, set[str]] = {}
            for hc in ordered_canon_cols:
                if hc.lower() in unit_helper_cols:
                    raw_u_str = canon_raw.get(hc, "")
                    if "\ufffd" in raw_u_str:
                        row_values[hc] = None
                        row_statuses[hc] = "invalid_fault"
                    else:
                        cu = canonicalize_unit(raw_u_str)
                        row_values[hc] = cu if cu else (None if not raw_u_str.strip() else raw_u_str.strip())
                        row_statuses[hc] = "missing_entry" if row_values[hc] is None else "valid"
                    row_decimals[hc] = None
                    row_unrounded[hc] = None
                    row_rounded_to_zero[hc] = False
                    row_exact_affine_zero[hc] = False
                    row_shifted_from_zero[hc] = False

            pk_parts_list: list[str] = []
            pk_invalid_reasons: dict[str, str] = {}
            pk_valid = True
            for kcol in active_key_cols:
                if kcol in alias_conflict_cols:
                    pk_valid = False
                    pk_invalid_reasons[kcol] = "intra_row_alias_conflict"
                    pk_parts_list.append("")
                    continue
                ok_k, k_norm, k_reason = _bind_single_typed_key_component(
                    canon_raw.get(kcol, ""),
                    kcol,
                    columns_spec,
                    spec,
                    global_extra_missing,
                    is_summary_row=is_summary_row,
                    is_explicit_null=canon_is_null.get(kcol, False),
                )
                if not ok_k:
                    pk_valid = False
                    pk_invalid_reasons[kcol] = k_reason or "invalid_pk"
                    pk_parts_list.append("")
                else:
                    pk_parts_list.append(k_norm)

            pk_tuple: tuple[str, ...] = tuple(pk_parts_list) if active_key_cols else (record_id,)
            prov_pk = _format_pk_display(pk_tuple) if (active_key_cols and pk_valid) else record_id

            target_cell_ledger = cell_ledger if assign_main_record_ids else row_pending_ledger
            target_conv_ledger = conversion_ledger if assign_main_record_ids else row_pending_conversions
            target_qc_list = qc_findings if assign_main_record_ids else row_pending_qc

            for cname in ordered_canon_cols:
                if cname.lower() in unit_helper_cols:
                    continue
                if cname not in tbl_col_sources and not assign_main_record_ids:
                    row_values[cname] = None
                    row_decimals[cname] = None
                    row_unrounded[cname] = None
                    row_statuses[cname] = "missing_entry"
                    row_rounded_to_zero[cname] = False
                    row_exact_affine_zero[cname] = False
                    row_shifted_from_zero[cname] = False
                    continue

                cspec = columns_spec.get(cname, {"name": cname, "type": "string"})
                if cspec.get("metric_by"):
                    selector = cspec["metric_by"]
                    label = str(canon_raw.get(selector) or "").strip()
                    selected_rule = cspec["metric_rules"].get(label)
                    if not selected_rule or selector in alias_conflict_cols:
                        _clear_cell_to_invalid(cname, row_values, row_decimals, row_unrounded, row_dispersions,
                            row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                            row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero, row_shifted_from_zero, row_censor_meta)
                        row_qc_flags.append(f"{cname}:unresolved_metric")
                        detail = f"Unknown or ambiguous {selector}={label!r}; no imputation or unit guess for {cname}."
                        target_qc_list.append(dict(record_id=record_id, table_id=tid,source_row=src_row,primary_key=prov_pk,
                            column=cname,rule_type="unresolved_metric",raw_value=canon_raw.get(cname),action="null_and_flag",detail=detail))
                        uncertainty_items.append(dict(issue_type="unresolved_metric",table_id=tid,source_row=src_row,column=cname,detail=detail))
                        continue
                    cspec = {**cspec, **selected_rule}
                ctype = str(cspec.get("type") or "string").lower()
                col_locale = str(cspec.get("number_locale") or number_locale)
                target_unit = canonicalize_unit(cspec.get("target_unit"))
                declared_source_unit = canonicalize_unit(cspec.get("source_unit") or cspec.get("default_source_unit"))
                col_unit_precedence = str(cspec.get("unit_source_precedence") or global_unit_precedence).lower()
                target_decimals = cspec.get("decimal_places")
                mw_val = cspec.get("mw_g_per_mol")
                mw_unit = cspec.get("mw_unit")
                ppm_basis = cspec.get("ppm_basis")
                col_censor_policy = str(cspec.get("censor_policy") or global_censor_policy)
                col_extra_missing = global_extra_missing | set(parse_list_tokens(cspec.get("missing_tokens")))
                col_allowed_vals = set(parse_list_tokens(cspec.get("allowed_values")))
                col_invalid_toks = set(parse_list_tokens(cspec.get("invalid_tokens")))
                col_nd_toks = set(parse_list_tokens(cspec.get("not_detected_tokens")))
                disable_neg_sent = parse_bool_token(cspec.get("disable_negative_sentinels"), False)
                raw_str = canon_raw.get(cname, "")
                is_sql_null = canon_is_null.get(cname, False)
                is_miss_k = canon_is_missing_key.get(cname, False)
                row_rounded_to_zero[cname] = False
                row_exact_affine_zero[cname] = False
                row_shifted_from_zero[cname] = False

                if cname in alias_conflict_cols:
                    _clear_cell_to_invalid(
                        cname, row_values, row_decimals, row_unrounded, row_dispersions,
                        row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                        row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                        row_shifted_from_zero, row_censor_meta,
                    )
                    row_qc_flags.append(f"{cname}:intra_row_alias_conflict")
                    target_qc_list.append(
                        {
                            "record_id": record_id,
                            "table_id": tid,
                            "source_row": src_row,
                            "primary_key": prov_pk,
                            "column": cname,
                            "rule_type": "intra_row_alias_conflict",
                            "raw_value": "; ".join(alias_conflict_cols[cname]),
                            "action": "set_null_and_flag_uncertainty",
                            "detail": f"Conflicting alias columns in same row for '{cname}': {alias_conflict_cols[cname]}",
                        }
                    )
                    uncertainty_items.append(
                        {
                            "issue_type": "intra_row_alias_conflict",
                            "table_id": tid,
                            "source_row": src_row,
                            "column": cname,
                            "detail": f"Conflicting alias values in row {src_row}: {alias_conflict_cols[cname]}",
                        }
                    )
                    continue

                u_col_name = cspec.get("unit_column")
                row_comp_unit: str | None = None
                if u_col_name and canon_raw.get(u_col_name, "").strip():
                    row_comp_unit = canon_raw[u_col_name].strip()

                is_num_declared = ctype in ("numeric", "float", "decimal", "number", "integer", "int")
                token_info = classify_cell_token(
                    raw_str,
                    is_explicit_null=is_sql_null,
                    is_missing_key=is_miss_k,
                    extra_missing_tokens=col_extra_missing,
                    is_identifier=(cname in active_key_cols),
                    allow_censor_tokens=(is_num_declared or parse_bool_token(cspec.get("censor_on_string"), False)),
                    disable_negative_sentinels=disable_neg_sent,
                    number_locale=col_locale,
                    allowed_values=col_allowed_vals,
                    extra_invalid_tokens=col_invalid_toks,
                    extra_nd_tokens=col_nd_toks,
                    numeric_codes=is_num_declared,
                )
                cat = token_info["category"]
                cell_faults = list(token_info.get("faults", []))

                if cname in active_key_cols:
                    k_idx = active_key_cols.index(cname)
                    k_val = pk_parts_list[k_idx]
                    pk_inv_reason = pk_invalid_reasons.get(cname)
                    if (cat in ("missing_entry", "invalid_fault") or pk_inv_reason or k_val == "") and not is_summary_row:
                        st_pk = (
                            "missing_entry"
                            if (pk_inv_reason == "missing_entry" or (cat == "missing_entry" and not pk_inv_reason))
                            else "invalid_fault"
                        )
                        row_values[cname] = None
                        row_decimals[cname] = None
                        row_unrounded[cname] = None
                        row_statuses[cname] = st_pk
                        issue_t = "missing_primary_key" if st_pk == "missing_entry" else "corrupted_or_invalid_primary_key"
                        target_qc_list.append(
                            {
                                "record_id": record_id,
                                "table_id": tid,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "rule_type": issue_t,
                                "raw_value": raw_str,
                                "action": "flagged_unkeyed_row",
                                "detail": f"Key column '{cname}' is {st_pk} ({raw_str!r}, reason={pk_inv_reason or cat}).",
                            }
                        )
                        uncertainty_items.append(
                            {
                                "issue_type": issue_t,
                                "table_id": tid,
                                "source_row": src_row,
                                "column": cname,
                                "raw_value": raw_str,
                                "detail": f"Row {src_row} in {tid} has {st_pk} key '{cname}' ({pk_inv_reason or cat}).",
                            }
                        )
                        if not is_sql_null and raw_str != "":
                            target_cell_ledger.append(
                                {
                                    "record_id": record_id,
                                    "table_id": tid,
                                    "source_file": spath,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "fault_category": issue_t,
                                    "faults_detected": cell_faults + ([pk_inv_reason] if pk_inv_reason else []),
                                    "action": "nullify_invalid_primary_key",
                                    "raw_value": raw_str,
                                    "cleaned_value": None,
                                    "rule_id": "typed_primary_key_guard",
                                }
                            )
                    elif is_summary_row and k_val == "":
                        row_values[cname] = None
                        row_decimals[cname] = None
                        row_unrounded[cname] = None
                        row_statuses[cname] = "missing_entry"
                        if not is_sql_null and not is_miss_k and raw_str != "":
                            target_cell_ledger.append(
                                {
                                    "record_id": record_id,
                                    "table_id": tid,
                                    "source_file": spath,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "fault_category": "missing_sentinel",
                                    "faults_detected": cell_faults,
                                    "action": "normalize_summary_row_blank_key",
                                    "raw_value": raw_str,
                                    "cleaned_value": None,
                                    "rule_id": "summary_row_key_blank",
                                }
                            )
                    else:
                        row_values[cname] = k_val
                        row_decimals[cname] = None
                        row_unrounded[cname] = None
                        row_statuses[cname] = "valid"
                        if k_val != raw_str:
                            target_cell_ledger.append(
                                {
                                    "record_id": record_id,
                                    "table_id": tid,
                                    "source_file": spath,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "fault_category": "pk_canonicalization",
                                    "faults_detected": cell_faults,
                                    "action": "canonicalize_key",
                                    "raw_value": raw_str,
                                    "cleaned_value": k_val,
                                    "rule_id": "pk_canonicalize_rule",
                                }
                            )
                    continue

                if cat == "missing_entry":
                    row_values[cname] = None
                    row_decimals[cname] = None
                    row_unrounded[cname] = None
                    row_statuses[cname] = "missing_entry"
                    if not is_sql_null and not is_miss_k and raw_str != "":
                        target_cell_ledger.append(
                            {
                                "record_id": record_id,
                                "table_id": tid,
                                "source_file": spath,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "fault_category": "missing_sentinel",
                                "faults_detected": cell_faults,
                                "action": "normalize_sentinel_to_null_no_imputation",
                                "raw_value": raw_str,
                                "cleaned_value": None,
                                "rule_id": "revision2_no_imputation_missing",
                            }
                        )
                    continue

                if cat == "not_detected":
                    cleaned_nd: Any = "ND" if col_censor_policy == "preserve_token" else None
                    row_values[cname] = cleaned_nd
                    row_decimals[cname] = None
                    row_unrounded[cname] = None
                    row_statuses[cname] = "not_detected"
                    row_censor_meta[cname] = {
                        "token": raw_str.strip() or "ND",
                        "operator": "ND",
                        "bound_status": "not_detected",
                        "bound": None,
                        "source_unit": declared_source_unit or target_unit,
                        "target_unit": target_unit,
                    }
                    target_cell_ledger.append(
                        {
                            "record_id": record_id,
                            "table_id": tid,
                            "source_file": spath,
                            "source_row": src_row,
                            "primary_key": prov_pk,
                            "column": cname,
                            "fault_category": "censored_not_detected",
                            "faults_detected": cell_faults,
                            "action": f"mark_not_detected({col_censor_policy})",
                            "raw_value": raw_str,
                            "cleaned_value": cleaned_nd,
                            "dictionary_lod": cspec.get("lod"),
                            "rule_id": "sentinel_nd_distinct_from_zero",
                        }
                    )
                    continue

                if token_info.get("subkind") == "uncached_xlsx_formula":
                    _clear_cell_to_invalid(
                        cname, row_values, row_decimals, row_unrounded, row_dispersions,
                        row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                        row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                        row_shifted_from_zero, row_censor_meta,
                    )
                    f_expr = token_info.get("raw_token", "")
                    row_qc_flags.append(f"{cname}:uncached_xlsx_formula")
                    target_qc_list.append(
                        {
                            "record_id": record_id,
                            "table_id": tid,
                            "source_row": src_row,
                            "primary_key": prov_pk,
                            "column": cname,
                            "rule_type": "uncached_xlsx_formula",
                            "raw_value": f_expr,
                            "action": "set_null_and_flag_uncertainty",
                            "detail": f"Spreadsheet cell contains uncached formula '{f_expr}' with no cached value; kept distinct from blank.",
                        }
                    )
                    uncertainty_items.append(
                        {
                            "issue_type": "uncached_xlsx_formula",
                            "table_id": tid,
                            "source_row": src_row,
                            "column": cname,
                            "formula": f_expr,
                            "detail": f"Uncached XLSX formula '{f_expr}' cannot be evaluated safely without Excel engine.",
                        }
                    )
                    target_cell_ledger.append(
                        {
                            "record_id": record_id,
                            "table_id": tid,
                            "source_file": spath,
                            "source_row": src_row,
                            "primary_key": prov_pk,
                            "column": cname,
                            "fault_category": "uncached_xlsx_formula",
                            "faults_detected": ["uncached_xlsx_formula"],
                            "action": "nullify_uncached_formula_not_blank",
                            "raw_value": raw_str,
                            "cleaned_value": None,
                            "rule_id": "xlsx_formula_cache_guard",
                        }
                    )
                    continue

                if token_info.get("ambiguous_comma") and col_locale == "auto" and tbl_col_has_eu_comma.get((tid, cname), False):
                    _clear_cell_to_invalid(
                        cname, row_values, row_decimals, row_unrounded, row_dispersions,
                        row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                        row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                        row_shifted_from_zero, row_censor_meta,
                    )
                    row_qc_flags.append(f"{cname}:ambiguous_comma_separator")
                    target_qc_list.append(
                        {
                            "record_id": record_id,
                            "table_id": tid,
                            "source_row": src_row,
                            "primary_key": prov_pk,
                            "column": cname,
                            "rule_type": "ambiguous_numeric_punctuation",
                            "raw_value": raw_str,
                            "action": "set_null_and_flag_uncertainty",
                            "detail": f"Ambiguous comma in '{raw_str}' inside table '{tid}' mixing EU decimal commas without declared number_locale.",
                        }
                    )
                    uncertainty_items.append(
                        {
                            "issue_type": "ambiguous_numeric_punctuation",
                            "table_id": tid,
                            "source_row": src_row,
                            "column": cname,
                            "raw_value": raw_str,
                            "detail": f"Cannot disambiguate thousand vs decimal comma in '{raw_str}'.",
                        }
                    )
                    continue

                if is_num_declared and cat not in ("valid_numeric", "true_zero", "not_detected", "below_detection_limit", "above_quantification_limit") and custom_units:
                    raw_clean_c = SPECIAL_SPACES_RE.sub(" ", INVISIBLE_CHARS_RE.sub("", repair_mojibake_string(raw_str)[0])).translate(
                        FULLWIDTH_TRANSLATION
                    ).strip()
                    for cc_r in custom_units:
                        cc_from = str(cc_r.get("from") or cc_r.get("from_unit") or "").strip()
                        if cc_from and len(raw_clean_c) > len(cc_from) and raw_clean_c.lower().endswith(cc_from.lower()):
                            num_prefix = raw_clean_c[: len(raw_clean_c) - len(cc_from)].strip()
                            if num_prefix:
                                p_cust = parse_locale_numeric_literal(num_prefix, number_locale=col_locale)
                                if p_cust["ok"]:
                                    cn_s = p_cust["normalized"]
                                    is_z_c = bool(re.match(r"^[+-]?0+(?:\.0+)?(?:[eE][+-]?\d+)?$", cn_s))
                                    cat = "true_zero" if is_z_c else "valid_numeric"
                                    token_info = {
                                        "category": cat,
                                        "subkind": "custom_embedded_unit_number",
                                        "primary_str": cn_s,
                                        "ambiguous_comma": p_cust["ambiguous_comma"],
                                        "has_eu_decimal_comma": p_cust["has_eu_decimal_comma"],
                                        "unit": cc_from,
                                        "faults": cell_faults + p_cust["faults"] + ["embedded_unit_in_numeric_cell"],
                                    }
                                    cell_faults = list(token_info["faults"])
                                    break

                # Resolve immutable `actual_source_unit` (NEVER overwriting inline `μg/mL` with helper `mg/L`!)
                inline_u_canon = canonicalize_unit(token_info.get("unit"))
                comp_u_canon = canonicalize_unit(row_comp_unit)
                hdr_u_canon = canonicalize_unit(canon_header_unit.get(cname))
                if row_comp_unit and ("\ufffd" in row_comp_unit) and is_num_declared:
                    _clear_cell_to_invalid(
                        cname, row_values, row_decimals, row_unrounded, row_dispersions,
                        row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                        row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                        row_shifted_from_zero, row_censor_meta,
                    )
                    row_qc_flags.append(f"{cname}:corrupted_companion_unit")
                    target_qc_list.append(
                        {
                            "record_id": record_id,
                            "table_id": tid,
                            "source_row": src_row,
                            "primary_key": prov_pk,
                            "column": cname,
                            "rule_type": "incompatible_or_unknown_unit",
                            "raw_value": raw_str,
                            "raw_unit": row_comp_unit,
                            "action": "set_null_and_flag_uncertainty",
                            "detail": f"Companion unit column '{u_col_name}' contains corrupted encoding '{row_comp_unit}'.",
                        }
                    )
                    uncertainty_items.append(
                        {
                            "issue_type": "incompatible_or_unknown_unit",
                            "table_id": tid,
                            "source_row": src_row,
                            "column": cname,
                            "raw_value": raw_str,
                            "detail": f"Corrupted unit '{row_comp_unit}' in helper column '{u_col_name}'.",
                        }
                    )
                    continue

                actual_source_unit: str | None = None
                if inline_u_canon and comp_u_canon and inline_u_canon != comp_u_canon:
                    if col_unit_precedence in ("inline", "inline_first", "inline_override"):
                        actual_source_unit = inline_u_canon
                        row_qc_flags.append(f"{cname}:unit_precedence_inline({inline_u_canon})")
                    elif col_unit_precedence in ("unit_column", "helper", "unit_column_first", "helper_override"):
                        actual_source_unit = comp_u_canon
                        row_qc_flags.append(f"{cname}:unit_precedence_unit_column({comp_u_canon})")
                    elif are_units_dimensionally_equivalent_1to1(inline_u_canon, comp_u_canon):
                        # Preserve the immutable inline source annotation (`μg/mL`) so provenance & calibration rules stay exact!
                        actual_source_unit = inline_u_canon
                    else:
                        _clear_cell_to_invalid(
                            cname, row_values, row_decimals, row_unrounded, row_dispersions,
                            row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                            row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                            row_shifted_from_zero, row_censor_meta,
                        )
                        row_qc_flags.append(f"{cname}:conflicting_unit_sources({inline_u_canon}!={comp_u_canon})")
                        target_qc_list.append(
                            {
                                "record_id": record_id,
                                "table_id": tid,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "rule_type": "conflicting_unit_annotations",
                                "raw_value": raw_str,
                                "action": "set_null_and_flag_uncertainty",
                                "detail": f"Non-equivalent inline unit '{inline_u_canon}' conflicts with companion unit column '{comp_u_canon}'.",
                            }
                        )
                        uncertainty_items.append(
                            {
                                "issue_type": "conflicting_unit_annotations",
                                "table_id": tid,
                                "source_row": src_row,
                                "column": cname,
                                "raw_value": raw_str,
                                "detail": f"Inline unit '{inline_u_canon}' != unit column '{comp_u_canon}'.",
                            }
                        )
                        continue
                elif col_unit_precedence in ("unit_column", "helper", "unit_column_first", "helper_override"):
                    actual_source_unit = comp_u_canon or inline_u_canon or hdr_u_canon or declared_source_unit or target_unit
                else:
                    actual_source_unit = inline_u_canon or comp_u_canon or hdr_u_canon or declared_source_unit or target_unit

                if cspec.get("metric_by") and not (inline_u_canon or comp_u_canon or hdr_u_canon or declared_source_unit):
                    # A target is not evidence of source units. Preserve dictionary-defined symbolic limits.
                    if not (token_info.get("symbolic_kind") and cspec.get(token_info["symbolic_kind"]) is not None):
                        _clear_cell_to_invalid(cname, row_values, row_decimals, row_unrounded, row_dispersions,
                            row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                            row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero, row_shifted_from_zero, row_censor_meta)
                        row_qc_flags.append(f"{cname}:missing_metric_source_unit")
                        detail = f"No source unit for {selector}={label!r} in {cname}; review dictionary."
                        target_qc_list.append(dict(record_id=record_id,table_id=tid,source_row=src_row,primary_key=prov_pk,
                            column=cname,rule_type="missing_metric_source_unit",raw_value=raw_str,action="null_and_flag",detail=detail))
                        uncertainty_items.append(dict(issue_type="missing_metric_source_unit",table_id=tid,source_row=src_row,column=cname,detail=detail))
                        continue
                row_effective_raw_units[cname] = actual_source_unit

                has_same_unit_custom_rule = bool(
                    target_unit
                    and actual_source_unit == target_unit
                    and any(
                        canonicalize_unit(str(cu.get("from") or cu.get("from_unit") or "")) == actual_source_unit
                        and canonicalize_unit(str(cu.get("to") or cu.get("to_unit") or "")) == target_unit
                        and (
                            not (cu.get("column") or cu.get("metric") or cu.get("field"))
                            or str(cu.get("column") or cu.get("metric") or cu.get("field")).strip().lower() == cname.lower()
                        )
                        for cu in custom_units
                    )
                )

                if cat in ("below_detection_limit", "above_quantification_limit"):
                    op = str(token_info.get("operator") or ("<" if cat == "below_detection_limit" else ">"))
                    bound_s = token_info.get("bound")
                    sym_kind = str(token_info.get("symbolic_kind") or "")
                    censor_raw_unit = actual_source_unit
                    resolved_from_dict_limit = False

                    if bound_s is None and sym_kind in ("lod", "loq", "uloq") and cspec.get(sym_kind) is not None:
                        bound_s = str(cspec[sym_kind])
                        censor_raw_unit = (
                            canonicalize_unit(cspec.get(f"{sym_kind}_unit"))
                            or declared_source_unit
                            or target_unit
                            or actual_source_unit
                        )
                        resolved_from_dict_limit = True

                    conv_bound_str: str | None = None
                    conv_bound_unrounded: Decimal | None = None

                    if bound_s is not None:
                        cand_check_u = inline_u_canon or comp_u_canon
                        if target_unit is None and cand_check_u and cand_check_u not in known_units_vocab:
                            _clear_cell_to_invalid(
                                cname, row_values, row_decimals, row_unrounded, row_dispersions,
                                row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                                row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                                row_shifted_from_zero, row_censor_meta,
                            )
                            target_qc_list.append(
                                {
                                    "record_id": record_id,
                                    "table_id": tid,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "rule_type": "incompatible_or_unknown_unit",
                                    "raw_value": raw_str,
                                    "action": "set_null_and_flag_uncertainty",
                                    "detail": f"Unknown unit '{cand_check_u}' on censor bound '{raw_str}'.",
                                }
                            )
                            uncertainty_items.append(
                                {
                                    "issue_type": "incompatible_or_unknown_unit",
                                    "table_id": tid,
                                    "source_row": src_row,
                                    "column": cname,
                                    "raw_value": raw_str,
                                    "detail": f"Unknown unit '{cand_check_u}' on censor bound '{raw_str}'.",
                                }
                            )
                            continue

                        b_dec = Decimal(bound_s)
                        prec = analyze_numeric_precision(bound_s)
                        scale_b = Decimal("1")
                        offset_b = Decimal("0")
                        needs_b_conv = bool(
                            target_unit
                            and censor_raw_unit
                            and (censor_raw_unit != target_unit or has_same_unit_custom_rule)
                        )
                        cres_b: dict[str, Any] = {}
                        if needs_b_conv and target_unit and censor_raw_unit:
                            cres_b = convert_unit_decimal(
                                b_dec,
                                censor_raw_unit,
                                target_unit,
                                mw_g_per_mol=mw_val,
                                mw_unit=mw_unit,
                                ppm_basis=ppm_basis,
                                allow_aqueous_ppm=allow_aq_ppm,
                                custom_conversions=custom_units,
                                column_name=cname,
                            )
                            if not cres_b["ok"]:
                                _clear_cell_to_invalid(
                                    cname, row_values, row_decimals, row_unrounded, row_dispersions,
                                    row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                                    row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                                    row_shifted_from_zero, row_censor_meta,
                                )
                                row_qc_flags.append(f"{cname}:censor_unit_incompatible({censor_raw_unit}->{target_unit})")
                                target_qc_list.append(
                                    {
                                        "record_id": record_id,
                                        "table_id": tid,
                                        "source_row": src_row,
                                        "primary_key": prov_pk,
                                        "column": cname,
                                        "rule_type": "incompatible_or_unknown_unit",
                                        "raw_value": raw_str,
                                        "raw_unit": censor_raw_unit,
                                        "target_unit": target_unit,
                                        "action": "set_null_and_flag_uncertainty",
                                        "detail": cres_b["error"],
                                    }
                                )
                                uncertainty_items.append(
                                    {
                                        "issue_type": "incompatible_or_unknown_unit",
                                        "table_id": tid,
                                        "source_row": src_row,
                                        "primary_key": prov_pk,
                                        "column": cname,
                                        "raw_value": raw_str,
                                        "detail": cres_b["error"],
                                    }
                                )
                                target_cell_ledger.append(
                                    {
                                        "record_id": record_id,
                                        "table_id": tid,
                                        "source_file": spath,
                                        "source_row": src_row,
                                        "primary_key": prov_pk,
                                        "column": cname,
                                        "fault_category": "censor_unit_incompatibility",
                                        "faults_detected": cell_faults,
                                        "action": "nullify_incompatible_censor_unit",
                                        "raw_value": raw_str,
                                        "cleaned_value": None,
                                        "rule_id": "censor_unit_safety_guard",
                                    }
                                )
                                continue
                            b_dec = cres_b["value"]
                            scale_b = cres_b["scale"]
                            offset_b = cres_b["offset"]
                            if scale_b < 0:
                                op = _reverse_censor_op(op)
                                cat = "above_quantification_limit" if op in (">", ">=") else "below_detection_limit"

                        conv_bound_unrounded = b_dec
                        conv_bound_str = format_cleaned_decimal(
                            b_dec,
                            target_decimals=target_decimals,
                            preserved_decimals=prec["decimal_places"],
                            preserved_sig_figs=prec["sig_figs"],
                            scale_applied=scale_b,
                            offset_applied=offset_b,
                        )
                        if needs_b_conv and target_unit and censor_raw_unit and not resolved_from_dict_limit:
                            conv_seq += 1
                            target_conv_ledger.append(
                                {
                                    "conversion_id": f"conv_{conv_seq:05d}",
                                    "record_id": record_id,
                                    "table_id": tid,
                                    "source_file": spath,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "event_type": cres_b["event_type"],
                                    "target_kind": "censor_bound",
                                    "raw_value": raw_str,
                                    "raw_unit": censor_raw_unit,
                                    "companion_unit_annotation": comp_u_canon,
                                    "unrounded_cleaned_value": f"{op}{b_dec:f}",
                                    "cleaned_value": f"{op}{conv_bound_str}",
                                    "rounding_applied": Decimal(conv_bound_str) != b_dec,
                                    "target_unit": target_unit,
                                    "scale_factor": str(scale_b),
                                    "offset": str(offset_b),
                                    "scale_rational": cres_b.get("scale_rational", str(scale_b)),
                                    "offset_rational": cres_b.get("offset_rational", str(offset_b)),
                                    "working_precision": WORKING_DECIMAL_PREC,
                                    "rule_id": cres_b["rule_id"],
                                    "reversible_formula": cres_b["reversible_formula"],
                                }
                            )
                        if u_col_name and target_unit:
                            helper_unit_targets.setdefault(u_col_name, set()).add(target_unit)

                    raw_sym = str(token_info.get("raw_token") or f"{op}{'LOD' if cat == 'below_detection_limit' else 'ULOQ'}")
                    bound_status = (
                        "resolved_from_dictionary"
                        if (conv_bound_str is not None and resolved_from_dict_limit)
                        else ("resolved_numeric" if conv_bound_str is not None else "unresolved_symbolic")
                    )
                    cleaned_censor: Any = (
                        (f"{op}{conv_bound_str}" if conv_bound_str is not None else raw_sym)
                        if col_censor_policy == "preserve_token"
                        else None
                    )
                    row_values[cname] = cleaned_censor
                    row_decimals[cname] = None
                    row_unrounded[cname] = None
                    row_statuses[cname] = cat
                    row_censor_ops[cname] = op
                    row_censor_limits[cname] = conv_bound_str
                    row_unrounded_limits[cname] = conv_bound_unrounded
                    row_censor_syms[cname] = sym_kind or raw_sym.lower()
                    row_censor_meta[cname] = {
                        "token": raw_sym,
                        "symbolic_kind": sym_kind or None,
                        "operator": op,
                        "bound_status": bound_status,
                        "bound": conv_bound_str,
                        "source_unit": censor_raw_unit,
                        "target_unit": target_unit,
                    }
                    target_cell_ledger.append(
                        {
                            "record_id": record_id,
                            "table_id": tid,
                            "source_file": spath,
                            "source_row": src_row,
                            "primary_key": prov_pk,
                            "column": cname,
                            "fault_category": cat,
                            "faults_detected": cell_faults,
                            "action": f"preserve_censor_bound_no_imputation({col_censor_policy})",
                            "raw_value": raw_str,
                            "cleaned_value": cleaned_censor,
                            "censor_token": raw_sym,
                            "censor_operator": op,
                            "censor_bound_status": bound_status,
                            "censor_bound_in_target_unit": conv_bound_str,
                            "source_unit": censor_raw_unit,
                            "target_unit": target_unit,
                            "dictionary_lod": cspec.get("lod"),
                            "dictionary_loq": cspec.get("loq"),
                            "dictionary_uloq": cspec.get("uloq"),
                            "rule_id": "sentinel_lod_loq_rule",
                        }
                    )
                    continue

                if ctype in ("numeric", "float", "decimal", "number", "integer", "int"):
                    if cat not in ("valid_numeric", "true_zero"):
                        _clear_cell_to_invalid(
                            cname, row_values, row_decimals, row_unrounded, row_dispersions,
                            row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                            row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                            row_shifted_from_zero, row_censor_meta,
                        )
                        row_qc_flags.append(f"{cname}:invalid_numeric_token")
                        target_qc_list.append(
                            {
                                "record_id": record_id,
                                "table_id": tid,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "rule_type": "invalid_numeric_transcription",
                                "raw_value": raw_str,
                                "action": "set_null_and_flag_no_imputation",
                                "detail": f"Unparseable token '{raw_str}' in numeric column '{cname}'.",
                            }
                        )
                        uncertainty_items.append(
                            {
                                "issue_type": "invalid_numeric_transcription",
                                "table_id": tid,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "raw_value": raw_str,
                                "detail": f"Cannot parse '{raw_str}' as number; set to null without imputation.",
                            }
                        )
                        target_cell_ledger.append(
                            {
                                "record_id": record_id,
                                "table_id": tid,
                                "source_file": spath,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "fault_category": "invalid_numeric_fault",
                                "faults_detected": cell_faults,
                                "action": "nullify_invalid_no_imputation",
                                "raw_value": raw_str,
                                "cleaned_value": None,
                                "rule_id": "invalid_numeric_no_guess",
                            }
                        )
                        continue

                    if target_unit is None and (token_info.get("unit") or comp_u_canon):
                        cand_u_check = inline_u_canon or comp_u_canon
                        if cand_u_check and cand_u_check not in known_units_vocab:
                            _clear_cell_to_invalid(
                                cname, row_values, row_decimals, row_unrounded, row_dispersions,
                                row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                                row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                                row_shifted_from_zero, row_censor_meta,
                            )
                            bad_u_lbl = token_info.get("unit") or row_comp_unit
                            row_qc_flags.append(f"{cname}:unrecognized_unit_suffix({bad_u_lbl})")
                            target_qc_list.append(
                                {
                                    "record_id": record_id,
                                    "table_id": tid,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "rule_type": "invalid_numeric_transcription",
                                    "raw_value": raw_str,
                                    "action": "set_null_and_flag_no_imputation",
                                    "detail": f"Unrecognized unit token '{bad_u_lbl}' for numeric cell '{raw_str}'.",
                                }
                            )
                            uncertainty_items.append(
                                {
                                    "issue_type": "unrecognized_unit_or_corrupted_numeric",
                                    "table_id": tid,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "raw_value": raw_str,
                                    "detail": f"Unrecognized unit '{bad_u_lbl}' on numeric value; set to null.",
                                }
                            )
                            continue
                        obs_u_set = col_units_observed.get(cname, set())
                        # Check if observed units are genuinely non-equivalent without a declared target_unit
                        u_list = sorted(obs_u_set)
                        has_non_equiv_mix = len(u_list) > 1 and any(
                            not are_units_dimensionally_equivalent_1to1(u_list[0], u_other) for u_other in u_list[1:]
                        )
                        if len(u_list) > 1 and (has_non_equiv_mix or len(u_list) > 1):
                            _clear_cell_to_invalid(
                                cname, row_values, row_decimals, row_unrounded, row_dispersions,
                                row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                                row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                                row_shifted_from_zero, row_censor_meta,
                            )
                            row_qc_flags.append(f"{cname}:mixed_units_without_target_unit")
                            target_qc_list.append(
                                {
                                    "record_id": record_id,
                                    "table_id": tid,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "rule_type": "mixed_units_without_target_unit",
                                    "raw_value": raw_str,
                                    "action": "set_null_and_flag_uncertainty",
                                    "detail": f"Column '{cname}' mixes units {u_list} without a declared target_unit.",
                                }
                            )
                            uncertainty_items.append(
                                {
                                    "issue_type": "mixed_units_without_target_unit",
                                    "table_id": tid,
                                    "source_row": src_row,
                                    "column": cname,
                                    "raw_value": raw_str,
                                    "detail": f"Declare target_unit for '{cname}' to harmonize mixed units {u_list}.",
                                }
                            )
                            continue

                    orig_literal_str = str(token_info["primary_str"])
                    orig_literal_dec = Decimal(orig_literal_str)
                    orig_source_is_zero = (orig_literal_dec == 0)
                    raw_source_prec = analyze_numeric_precision(orig_literal_str)

                    p_str = orig_literal_str
                    repaired_to_zero_by_float_fix = False
                    if repair_floats:
                        p_str, ieee_fixed = repair_ieee754_float_noise(p_str)
                        if ieee_fixed:
                            cell_faults.append("ieee754_float_export_artifact")
                            if (not orig_source_is_zero) and Decimal(p_str) == 0:
                                repaired_to_zero_by_float_fix = True

                    prec = analyze_numeric_precision(p_str)
                    val_dec = Decimal(p_str)
                    disp_str = token_info.get("dispersion_str")
                    disp_dec = Decimal(disp_str) if disp_str is not None else None

                    scale_used = Decimal("1")
                    offset_used = Decimal("0")
                    scale_rat_used = "1"
                    offset_rat_used = "0"
                    conv_event_type = "unit_identity"
                    conv_rule_id = ""
                    conv_rev_formula = ""
                    needs_num_conv = bool(
                        target_unit
                        and actual_source_unit
                        and (actual_source_unit != target_unit or has_same_unit_custom_rule)
                    )

                    if needs_num_conv and target_unit and actual_source_unit:
                        cres = convert_unit_decimal(
                            val_dec,
                            actual_source_unit,
                            target_unit,
                            mw_g_per_mol=mw_val,
                            mw_unit=mw_unit,
                            ppm_basis=ppm_basis,
                            allow_aqueous_ppm=allow_aq_ppm,
                            custom_conversions=custom_units,
                            column_name=cname,
                        )
                        if not cres["ok"]:
                            _clear_cell_to_invalid(
                                cname, row_values, row_decimals, row_unrounded, row_dispersions,
                                row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                                row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                                row_shifted_from_zero, row_censor_meta,
                            )
                            row_qc_flags.append(f"{cname}:unit_incompatible({actual_source_unit}->{target_unit})")
                            target_qc_list.append(
                                {
                                    "record_id": record_id,
                                    "table_id": tid,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "rule_type": "incompatible_or_unknown_unit",
                                    "raw_value": raw_str,
                                    "raw_unit": actual_source_unit,
                                    "target_unit": target_unit,
                                    "action": "set_null_and_flag_uncertainty",
                                    "detail": cres["error"],
                                }
                            )
                            uncertainty_items.append(
                                {
                                    "issue_type": "incompatible_or_unknown_unit",
                                    "table_id": tid,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "raw_value": raw_str,
                                    "raw_unit": actual_source_unit,
                                    "target_unit": target_unit,
                                    "detail": cres["error"],
                                }
                            )
                            target_cell_ledger.append(
                                {
                                    "record_id": record_id,
                                    "table_id": tid,
                                    "source_file": spath,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "fault_category": "unit_incompatibility",
                                    "faults_detected": cell_faults,
                                    "action": "nullify_incompatible_unit",
                                    "raw_value": raw_str,
                                    "cleaned_value": None,
                                    "rule_id": "unit_safety_guard",
                                }
                            )
                            continue

                        val_dec = cres["value"]
                        scale_used = cres["scale"]
                        offset_used = cres["offset"]
                        scale_rat_used = cres.get("scale_rational", str(scale_used))
                        offset_rat_used = cres.get("offset_rational", str(offset_used))
                        conv_event_type = cres["event_type"]
                        conv_rule_id = cres["rule_id"]
                        conv_rev_formula = cres["reversible_formula"]
                        if disp_dec is not None:
                            disp_dec = disp_dec * scale_used.copy_abs()

                    if ctype in ("integer", "int") and val_dec != val_dec.to_integral_value():
                        _clear_cell_to_invalid(
                            cname, row_values, row_decimals, row_unrounded, row_dispersions,
                            row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                            row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                            row_shifted_from_zero, row_censor_meta,
                        )
                        row_qc_flags.append(f"{cname}:non_integer_value({val_dec:f})")
                        target_qc_list.append(
                            {
                                "record_id": record_id,
                                "table_id": tid,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "rule_type": "integer_domain_violation",
                                "raw_value": raw_str,
                                "action": "set_null_and_flag_no_imputation",
                                "detail": f"Fractional value {val_dec:f} in integer column '{cname}'.",
                            }
                        )
                        uncertainty_items.append(
                            {
                                "issue_type": "integer_domain_violation",
                                "table_id": tid,
                                "source_row": src_row,
                                "column": cname,
                                "raw_value": raw_str,
                                "detail": f"Fractional value {val_dec:f} in integer column '{cname}'; set to null.",
                            }
                        )
                        continue

                    eff_decimals = 0 if ctype in ("integer", "int") else target_decimals
                    formatted_val = format_cleaned_decimal(
                        val_dec,
                        target_decimals=eff_decimals,
                        preserved_decimals=prec["decimal_places"],
                        preserved_sig_figs=prec["sig_figs"],
                        scale_applied=scale_used,
                        offset_applied=offset_used,
                    )
                    formatted_dec = Decimal(formatted_val)
                    if disp_dec is not None and disp_str is not None:
                        d_prec = analyze_numeric_precision(disp_str)
                        row_unrounded_disp[cname] = disp_dec
                        row_dispersions[cname] = format_cleaned_decimal(
                            disp_dec,
                            target_decimals=eff_decimals,
                            preserved_decimals=d_prec["decimal_places"],
                            preserved_sig_figs=d_prec["sig_figs"],
                            scale_applied=scale_used,
                            offset_applied=Decimal("0"),
                        )

                    # Compute source reporting step in target unit for subtotal rounding tolerance & duplicate ranking!
                    row_source_sig_figs[cname] = raw_source_prec["sig_figs"]
                    src_step = (Decimal(10) ** (-raw_source_prec["decimal_places"])) * scale_used.copy_abs()
                    src_step_norm = src_step.normalize()
                    src_step_exp = src_step_norm.as_tuple().exponent
                    row_source_dec_places[cname] = max(0, -int(src_step_exp)) if isinstance(src_step_exp, int) else raw_source_prec["decimal_places"]

                    if needs_num_conv and target_unit and actual_source_unit:
                        conv_seq += 1
                        target_conv_ledger.append(
                            {
                                "conversion_id": f"conv_{conv_seq:05d}",
                                "record_id": record_id,
                                "table_id": tid,
                                "source_file": spath,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "event_type": conv_event_type,
                                "target_kind": "summary_row_metric" if is_summary_row else "detail_metric",
                                "raw_value": raw_str,
                                "raw_unit": actual_source_unit,
                                "companion_unit_annotation": comp_u_canon,
                                "unrounded_cleaned_value": f"{val_dec:f}",
                                "cleaned_value": formatted_val,
                                "rounding_applied": formatted_dec != val_dec,
                                "cleaned_dispersion": row_dispersions.get(cname),
                                "target_unit": target_unit,
                                "scale_factor": str(scale_used),
                                "offset": str(offset_used),
                                "scale_rational": scale_rat_used,
                                "offset_rational": offset_rat_used,
                                "working_precision": WORKING_DECIMAL_PREC,
                                "output_decimal_places": eff_decimals,
                                "sig_figs_preserved": raw_source_prec["sig_figs"],
                                "rule_id": conv_rule_id,
                                "reversible_formula": conv_rev_formula,
                            }
                        )

                    min_b = cspec.get("min_value")
                    max_b = cspec.get("max_value")
                    min_inc = parse_bool_token(cspec.get("min_inclusive"), True)
                    max_inc = parse_bool_token(cspec.get("max_inclusive"), True)
                    col_qc_policy = str(cspec.get("qc_violation_policy") or default_qc_policy)
                    bound_violated: str | None = None
                    if min_b is not None:
                        min_d = Decimal(str(min_b))
                        if (val_dec < min_d) if min_inc else (val_dec <= min_d):
                            op_s = "<" if min_inc else "<="
                            bound_violated = f"value {val_dec:f} {op_s} min_value {min_b}"
                    if bound_violated is None and max_b is not None:
                        max_d = Decimal(str(max_b))
                        if (val_dec > max_d) if max_inc else (val_dec >= max_d):
                            op_s = ">" if max_inc else ">="
                            bound_violated = f"value {val_dec:f} {op_s} max_value {max_b}"

                    row_exclude_flag = False
                    if bound_violated:
                        target_qc_list.append(
                            {
                                "record_id": record_id,
                                "table_id": tid,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "rule_type": "physical_or_dictionary_bound",
                                "raw_value": raw_str,
                                "evaluated_unrounded_value": f"{val_dec:f}",
                                "formatted_value": formatted_val,
                                "unit": target_unit,
                                "action": col_qc_policy,
                                "detail": bound_violated,
                            }
                        )
                        row_qc_flags.append(f"{cname}:bound_violation({col_qc_policy})")
                        if col_qc_policy == "nullify_invalid":
                            _clear_cell_to_invalid(
                                cname, row_values, row_decimals, row_unrounded, row_dispersions,
                                row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                                row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                                row_shifted_from_zero, row_censor_meta,
                            )
                            target_cell_ledger.append(
                                {
                                    "record_id": record_id,
                                    "table_id": tid,
                                    "source_file": spath,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "fault_category": "out_of_physical_bounds",
                                    "faults_detected": cell_faults + [bound_violated],
                                    "action": "nullify_invalid_per_qc_rule",
                                    "raw_value": raw_str,
                                    "cleaned_value": None,
                                    "rule_id": f"bound_check:{cname}",
                                }
                            )
                            continue
                        if col_qc_policy == "exclude_row":
                            row_exclude_flag = True

                    if u_col_name and target_unit:
                        helper_unit_targets.setdefault(u_col_name, set()).add(target_unit)

                    # Strict 4-way zero classification anchored to ORIGINAL parsed literal before float repair!
                    unrounded_target_zero = (val_dec == 0)
                    formatted_zero = (formatted_dec == 0)
                    is_exact_source_zero = orig_source_is_zero and unrounded_target_zero
                    is_shifted_from_source_zero = orig_source_is_zero and (not unrounded_target_zero)
                    is_exact_affine_zero = (not orig_source_is_zero) and unrounded_target_zero and (not repaired_to_zero_by_float_fix)
                    is_rounded_or_repaired_zero = (not orig_source_is_zero) and formatted_zero and (not is_exact_affine_zero)

                    row_values[cname] = formatted_val
                    row_decimals[cname] = formatted_dec
                    row_unrounded[cname] = val_dec
                    row_statuses[cname] = "true_zero" if is_exact_source_zero else "valid"
                    row_exact_affine_zero[cname] = is_exact_affine_zero
                    row_rounded_to_zero[cname] = is_rounded_or_repaired_zero
                    row_shifted_from_zero[cname] = is_shifted_from_source_zero
                    if row_exclude_flag:
                        row_qc_flags.append("__exclude_row_per_qc__")

                    if formatted_val != raw_str or cell_faults or (formatted_dec != val_dec):
                        target_cell_ledger.append(
                            {
                                "record_id": record_id,
                                "table_id": tid,
                                "source_file": spath,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "fault_category": "unit_or_numeric_normalization",
                                "faults_detected": cell_faults,
                                "action": "normalize_numeric_decimal",
                                "raw_value": raw_str,
                                "source_unit": actual_source_unit,
                                "unrounded_cleaned_value": f"{val_dec:f}",
                                "cleaned_value": formatted_val,
                                "rounding_applied": formatted_dec != val_dec,
                                "cleaned_dispersion": row_dispersions.get(cname),
                                "target_unit": target_unit,
                                "rule_id": f"numeric_clean:{cname}",
                            }
                        )
                    continue

                if ctype in ("date", "datetime", "timestamp"):
                    dres = normalize_date_or_timestamp(
                        raw_str,
                        date_order_preference=spec.get("date_order_preference"),
                        target_tz=str(spec.get("target_timezone") or "UTC"),
                    )
                    if dres["ok"]:
                        row_values[cname] = dres["iso"]
                        row_decimals[cname] = None
                        row_unrounded[cname] = None
                        row_statuses[cname] = "valid"
                        if dres["iso"] != raw_str:
                            target_cell_ledger.append(
                                {
                                    "record_id": record_id,
                                    "table_id": tid,
                                    "source_file": spath,
                                    "source_row": src_row,
                                    "primary_key": prov_pk,
                                    "column": cname,
                                    "fault_category": "date_iso8601_normalization",
                                    "faults_detected": cell_faults,
                                    "action": "normalize_iso8601",
                                    "raw_value": raw_str,
                                    "cleaned_value": dres["iso"],
                                    "rule_id": "iso8601_date_rule",
                                }
                            )
                    else:
                        _clear_cell_to_invalid(
                            cname, row_values, row_decimals, row_unrounded, row_dispersions,
                            row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                            row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                            row_shifted_from_zero, row_censor_meta,
                        )
                        row_qc_flags.append(f"{cname}:{dres['reason']}")
                        target_qc_list.append(
                            {
                                "record_id": record_id,
                                "table_id": tid,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "rule_type": "date_parse_or_ambiguity",
                                "raw_value": raw_str,
                                "action": "set_null_and_flag_uncertainty",
                                "detail": dres["reason"],
                            }
                        )
                        uncertainty_items.append(
                            {
                                "issue_type": "ambiguous_or_invalid_date",
                                "table_id": tid,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "raw_value": raw_str,
                                "detail": dres["reason"],
                            }
                        )
                        target_cell_ledger.append(
                            {
                                "record_id": record_id,
                                "table_id": tid,
                                "source_file": spath,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "fault_category": "ambiguous_or_invalid_date",
                                "faults_detected": cell_faults,
                                "action": "nullify_ambiguous_date",
                                "raw_value": raw_str,
                                "cleaned_value": None,
                                "rule_id": "date_ambiguity_guard",
                            }
                        )
                    continue

                if cat == "invalid_fault":
                    _clear_cell_to_invalid(
                        cname, row_values, row_decimals, row_unrounded, row_dispersions,
                        row_unrounded_disp, row_statuses, row_censor_ops, row_censor_limits,
                        row_unrounded_limits, row_rounded_to_zero, row_exact_affine_zero,
                        row_shifted_from_zero, row_censor_meta,
                    )
                    row_qc_flags.append(f"{cname}:corrupted_encoding_char")
                    target_qc_list.append(
                        {
                            "record_id": record_id,
                            "table_id": tid,
                            "source_row": src_row,
                            "primary_key": prov_pk,
                            "column": cname,
                            "rule_type": "corrupted_encoding_char",
                            "raw_value": raw_str,
                            "action": "set_null_and_flag_uncertainty",
                            "detail": f"Unrecoverable replacement character or declared invalid token in '{cname}'.",
                        }
                    )
                    uncertainty_items.append(
                        {
                            "issue_type": "corrupted_encoding_char",
                            "table_id": tid,
                            "source_row": src_row,
                            "column": cname,
                            "raw_value": raw_str,
                            "detail": "Contains unrecoverable U+FFFD replacement character or declared invalid token.",
                        }
                    )
                    target_cell_ledger.append(
                        {
                            "record_id": record_id,
                            "table_id": tid,
                            "source_file": spath,
                            "source_row": src_row,
                            "primary_key": prov_pk,
                            "column": cname,
                            "fault_category": "corrupted_encoding_or_invalid_token",
                            "faults_detected": cell_faults,
                            "action": "nullify_corrupted_text",
                            "raw_value": raw_str,
                            "cleaned_value": None,
                            "rule_id": "corrupted_text_guard",
                        }
                    )
                    continue

                repaired_txt, moj_r = repair_mojibake_string(raw_str)
                clean_txt = INVISIBLE_CHARS_RE.sub("", repaired_txt)
                clean_txt = SPECIAL_SPACES_RE.sub(" ", clean_txt).translate(FULLWIDTH_TRANSLATION).strip()
                clean_txt = re.sub(r"\s+", " ", clean_txt)
                allowed_enum = cspec.get("allowed_values")
                if isinstance(allowed_enum, list) and allowed_enum:
                    enum_map = {str(v).lower(): str(v) for v in allowed_enum}
                    if clean_txt.lower() in enum_map:
                        clean_txt = enum_map[clean_txt.lower()]
                    else:
                        row_qc_flags.append(f"{cname}:unexpected_category({clean_txt})")
                        target_qc_list.append(
                            {
                                "record_id": record_id,
                                "table_id": tid,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": cname,
                                "rule_type": "categorical_domain_violation",
                                "raw_value": raw_str,
                                "evaluated_value": clean_txt,
                                "action": "flag_retain",
                                "detail": f"Value '{clean_txt}' not in allowed_values {allowed_enum}",
                            }
                        )
                row_values[cname] = clean_txt
                row_decimals[cname] = None
                row_unrounded[cname] = None
                row_statuses[cname] = "valid"
                if clean_txt != raw_str or moj_r or cell_faults:
                    target_cell_ledger.append(
                        {
                            "record_id": record_id,
                            "table_id": tid,
                            "source_file": spath,
                            "source_row": src_row,
                            "primary_key": prov_pk,
                            "column": cname,
                            "fault_category": "text_encoding_whitespace_normalization",
                            "faults_detected": cell_faults,
                            "action": "clean_text_token",
                            "raw_value": raw_str,
                            "cleaned_value": clean_txt,
                            "rule_id": "text_clean_rule",
                        }
                    )

            for u_col_k, u_target_set in helper_unit_targets.items():
                if len(u_target_set) == 1:
                    u_target_v = next(iter(u_target_set))
                    if row_values.get(u_col_k) != u_target_v:
                        row_values[u_col_k] = u_target_v
                        row_statuses[u_col_k] = "valid"
                elif len(u_target_set) > 1:
                    uncertainty_items.append(
                        {
                            "issue_type": "shared_unit_column_multi_target",
                            "table_id": tid,
                            "source_row": src_row,
                            "column": u_col_k,
                            "detail": f"Shared unit column '{u_col_k}' referenced by metrics with distinct target units {sorted(u_target_set)}; preserved raw value.",
                        }
                    )

            exclude_this_row = "__exclude_row_per_qc__" in row_qc_flags
            row_qc_flags = [fl for fl in row_qc_flags if fl != "__exclude_row_per_qc__"]

            row_bundle: dict[str, Any] = {
                "record_id": record_id,
                "table_id": tid,
                "source_file": spath,
                "source_row": src_row,
                "pk_tuple": pk_tuple,
                "pk_valid": pk_valid,
                "primary_key": prov_pk,
                "is_summary_row": is_summary_row,
                "summary_label": summary_label,
                "exclude_this_row": exclude_this_row,
                "values": row_values,
                "decimals": row_decimals,
                "unrounded_decimals": row_unrounded,
                "dispersions": row_dispersions,
                "unrounded_dispersions": row_unrounded_disp,
                "statuses": row_statuses,
                "censor_ops": row_censor_ops,
                "censor_limits": row_censor_limits,
                "unrounded_censor_limits": row_unrounded_limits,
                "censor_syms": row_censor_syms,
                "censor_meta": row_censor_meta,
                "rounded_to_zero": row_rounded_to_zero,
                "exact_affine_zero": row_exact_affine_zero,
                "shifted_from_source_zero": row_shifted_from_zero,
                "source_sig_figs": row_source_sig_figs,
                "source_decimal_places": row_source_dec_places,
                "effective_raw_units": row_effective_raw_units,
                "sql_nulls": sorted(c for c, is_n in canon_is_null.items() if is_n),
                "missing_json_keys": sorted(c for c, is_mk in canon_is_missing_key.items() if is_mk),
                "qc_flags": row_qc_flags,
                "raw_snapshot": canon_raw,
                "present_columns": set(tbl_col_sources.keys()),
                "_pending_conversions": row_pending_conversions,
                "_pending_qc": row_pending_qc,
            }

            if assign_main_record_ids:
                logged_cols_this_row = {
                    entry["column"]
                    for entry in reversed(cell_ledger[-len(ordered_canon_cols) * 3 :])
                    if entry["record_id"] == record_id
                }
                for hc in ordered_canon_cols:
                    final_s = "" if row_values.get(hc) is None else str(row_values.get(hc))
                    orig_s = "" if canon_is_null.get(hc, False) else str(canon_raw.get(hc, ""))
                    if final_s != orig_s and hc not in logged_cols_this_row:
                        cell_ledger.append(
                            {
                                "record_id": record_id,
                                "table_id": tid,
                                "source_file": spath,
                                "source_row": src_row,
                                "primary_key": prov_pk,
                                "column": hc,
                                "fault_category": "companion_unit_harmonization" if hc.lower() in unit_helper_cols else "qc_guard_normalization",
                                "faults_detected": [],
                                "action": "harmonize_companion_unit" if hc.lower() in unit_helper_cols else "nullify_or_normalize_per_guard",
                                "raw_value": orig_s,
                                "cleaned_value": row_values.get(hc),
                                "rule_id": "provenance_completeness_guard",
                            }
                        )
            cleaned_tbl_bundles.append(row_bundle)
        return cleaned_tbl_bundles

    # Clean all `append` tables first
    raw_data_rows_total = 0
    dropped_empty_or_header_rows_total = 0
    rejected_malformed_rows_total = 0
    append_bundles_all: list[dict[str, Any]] = []

    for tbl in append_tables:
        raw_data_rows_total += int(tbl.get("raw_data_rows_count", len(tbl.get("rows", []))))
        dropped_empty_or_header_rows_total += int(tbl.get("dropped_empty_rows", 0)) + int(
            tbl.get("dropped_repeated_header_rows", 0)
        )
        rejected_malformed_rows_total += int(tbl.get("rejected_malformed_rows", 0))
        append_bundles_all.extend(_clean_single_table_rows(tbl, assign_main_record_ids=True, active_key_cols=pk_cols))

    # Execute declared keyed `joins` (validating cardinality & unmatched-row policy!)
    join_stats_by_right_tid: dict[str, dict[str, int]] = {}
    for idx_j, j_spec in enumerate(joins_spec, start=1):
        rt_id = str(j_spec["right_table"])
        lt_filter = str(j_spec.get("left_table") or "*")
        on_raw = j_spec["on"]
        if isinstance(on_raw, dict):
            key_pairs = [
                (alias_map.get(str(lk).lower(), str(lk)), alias_map.get(str(rk).lower(), str(rk)))
                for lk, rk in on_raw.items()
            ]
        else:
            key_pairs = [
                (alias_map.get(str(k).lower(), str(k)), alias_map.get(str(k).lower(), str(k)))
                for k in on_raw
            ]
        right_key_cols = [rk for _, rk in key_pairs]
        left_key_cols = [lk for lk, _ in key_pairs]
        rt_tbl = tables_by_id[rt_id]
        right_bundles = _clean_single_table_rows(rt_tbl, assign_main_record_ids=False, active_key_cols=right_key_cols)

        cardinality = j_spec["cardinality"]
        how_mode = j_spec["how"]
        unmatched_policy = j_spec["unmatched_policy"]

        # Build right-table index and strictly enforce right-key uniqueness on `many_to_one` / `one_to_one`!
        right_index: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for rb_r in right_bundles:
            if not rb_r["pk_valid"] or any(not p for p in rb_r["pk_tuple"]):
                raise ValueError(
                    f"Join #{idx_j} right_table '{rt_id}' has missing/invalid join key {right_key_cols} at {rt_id}#row{rb_r['source_row']}"
                )
            existing_r = right_index.get(rb_r["pk_tuple"])
            if existing_r and cardinality in ("many_to_one", "one_to_one"):
                first_r = existing_r[0]
                raise ValueError(
                    f"Join cardinality violation on '{rt_id}' (declared cardinality='{cardinality}', key={right_key_cols}={_format_pk_display(rb_r['pk_tuple'])}): "
                    f"conflicting right-table rows at {first_r['table_id']}#row{first_r['source_row']} and {rb_r['table_id']}#row{rb_r['source_row']}"
                )
            right_index.setdefault(rb_r["pk_tuple"], []).append(rb_r)

        if cardinality == "one_to_one":
            seen_left_jkeys: dict[tuple[str, ...], dict[str, Any]] = {}
            for lb in append_bundles_all:
                if lb["is_summary_row"] or (lt_filter != "*" and lb["table_id"] != lt_filter):
                    continue
                l_parts: list[str] = []
                l_ok = True
                for lk in left_key_cols:
                    ok_lk, lk_norm, _ = _bind_single_typed_key_component(
                        lb["raw_snapshot"].get(lk, ""),
                        lk,
                        columns_spec,
                        spec,
                        global_extra_missing,
                        is_explicit_null=(lk in lb["sql_nulls"]),
                    )
                    if not ok_lk:
                        l_ok = False
                        break
                    l_parts.append(lk_norm)
                if l_ok:
                    ltup = tuple(l_parts)
                    if ltup in seen_left_jkeys:
                        prev_l = seen_left_jkeys[ltup]
                        raise ValueError(
                            f"Join cardinality violation (declared cardinality='one_to_one', key={left_key_cols}={_format_pk_display(ltup)}): "
                            f"duplicate left-table rows at {prev_l['table_id']}#row{prev_l['source_row']} and {lb['table_id']}#row{lb['source_row']}"
                        )
                    seen_left_jkeys[ltup] = lb

        matched_right_keys: set[tuple[str, ...]] = set()
        enriched_left_cnt = 0
        unmatched_left_cnt = 0
        next_append_stream: list[dict[str, Any]] = []

        for lb in append_bundles_all:
            if lb["is_summary_row"] or (lt_filter != "*" and lb["table_id"] != lt_filter):
                next_append_stream.append(lb)
                continue

            l_parts = []
            l_ok = True
            for lk in left_key_cols:
                ok_lk, lk_norm, _ = _bind_single_typed_key_component(
                    lb["raw_snapshot"].get(lk, ""),
                    lk,
                    columns_spec,
                    spec,
                    global_extra_missing,
                    is_explicit_null=(lk in lb["sql_nulls"]),
                )
                if not ok_lk:
                    l_ok = False
                    break
                l_parts.append(lk_norm)

            r_matches = right_index.get(tuple(l_parts), []) if l_ok else []
            if not r_matches:
                unmatched_left_cnt += 1
                if unmatched_policy == "error":
                    raise ValueError(
                        f"Join #{idx_j} unmatched left row at {lb['table_id']}#row{lb['source_row']} (key={left_key_cols}={l_parts}) under unmatched_policy='error'"
                    )
                if how_mode == "inner" or unmatched_policy == "drop_left":
                    lb["exclude_this_row"] = True
                    lb["qc_flags"].append(f"unmatched_join_dropped:{rt_id}")
                    qc_findings.append(
                        {
                            "record_id": lb["record_id"],
                            "table_id": lb["table_id"],
                            "source_row": lb["source_row"],
                            "primary_key": lb["primary_key"],
                            "column": ",".join(left_key_cols),
                            "rule_type": "unmatched_join_row_dropped",
                            "action": "exclude_row",
                            "detail": f"Left row {lb['table_id']}#row{lb['source_row']} had no match in '{rt_id}' on {left_key_cols}.",
                        }
                    )
                    next_append_stream.append(lb)
                    continue
                if unmatched_policy == "flag_retain":
                    lb["qc_flags"].append(f"unmatched_join_retained:{rt_id}")
                    qc_findings.append(
                        {
                            "record_id": lb["record_id"],
                            "table_id": lb["table_id"],
                            "source_row": lb["source_row"],
                            "primary_key": lb["primary_key"],
                            "column": ",".join(left_key_cols),
                            "rule_type": "unmatched_join_row_retained",
                            "action": "flag_retain",
                            "detail": f"Left row {lb['table_id']}#row{lb['source_row']} had no match in '{rt_id}'; right columns filled null.",
                        }
                    )
                    uncertainty_items.append(
                        {
                            "issue_type": "unmatched_join_key",
                            "table_id": lb["table_id"],
                            "source_row": lb["source_row"],
                            "right_table": rt_id,
                            "detail": f"Unmatched join key {left_key_cols}={l_parts} retained with nulls.",
                        }
                    )
                next_append_stream.append(lb)
                continue

            matched_right_keys.add(tuple(l_parts))
            for m_idx, rm in enumerate(r_matches):
                if m_idx == 0:
                    target_lb = lb
                else:
                    rec_seq += 1
                    raw_data_rows_total += 1
                    target_lb = copy.deepcopy(lb)
                    target_lb["record_id"] = f"rec_{rec_seq:05d}"
                enriched_left_cnt += 1

                for rc_col in ordered_canon_cols:
                    if rc_col in right_key_cols or rc_col not in rm["present_columns"]:
                        continue
                    # Enrich columns absent or missing on left row from right dimension row
                    if rc_col not in target_lb["present_columns"] or target_lb["statuses"].get(rc_col) == "missing_entry":
                        orig_left_raw = "" if rc_col in target_lb["sql_nulls"] else str(target_lb["raw_snapshot"].get(rc_col, ""))
                        r_val = rm["values"].get(rc_col)
                        target_lb["values"][rc_col] = r_val
                        target_lb["decimals"][rc_col] = rm["decimals"].get(rc_col)
                        target_lb["unrounded_decimals"][rc_col] = rm["unrounded_decimals"].get(rc_col)
                        target_lb["dispersions"][rc_col] = rm["dispersions"].get(rc_col)
                        target_lb["unrounded_dispersions"][rc_col] = rm["unrounded_dispersions"].get(rc_col)
                        target_lb["statuses"][rc_col] = rm["statuses"].get(rc_col, "missing_entry")
                        target_lb["censor_ops"][rc_col] = rm["censor_ops"].get(rc_col)
                        target_lb["censor_limits"][rc_col] = rm["censor_limits"].get(rc_col)
                        target_lb["unrounded_censor_limits"][rc_col] = rm["unrounded_censor_limits"].get(rc_col)
                        target_lb["censor_syms"][rc_col] = rm["censor_syms"].get(rc_col)
                        if rc_col in rm["censor_meta"]:
                            target_lb["censor_meta"][rc_col] = copy.deepcopy(rm["censor_meta"][rc_col])
                        target_lb["rounded_to_zero"][rc_col] = rm["rounded_to_zero"].get(rc_col, False)
                        target_lb["exact_affine_zero"][rc_col] = rm["exact_affine_zero"].get(rc_col, False)
                        target_lb["shifted_from_source_zero"][rc_col] = rm["shifted_from_source_zero"].get(rc_col, False)
                        if rc_col in rm["source_sig_figs"]:
                            target_lb["source_sig_figs"][rc_col] = rm["source_sig_figs"][rc_col]
                        if rc_col in rm["source_decimal_places"]:
                            target_lb["source_decimal_places"][rc_col] = rm["source_decimal_places"][rc_col]
                        target_lb["effective_raw_units"][rc_col] = rm["effective_raw_units"].get(rc_col)
                        target_lb["present_columns"].add(rc_col)

                        final_s = "" if r_val is None else str(r_val)
                        if final_s != orig_left_raw or rm["statuses"].get(rc_col) in ("not_detected", "below_detection_limit", "above_quantification_limit"):
                            cell_ledger.append(
                                {
                                    "record_id": target_lb["record_id"],
                                    "table_id": target_lb["table_id"],
                                    "source_file": target_lb["source_file"],
                                    "source_row": target_lb["source_row"],
                                    "primary_key": target_lb["primary_key"],
                                    "column": rc_col,
                                    "fault_category": "keyed_table_join_enrichment",
                                    "faults_detected": [],
                                    "action": "enrich_from_keyed_join",
                                    "raw_value": orig_left_raw,
                                    "cleaned_value": r_val,
                                    "join_right_table": rt_id,
                                    "join_right_source_row": rm["source_row"],
                                    "join_right_raw_value": rm["raw_snapshot"].get(rc_col, ""),
                                    "rule_id": f"workorder_join_{idx_j}:{rt_id}",
                                }
                            )
                        for p_conv in rm.get("_pending_conversions", []):
                            if p_conv["column"] == rc_col:
                                conv_copy = dict(p_conv)
                                conv_copy["record_id"] = target_lb["record_id"]
                                conv_copy["primary_key"] = target_lb["primary_key"]
                                conversion_ledger.append(conv_copy)
                        for p_qc in rm.get("_pending_qc", []):
                            if p_qc["column"] == rc_col:
                                qc_copy = dict(p_qc)
                                qc_copy["record_id"] = target_lb["record_id"]
                                qc_copy["primary_key"] = target_lb["primary_key"]
                                qc_findings.append(qc_copy)

                next_append_stream.append(target_lb)

        append_bundles_all = next_append_stream
        matched_r_rows = sum(len(right_index[k]) for k in matched_right_keys)
        join_stats_by_right_tid[rt_id] = {
            "right_total_rows": len(right_bundles),
            "matched_right_rows": matched_r_rows,
            "unmatched_right_rows": len(right_bundles) - matched_r_rows,
            "enriched_left_rows": enriched_left_cnt,
            "unmatched_left_rows": unmatched_left_cnt,
        }

    # Evaluate initial cross-column rules & partition summary / excluded / staged detail rows
    staged_detail_rows: list[dict[str, Any]] = []
    separated_summary_rows: list[dict[str, Any]] = []
    excluded_qc_rows: list[dict[str, Any]] = []
    per_table_pre_dedup_rows: dict[str, list[dict[str, Any]]] = {}
    raw_snapshot_records: list[dict[str, Any]] = []

    for rb in append_bundles_all:
        raw_snapshot_records.append(
            {
                "record_id": rb["record_id"],
                "table_id": rb["table_id"],
                "source_file": rb["source_file"],
                "source_row": rb["source_row"],
                "canonical_raw_snapshot": dict(rb["raw_snapshot"]),
                "sql_null_cols": list(rb.get("sql_nulls", [])),
                "missing_key_cols": list(rb.get("missing_json_keys", [])),
            }
        )
        rb.pop("_pending_conversions", None)
        rb.pop("_pending_qc", None)
        rb.pop("present_columns", None)
        is_sum = rb["is_summary_row"]
        exc_row = bool(rb.pop("exclude_this_row", False))
        if not is_sum and not exc_row:
            if _evaluate_cross_column_rules_on_row(
                rb,
                cross_rules,
                qc_findings,
                cell_ledger=cell_ledger,
                uncertainty_items=uncertainty_items,
                stage_note="initial",
            ):
                exc_row = True

        if is_sum:
            if summary_policy in ("separate", "exclude"):
                separated_summary_rows.append(rb)
            else:
                rb["qc_flags"].append("aggregate_summary_row_retained")
                staged_detail_rows.append(rb)
        elif exc_row:
            excluded_qc_rows.append(rb)
        else:
            # Snapshot immutable pre-global-dedup copy for local table subtotal audits!
            per_table_pre_dedup_rows.setdefault(rb["table_id"], []).append(copy.deepcopy(rb))
            staged_detail_rows.append(rb)

    all_summary_rows_for_audit: list[dict[str, Any]] = list(separated_summary_rows) + [
        r for r in staged_detail_rows if r["is_summary_row"]
    ]

    # Step D: Primary-Key & Near-Duplicate Resolution across staged detail rows
    source_prio = [str(s).lower() for s in parse_list_tokens(spec.get("source_priority"))]
    rel_tol = Decimal(str(spec["dedup_numeric_rel_tolerance"]) if spec.get("dedup_numeric_rel_tolerance") is not None else "1e-6")
    abs_tol = Decimal(str(spec["dedup_numeric_abs_tolerance"]) if spec.get("dedup_numeric_abs_tolerance") is not None else "0")
    conflict_policy = str(spec.get("conflict_policy") or "flag_retain_both")
    merge_comp = parse_bool_token(spec.get("merge_complementary_duplicates"), False)
    dedup_strat = str(spec.get("dedup_strategy") or "source_priority_then_completeness").lower()

    def _decimals_equivalent(d1: Decimal, d2: Decimal) -> bool:
        diff = (d1 - d2).copy_abs()
        max_mag = max(d1.copy_abs(), d2.copy_abs())
        allowed = max(abs_tol, rel_tol * max_mag)
        return diff <= allowed

    def _row_rank_key(rb: dict[str, Any]) -> tuple[Any, ...]:
        """Rank duplicate rows using SOURCE reporting precision (never padded display strings!)."""
        t_low = rb["table_id"].lower()
        s_stem = Path(rb["source_file"]).stem.lower()
        s_name = Path(rb["source_file"]).name.lower()
        p_idx = len(source_prio)
        for i, sp in enumerate(source_prio):
            if sp in (t_low, s_stem, s_name):
                p_idx = i
                break
        non_null_cnt = sum(1 for c in ordered_canon_cols if rb["values"].get(c) is not None)
        disp_cnt = sum(1 for c in ordered_canon_cols if rb["dispersions"].get(c) is not None)
        src_precision_score = (
            sum(int(v) for v in rb.get("source_decimal_places", {}).values()),
            sum(int(v) for v in rb.get("source_sig_figs", {}).values()),
            disp_cnt,
        )
        neg_prec = (-src_precision_score[0], -src_precision_score[1], -src_precision_score[2])
        qc_penalty = len(rb["qc_flags"])
        if dedup_strat == "most_complete_first":
            return (-non_null_cnt, qc_penalty, p_idx, neg_prec, rb["record_id"])
        if dedup_strat == "highest_precision_first":
            return (neg_prec, -non_null_cnt, qc_penalty, p_idx, rb["record_id"])
        return (p_idx, qc_penalty, -non_null_cnt, neg_prec, rb["record_id"])

    def _cells_conflict(ref: dict[str, Any], other: dict[str, Any], cname: str) -> bool:
        if ref["statuses"].get(cname) != other["statuses"].get(cname):
            return True
        st = ref["statuses"].get(cname)
        if st in ("below_detection_limit", "above_quantification_limit"):
            if ref["censor_ops"].get(cname) != other["censor_ops"].get(cname):
                return True
            b1, b2 = ref["unrounded_censor_limits"].get(cname), other["unrounded_censor_limits"].get(cname)
            if (b1 is None) != (b2 is None):
                return True
            if b1 is None and b2 is None:
                if ref.get("censor_syms", {}).get(cname) != other.get("censor_syms", {}).get(cname):
                    return True
            if b1 is not None and b2 is not None and not _decimals_equivalent(b1, b2):
                return True
            return False
        d1, d2 = ref["unrounded_decimals"].get(cname), other["unrounded_decimals"].get(cname)
        if d1 is not None and d2 is not None:
            if not _decimals_equivalent(d1, d2):
                return True
            disp1, disp2 = ref["unrounded_dispersions"].get(cname), other["unrounded_dispersions"].get(cname)
            if disp1 is not None and disp2 is not None and not _decimals_equivalent(disp1, disp2):
                return True
            return False
        return ref["values"].get(cname) != other["values"].get(cname)

    final_detail_rows: list[dict[str, Any]] = []
    duplicate_groups: list[dict[str, Any]] = []
    dropped_exact_duplicates = 0
    dropped_near_duplicates = 0
    dropped_conflict_resolved_duplicates = 0
    dropped_dup_ids_by_table: dict[str, int] = {}

    if not pk_cols:
        if parse_bool_token(spec.get("allow_full_row_dedup_without_pk"), False):
            seen_sigs: dict[tuple[Any, ...], dict[str, Any]] = {}
            for rb in staged_detail_rows:
                sig = tuple(
                    (
                        c,
                        str(rb["raw_snapshot"].get(c, "")),
                        rb["effective_raw_units"].get(c),
                        rb["values"].get(c),
                        rb["statuses"].get(c),
                        rb["censor_ops"].get(c),
                        rb["censor_limits"].get(c),
                        rb.get("censor_syms", {}).get(c),
                        rb["dispersions"].get(c),
                    )
                    for c in ordered_canon_cols
                )
                if sig in seen_sigs:
                    dropped_exact_duplicates += 1
                    dropped_dup_ids_by_table[rb["table_id"]] = dropped_dup_ids_by_table.get(rb["table_id"], 0) + 1
                    kept = seen_sigs[sig]
                    duplicate_groups.append(
                        {
                            "primary_key": rb["record_id"],
                            "classification": "exact_duplicate",
                            "kept_record_id": kept["record_id"],
                            "dropped_record_ids": [rb["record_id"]],
                            "resolution_rule": "authorized_full_row_exact_dedup",
                        }
                    )
                else:
                    seen_sigs[sig] = rb
                    final_detail_rows.append(rb)
        else:
            final_detail_rows.extend(staged_detail_rows)
    else:
        grouped: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        unkeyed_rows: list[dict[str, Any]] = []
        for rb in staged_detail_rows:
            if rb["is_summary_row"] or not rb["pk_valid"] or any(rb["values"].get(k) is None for k in pk_cols):
                unkeyed_rows.append(rb)
            else:
                grouped.setdefault(rb["pk_tuple"], []).append(rb)

        for pk_tup, grp in grouped.items():
            pk_val = _format_pk_display(pk_tup)
            if len(grp) == 1:
                final_detail_rows.append(grp[0])
                continue

            # Keep a workorder with an underspecified key from collapsing two
            # different quantities into one row under source priority/merging.
            for rule in columns_spec.values():
                selector = rule.get("metric_by")
                if selector and len({str(item["raw_snapshot"].get(selector) or "").strip() for item in grp}) > 1:
                    raise ValueError(f"Ambiguous primary_key {pk_val!r}: several {selector!r} values in a duplicate group. "
                                     "Check the table grain and include the metric in the key if the dictionary supports it. "
                                     "Use a non-deduplicating plan if the key is unknown.")
            ranked = sorted(grp, key=_row_rank_key)
            winner = ranked[0]

            # Exact duplicate signature includes raw literals, units, nulls, statuses, censor bounds/ops/syms, AND dispersions!
            exact_raw_sigs = {
                (
                    tuple(str(r["raw_snapshot"].get(c, "")) for c in ordered_canon_cols),
                    tuple(r["effective_raw_units"].get(c) for c in ordered_canon_cols),
                    tuple(r["sql_nulls"]),
                    tuple(r.get("missing_json_keys", [])),
                    tuple(r["values"].get(c) for c in ordered_canon_cols),
                    tuple(r["statuses"].get(c) for c in ordered_canon_cols),
                    tuple(r["censor_ops"].get(c) for c in ordered_canon_cols),
                    tuple(r["censor_limits"].get(c) for c in ordered_canon_cols),
                    tuple(r.get("censor_syms", {}).get(c) for c in ordered_canon_cols),
                    tuple(r["dispersions"].get(c) for c in ordered_canon_cols),
                )
                for r in grp
            }
            if len(exact_raw_sigs) == 1:
                dropped_ids = [r["record_id"] for r in ranked[1:]]
                for dr in ranked[1:]:
                    dropped_dup_ids_by_table[dr["table_id"]] = dropped_dup_ids_by_table.get(dr["table_id"], 0) + 1
                dropped_exact_duplicates += len(dropped_ids)
                duplicate_groups.append(
                    {
                        "primary_key": pk_val,
                        "classification": "exact_duplicate",
                        "kept_record_id": winner["record_id"],
                        "kept_source": f"{winner['table_id']}#row{winner['source_row']}",
                        "dropped_record_ids": dropped_ids,
                        "dropped_sources": [f"{r['table_id']}#row{r['source_row']}" for r in ranked[1:]],
                        "resolution_rule": "exact_raw_and_unit_match_keep_preferred",
                    }
                )
                final_detail_rows.append(winner)
                continue

            conflicts_found: list[dict[str, Any]] = []
            allowed_donor_states = {
                "valid",
                "true_zero",
                "not_detected",
                "below_detection_limit",
                "above_quantification_limit",
            }
            for cname in ordered_canon_cols:
                if cname in pk_cols or cname.lower() in unit_helper_cols:
                    continue
                comparable_entries = [r for r in ranked if r["statuses"].get(cname) in allowed_donor_states]
                if len(comparable_entries) <= 1:
                    continue
                found_col_conflict = False
                for i_idx in range(len(comparable_entries)):
                    for j_idx in range(i_idx + 1, len(comparable_entries)):
                        ref = comparable_entries[i_idx]
                        other = comparable_entries[j_idx]
                        if _cells_conflict(ref, other, cname):
                            conflicts_found.append(
                                {
                                    "column": cname,
                                    "a": {
                                        "record_id": ref["record_id"],
                                        "source": f"{ref['table_id']}#row{ref['source_row']}",
                                        "status": ref["statuses"].get(cname),
                                        "value": ref["values"].get(cname),
                                        "censor_limit": ref["censor_limits"].get(cname),
                                        "dispersion": ref["dispersions"].get(cname),
                                    },
                                    "b": {
                                        "record_id": other["record_id"],
                                        "source": f"{other['table_id']}#row{other['source_row']}",
                                        "status": other["statuses"].get(cname),
                                        "value": other["values"].get(cname),
                                        "censor_limit": other["censor_limits"].get(cname),
                                        "dispersion": other["dispersions"].get(cname),
                                    },
                                }
                            )
                            found_col_conflict = True
                            break
                    if found_col_conflict:
                        break

            if not conflicts_found:
                complementary_gaps: list[dict[str, Any]] = []
                for cname in ordered_canon_cols:
                    if cname in pk_cols or cname.lower() in unit_helper_cols:
                        continue
                    if winner["statuses"].get(cname) in ("missing_entry", "invalid_fault"):
                        for donor in ranked[1:]:
                            if donor["statuses"].get(cname) in allowed_donor_states:
                                complementary_gaps.append(
                                    {
                                        "column": cname,
                                        "winner_status": winner["statuses"].get(cname),
                                        "donor_record_id": donor["record_id"],
                                        "donor_source": f"{donor['table_id']}#row{donor['source_row']}",
                                        "donor_value": donor["values"].get(cname),
                                        "donor_status": donor["statuses"].get(cname),
                                    }
                                )
                                break
                    elif winner["dispersions"].get(cname) is None and winner["statuses"].get(cname) in ("valid", "true_zero"):
                        for donor in ranked[1:]:
                            if donor["dispersions"].get(cname) is not None and donor["statuses"].get(cname) in ("valid", "true_zero"):
                                complementary_gaps.append(
                                    {
                                        "column": f"{cname}__dispersion",
                                        "winner_status": winner["statuses"].get(cname),
                                        "donor_record_id": donor["record_id"],
                                        "donor_source": f"{donor['table_id']}#row{donor['source_row']}",
                                        "donor_value": donor["dispersions"].get(cname),
                                        "donor_status": "dispersion_present",
                                    }
                                )
                                break

                if complementary_gaps and not merge_comp and conflict_policy not in ("source_priority", "keep_preferred"):
                    uncertainty_items.append(
                        {
                            "issue_type": "unmerged_complementary_duplicate_retained",
                            "primary_key": pk_val,
                            "complementary_fields": complementary_gaps,
                            "detail": (
                                f"Duplicate PK '{pk_val}' has complementary measurements/dispersions on alternate rows while "
                                "merge_complementary_duplicates=false; retained all records to avoid losing published evidence."
                            ),
                        }
                    )
                    for r in ranked:
                        r["qc_flags"].append("complementary_pk_duplicate_retained")
                        final_detail_rows.append(r)
                    duplicate_groups.append(
                        {
                            "primary_key": pk_val,
                            "classification": "complementary_duplicate_retained_flagged",
                            "kept_record_ids": [r["record_id"] for r in ranked],
                            "dropped_record_ids": [],
                            "complementary_fields": complementary_gaps,
                            "resolution_rule": "retain_complementary_when_merge_disabled",
                        }
                    )
                    continue

                consolidated_fields: list[dict[str, str]] = []
                post_merge_exclude = False
                if merge_comp:
                    for cname in ordered_canon_cols:
                        if cname in pk_cols or cname.lower() in unit_helper_cols:
                            continue
                        if winner["statuses"].get(cname) in ("missing_entry", "invalid_fault"):
                            for donor in ranked[1:]:
                                if donor["statuses"].get(cname) in allowed_donor_states:
                                    winner["values"][cname] = donor["values"].get(cname)
                                    winner["decimals"][cname] = donor["decimals"].get(cname)
                                    winner["unrounded_decimals"][cname] = donor["unrounded_decimals"].get(cname)
                                    winner["dispersions"][cname] = donor["dispersions"].get(cname)
                                    winner["unrounded_dispersions"][cname] = donor["unrounded_dispersions"].get(cname)
                                    winner["statuses"][cname] = donor["statuses"].get(cname)
                                    winner["censor_ops"][cname] = donor["censor_ops"].get(cname)
                                    winner["censor_limits"][cname] = donor["censor_limits"].get(cname)
                                    winner["unrounded_censor_limits"][cname] = donor["unrounded_censor_limits"].get(cname)
                                    winner["censor_syms"][cname] = donor.get("censor_syms", {}).get(cname)
                                    if cname in donor.get("censor_meta", {}):
                                        winner["censor_meta"][cname] = copy.deepcopy(donor["censor_meta"][cname])
                                    winner["rounded_to_zero"][cname] = donor["rounded_to_zero"].get(cname, False)
                                    winner["exact_affine_zero"][cname] = donor.get("exact_affine_zero", {}).get(cname, False)
                                    winner["shifted_from_source_zero"][cname] = donor.get("shifted_from_source_zero", {}).get(cname, False)
                                    if cname in donor.get("source_sig_figs", {}):
                                        winner["source_sig_figs"][cname] = donor["source_sig_figs"][cname]
                                    if cname in donor.get("source_decimal_places", {}):
                                        winner["source_decimal_places"][cname] = donor["source_decimal_places"][cname]
                                    consolidated_fields.append(
                                        {
                                            "column": cname,
                                            "donor_record_id": donor["record_id"],
                                            "donor_source": f"{donor['table_id']}#row{donor['source_row']}",
                                        }
                                    )
                                    cell_ledger.append(
                                        {
                                            "record_id": winner["record_id"],
                                            "table_id": winner["table_id"],
                                            "source_file": winner["source_file"],
                                            "source_row": winner["source_row"],
                                            "primary_key": pk_val,
                                            "column": cname,
                                            "fault_category": "authorized_near_duplicate_consolidation",
                                            "faults_detected": [],
                                            "action": "backfill_from_authorized_same_pk_duplicate",
                                            "raw_value": winner["raw_snapshot"].get(cname, ""),
                                            "cleaned_value": winner["values"][cname],
                                            "donor_record_id": donor["record_id"],
                                            "donor_source": f"{donor['table_id']}#row{donor['source_row']}",
                                            "rule_id": "workorder_authorized_same_pk_merge",
                                        }
                                    )
                                    break
                        elif winner["dispersions"].get(cname) is None and winner["statuses"].get(cname) in ("valid", "true_zero"):
                            for donor in ranked[1:]:
                                if donor["dispersions"].get(cname) is not None and donor["statuses"].get(cname) in ("valid", "true_zero"):
                                    winner["dispersions"][cname] = donor["dispersions"].get(cname)
                                    winner["unrounded_dispersions"][cname] = donor["unrounded_dispersions"].get(cname)
                                    consolidated_fields.append(
                                        {
                                            "column": f"{cname}__dispersion",
                                            "donor_record_id": donor["record_id"],
                                            "donor_source": f"{donor['table_id']}#row{donor['source_row']}",
                                        }
                                    )
                                    cell_ledger.append(
                                        {
                                            "record_id": winner["record_id"],
                                            "table_id": winner["table_id"],
                                            "source_file": winner["source_file"],
                                            "source_row": winner["source_row"],
                                            "primary_key": pk_val,
                                            "column": f"{cname}__dispersion",
                                            "fault_category": "authorized_one_sided_dispersion_consolidation",
                                            "faults_detected": [],
                                            "action": "backfill_dispersion_from_authorized_same_pk_duplicate",
                                            "raw_value": "",
                                            "cleaned_value": winner["dispersions"][cname],
                                            "donor_record_id": donor["record_id"],
                                            "donor_source": f"{donor['table_id']}#row{donor['source_row']}",
                                            "rule_id": "workorder_authorized_same_pk_dispersion_merge",
                                        }
                                    )
                                    break
                    if consolidated_fields:
                        post_merge_exclude = _evaluate_cross_column_rules_on_row(
                            winner,
                            cross_rules,
                            qc_findings,
                            cell_ledger=cell_ledger,
                            uncertainty_items=uncertainty_items,
                            stage_note="post_consolidation",
                        )

                dropped_ids = [r["record_id"] for r in ranked[1:]]
                for dr in ranked[1:]:
                    dropped_dup_ids_by_table[dr["table_id"]] = dropped_dup_ids_by_table.get(dr["table_id"], 0) + 1
                dropped_near_duplicates += len(dropped_ids)
                duplicate_groups.append(
                    {
                        "primary_key": pk_val,
                        "classification": "harmonized_near_duplicate",
                        "kept_record_id": None if post_merge_exclude else winner["record_id"],
                        "kept_source": f"{winner['table_id']}#row{winner['source_row']}",
                        "dropped_record_ids": dropped_ids,
                        "dropped_sources": [f"{r['table_id']}#row{r['source_row']}" for r in ranked[1:]],
                        "consolidated_complementary_fields": consolidated_fields,
                        "evidence_lost_by_authoritative_override": complementary_gaps if (complementary_gaps and not merge_comp) else [],
                        "resolution_rule": dedup_strat,
                    }
                )
                if post_merge_exclude:
                    excluded_qc_rows.append(winner)
                else:
                    final_detail_rows.append(winner)
            else:
                uncertainty_items.append(
                    {
                        "issue_type": "primary_key_value_conflict",
                        "primary_key": pk_val,
                        "conflicts": conflicts_found,
                        "applied_policy": conflict_policy,
                        "detail": f"Conflicting measurements across duplicate primary key '{pk_val}' after unit harmonization.",
                    }
                )
                qc_findings.append(
                    {
                        "record_id": winner["record_id"],
                        "table_id": winner["table_id"],
                        "source_row": winner["source_row"],
                        "primary_key": pk_val,
                        "column": ",".join(c["column"] for c in conflicts_found),
                        "rule_type": "primary_key_conflict",
                        "action": conflict_policy,
                        "detail": f"Conflicting values for PK '{pk_val}': {conflicts_found}",
                    }
                )
                if conflict_policy in ("source_priority", "keep_preferred"):
                    winner["qc_flags"].append("pk_conflict_resolved_by_priority")
                    dropped_ids = [r["record_id"] for r in ranked[1:]]
                    for dr in ranked[1:]:
                        dropped_dup_ids_by_table[dr["table_id"]] = dropped_dup_ids_by_table.get(dr["table_id"], 0) + 1
                    dropped_near_duplicates += len(dropped_ids)
                    dropped_conflict_resolved_duplicates += len(dropped_ids)
                    duplicate_groups.append(
                        {
                            "primary_key": pk_val,
                            "classification": "conflicting_duplicate_resolved_by_rule",
                            "kept_record_id": winner["record_id"],
                            "kept_source": f"{winner['table_id']}#row{winner['source_row']}",
                            "dropped_record_ids": dropped_ids,
                            "conflicts": conflicts_found,
                            "resolution_rule": conflict_policy,
                        }
                    )
                    final_detail_rows.append(winner)
                elif conflict_policy == "nullify_conflicting_cells":
                    for cf in conflicts_found:
                        cc = cf["column"]
                        _clear_cell_to_invalid(
                            cc,
                            winner["values"],
                            winner["decimals"],
                            winner["unrounded_decimals"],
                            winner["dispersions"],
                            winner["unrounded_dispersions"],
                            winner["statuses"],
                            winner["censor_ops"],
                            winner["censor_limits"],
                            winner["unrounded_censor_limits"],
                            winner["rounded_to_zero"],
                            winner.get("exact_affine_zero"),
                            winner.get("shifted_from_source_zero"),
                            winner.get("censor_meta"),
                        )
                        cell_ledger.append(
                            {
                                "record_id": winner["record_id"],
                                "table_id": winner["table_id"],
                                "source_file": winner["source_file"],
                                "source_row": winner["source_row"],
                                "primary_key": pk_val,
                                "column": cc,
                                "fault_category": "primary_key_conflict_nullification",
                                "faults_detected": [],
                                "action": "nullify_conflicting_cell_per_policy",
                                "raw_value": winner["raw_snapshot"].get(cc, ""),
                                "cleaned_value": None,
                                "rule_id": "conflict_policy_nullify_conflicting_cells",
                            }
                        )
                    winner["qc_flags"].append("pk_conflict_cells_nullified")
                    dropped_ids = [r["record_id"] for r in ranked[1:]]
                    for dr in ranked[1:]:
                        dropped_dup_ids_by_table[dr["table_id"]] = dropped_dup_ids_by_table.get(dr["table_id"], 0) + 1
                    dropped_near_duplicates += len(dropped_ids)
                    dropped_conflict_resolved_duplicates += len(dropped_ids)
                    duplicate_groups.append(
                        {
                            "primary_key": pk_val,
                            "classification": "conflicting_duplicate_nullified",
                            "kept_record_id": winner["record_id"],
                            "dropped_record_ids": dropped_ids,
                            "conflicts": conflicts_found,
                            "resolution_rule": "nullify_conflicting_cells",
                        }
                    )
                    final_detail_rows.append(winner)
                else:
                    for r in ranked:
                        r["qc_flags"].append("unresolved_pk_conflict_retained")
                        final_detail_rows.append(r)
                    duplicate_groups.append(
                        {
                            "primary_key": pk_val,
                            "classification": "conflicting_duplicate_retained_flagged",
                            "kept_record_ids": [r["record_id"] for r in ranked],
                            "dropped_record_ids": [],
                            "conflicts": conflicts_found,
                            "resolution_rule": "flag_retain_both_honestly",
                        }
                    )

        final_detail_rows.extend(unkeyed_rows)

    # Step E: Component-Scoped Subtotal & Summary Reconciliation (P0.4 Hardened!)
    def _bind_selector_to_typed_pk(sel: Any) -> tuple[bool, tuple[str, ...], str | None]:
        """Bind a `component_keys` selector using the EXACT same typed key binder as data rows."""
        if not pk_cols:
            return True, (str(sel).strip(),), None
        if isinstance(sel, dict):
            parts_d: list[str] = []
            for kcol in pk_cols:
                val_d = sel.get(kcol)
                if val_d is None:
                    for dk, dv in sel.items():
                        if alias_map.get(str(dk).lower(), str(dk)) == kcol:
                            val_d = dv
                            break
                ok_p, p_norm, err_p = _bind_single_typed_key_component(val_d, kcol, columns_spec, spec, global_extra_missing)
                if not ok_p:
                    return False, (), f"invalid_selector_component({kcol}:{err_p})"
                parts_d.append(p_norm)
            return True, tuple(parts_d), None

        if isinstance(sel, (list, tuple)):
            raw_parts = list(sel)
        else:
            s_sel = str(sel).strip()
            raw_parts = s_sel.split("|") if ("|" in s_sel and len(pk_cols) > 1) else [s_sel]

        if len(raw_parts) != len(pk_cols):
            # Prefix or wrong-arity selector on composite PK! Bind first part against pk_cols[0] and mark arity mismatch
            if len(raw_parts) == 1:
                ok_0, p0, err_0 = _bind_single_typed_key_component(raw_parts[0], pk_cols[0], columns_spec, spec, global_extra_missing)
                if not ok_0:
                    return False, (), f"invalid_selector({err_0})"
                return False, (p0,), "arity_mismatch_prefix_selector"
            return False, (), f"selector_arity_mismatch(expected {len(pk_cols)}, got {len(raw_parts)})"

        bound_parts: list[str] = []
        for r_part, kcol in zip(raw_parts, pk_cols):
            ok_p, p_norm, err_p = _bind_single_typed_key_component(r_part, kcol, columns_spec, spec, global_extra_missing)
            if not ok_p:
                return False, (), f"invalid_selector_component({kcol}:{err_p})"
            bound_parts.append(p_norm)
        return True, tuple(bound_parts), None

    def _resolve_scoped_components_for_column(
        scope_tid: str | None,
        target_col: str,
        raw_comp_keys: list[Any],
    ) -> dict[str, Any]:
        """Resolve exact component strata & evaluate conflicts ONLY on `target_col` within the selected component set!"""
        is_global_scope = (not scope_tid) or (scope_tid == "*")
        if is_global_scope:
            # Global `*` scope evaluates post-cross-table-consolidation rows (plus checks global unresolved conflicts on target_col)
            source_pool = [r for r in final_detail_rows if not r["is_summary_row"]]
            global_conflict_pks_for_col = {
                dg["primary_key"]
                for dg in duplicate_groups
                if dg.get("classification") == "conflicting_duplicate_retained_flagged"
                and any(cf.get("column") == target_col for cf in dg.get("conflicts", []))
            }
        else:
            # Table-local scope reads IMMUTABLE pre-global-dedup snapshot of `scope_tid`!
            source_pool = [r for r in per_table_pre_dedup_rows.get(scope_tid, []) if not r["is_summary_row"]]
            global_conflict_pks_for_col = set()

        allowed_states = {"valid", "true_zero", "not_detected", "below_detection_limit", "above_quantification_limit"}
        # Group source_pool by pk_tuple and resolve target_col per PK without discarding usable donor components!
        by_pk: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        unkeyed_local: list[dict[str, Any]] = []
        for r in source_pool:
            if pk_cols and r["pk_valid"]:
                by_pk.setdefault(r["pk_tuple"], []).append(r)
            else:
                unkeyed_local.append(r)

        resolved_by_pk: dict[tuple[str, ...], dict[str, Any]] = {}
        conflicting_pks_on_col: list[str] = []
        conflict_resolutions: list[dict[str, Any]] = []

        for pk_t, cand_list in by_pk.items():
            pk_disp = _format_pk_display(pk_t)
            if pk_disp in global_conflict_pks_for_col:
                conflicting_pks_on_col.append(pk_disp)
                continue
            ranked_c = sorted(cand_list, key=_row_rank_key)
            if len(ranked_c) == 1:
                resolved_by_pk[pk_t] = ranked_c[0]
                continue
            populated_on_col = [rr for rr in ranked_c if rr["statuses"].get(target_col) in allowed_states]
            if len(populated_on_col) > 1 and any(_cells_conflict(populated_on_col[0], o, target_col) for o in populated_on_col[1:]):
                if is_global_scope and conflict_policy in ("source_priority", "keep_preferred"):
                    resolved_by_pk[pk_t] = populated_on_col[0]
                    conflict_resolutions.append({"primary_key": pk_disp, "chosen_record_id": populated_on_col[0]["record_id"], "policy": conflict_policy})
                else:
                    conflicting_pks_on_col.append(pk_disp)
                continue
            if populated_on_col:
                chosen = populated_on_col[0]
                if chosen["record_id"] != ranked_c[0]["record_id"]:
                    conflict_resolutions.append(
                        {
                            "primary_key": pk_disp,
                            "chosen_record_id": chosen["record_id"],
                            "reason": "usable_component_from_duplicate_stratum",
                        }
                    )
                resolved_by_pk[pk_t] = chosen
            else:
                resolved_by_pk[pk_t] = ranked_c[0]

        unmatched_selectors: list[Any] = []
        ambiguous_selectors: list[dict[str, Any]] = []
        selected_rows: list[dict[str, Any]] = []
        selected_conflict_pks: list[str] = []

        if raw_comp_keys:
            seen_sel_pks: set[tuple[str, ...]] = set()
            all_known_pks = set(by_pk.keys())
            for raw_sel in raw_comp_keys:
                ok_s, sel_tup, err_s = _bind_selector_to_typed_pk(raw_sel)
                if not ok_s and err_s == "arity_mismatch_prefix_selector" and len(sel_tup) == 1:
                    prefix_hits = [pt for pt in all_known_pks if pt and pt[0] == sel_tup[0]]
                    if len(prefix_hits) == 0:
                        unmatched_selectors.append(raw_sel)
                    else:
                        # Never silently sum across multiple composite-key batches from a 1-part prefix!
                        ambiguous_selectors.append(
                            {"selector": raw_sel, "reason": "composite_pk_arity_mismatch", "matching_keys": [_format_pk_display(pt) for pt in sorted(prefix_hits)]}
                        )
                    continue
                if not ok_s:
                    unmatched_selectors.append(raw_sel)
                    continue
                if sel_tup in seen_sel_pks:
                    continue
                seen_sel_pks.add(sel_tup)
                pk_disp_s = _format_pk_display(sel_tup)
                if pk_disp_s in conflicting_pks_on_col:
                    selected_conflict_pks.append(pk_disp_s)
                elif sel_tup in resolved_by_pk:
                    selected_rows.append(resolved_by_pk[sel_tup])
                else:
                    unmatched_selectors.append(raw_sel)
        else:
            selected_conflict_pks = list(conflicting_pks_on_col)
            selected_rows = list(resolved_by_pk.values()) + unkeyed_local

        return {
            "selected_rows": selected_rows,
            "selected_conflict_pks": selected_conflict_pks,
            "unmatched_selectors": unmatched_selectors,
            "ambiguous_selectors": ambiguous_selectors,
            "conflict_resolutions": conflict_resolutions,
        }

    def _compute_source_precision_tolerance(
        s_row: dict[str, Any],
        comp_rows: list[dict[str, Any]],
        cname: str,
        explicit_tol: Any,
        agg_kind: str,
    ) -> Decimal:
        if explicit_tol is not None and str(explicit_tol).strip() != "":
            return Decimal(str(explicit_tol).strip())
        steps: list[Decimal] = []
        s_dp = s_row.get("source_decimal_places", {}).get(cname)
        if s_dp is not None:
            steps.append(Decimal(10) ** (-int(s_dp)))
        else:
            pub_s = str(s_row["values"].get(cname) or "")
            steps.append(Decimal(10) ** (-(len(pub_s.split(".", 1)[1]) if "." in pub_s else 0)))
        for cr in comp_rows:
            if cr["unrounded_decimals"].get(cname) is not None:
                c_dp = cr.get("source_decimal_places", {}).get(cname)
                if c_dp is not None:
                    steps.append(Decimal(10) ** (-int(c_dp)))
        coarsest_step = max(steps) if steps else Decimal("0.01")
        mult = Decimal(max(1, len(comp_rows))) if agg_kind == "sum" else Decimal("1")
        return (coarsest_step * Decimal("0.5") * mult) + Decimal("1e-12")

    explicit_sum_checks = list(spec.get("summary_checks") or [])
    checked_summary_pairs: set[tuple[str, int, str]] = set()
    seen_explicit_rule_sigs: set[str] = set()

    for idx_sc, sc_rule in enumerate(explicit_sum_checks, start=1):
        if not isinstance(sc_rule, dict):
            continue
        raw_sc_tid = str(sc_rule.get("table_id") or "").strip()
        if raw_sc_tid and raw_sc_tid != "*":
            ok_st, res_st, _ = resolve_table_id_reference(raw_sc_tid, ingest_bundle)
            sc_tid = res_st if (ok_st and res_st) else raw_sc_tid
        else:
            sc_tid = raw_sc_tid
        sc_lbl_raw = str(sc_rule.get("summary_label") or "total").strip()
        sc_lbl = sc_lbl_raw.lower()
        sc_src_row_filter = sc_rule.get("summary_source_row")
        raw_col_name = str(sc_rule.get("column") or "").strip()
        sc_col = alias_map.get(raw_col_name.lower(), raw_col_name)
        sc_agg = str(sc_rule.get("aggregation") or "sum").strip().lower()
        raw_comp_keys = list(sc_rule.get("component_keys") or [])
        rule_id_sc = str(sc_rule.get("rule_id") or f"summary_check_{idx_sc}")

        dedup_rule_sig = json.dumps(
            [sc_tid, sc_lbl, sc_src_row_filter, sc_col, sc_agg, raw_comp_keys, sc_rule.get("tolerance")],
            ensure_ascii=False,
            sort_keys=True,
        )
        if dedup_rule_sig in seen_explicit_rule_sigs:
            continue
        seen_explicit_rule_sigs.add(dedup_rule_sig)

        if sc_col not in ordered_canon_cols:
            aggregate_checks.append(
                {
                    "rule_id": rule_id_sc,
                    "table_id": sc_tid or "*",
                    "summary_source_row": None,
                    "summary_label": sc_lbl_raw,
                    "column": raw_col_name,
                    "aggregation": sc_agg,
                    "published_total": None,
                    "published_total_unrounded": None,
                    "computed_value": None,
                    "computed_detail_sum": None,
                    "abs_difference": None,
                    "tolerance_used": None,
                    "detail_non_null_rows": 0,
                    "detail_censored_or_missing_rows": 0,
                    "evaluation_status": "unmatched_summary_column",
                    "consistent_within_rounding": None,
                }
            )
            uncertainty_items.append(
                {
                    "issue_type": "unmatched_summary_check_column",
                    "rule_id": rule_id_sc,
                    "column": raw_col_name,
                    "detail": f"Summary check column '{raw_col_name}' does not match any canonical column.",
                }
            )
            continue

        matching_s_rows = [
            s_row
            for s_row in all_summary_rows_for_audit
            if (not sc_tid or sc_tid == "*" or s_row["table_id"] == sc_tid)
            and s_row["summary_label"].lower() == sc_lbl
            and (sc_src_row_filter is None or s_row["source_row"] == int(sc_src_row_filter))
        ]
        if not matching_s_rows:
            aggregate_checks.append(
                {
                    "rule_id": rule_id_sc,
                    "table_id": sc_tid or "*",
                    "summary_source_row": sc_src_row_filter,
                    "summary_label": sc_lbl_raw,
                    "column": sc_col,
                    "aggregation": sc_agg,
                    "published_total": None,
                    "published_total_unrounded": None,
                    "computed_value": None,
                    "computed_detail_sum": None,
                    "abs_difference": None,
                    "tolerance_used": None,
                    "detail_non_null_rows": 0,
                    "detail_censored_or_missing_rows": 0,
                    "evaluation_status": "unmatched_summary_row",
                    "consistent_within_rounding": None,
                }
            )
            uncertainty_items.append(
                {
                    "issue_type": "unmatched_summary_check_row",
                    "rule_id": rule_id_sc,
                    "table_id": sc_tid or "*",
                    "summary_label": sc_lbl_raw,
                    "column": sc_col,
                    "detail": f"Summary check label '{sc_lbl_raw}' matched 0 summary rows.",
                }
            )
            continue

        # Group matching summary rows by table to catch intra-table ambiguous duplicate summary labels
        s_rows_by_tid: dict[str, list[dict[str, Any]]] = {}
        for sr in matching_s_rows:
            s_rows_by_tid.setdefault(sr["table_id"], []).append(sr)

        for s_tid_grp, sr_list in s_rows_by_tid.items():
            if len(sr_list) > 1 and sc_src_row_filter is None:
                for sr_amb in sr_list:
                    checked_summary_pairs.add((sr_amb["table_id"], sr_amb["source_row"], sc_col))
                aggregate_checks.append(
                    {
                        "rule_id": rule_id_sc,
                        "table_id": s_tid_grp,
                        "summary_source_row": [r["source_row"] for r in sr_list],
                        "summary_label": sc_lbl_raw,
                        "column": sc_col,
                        "aggregation": sc_agg,
                        "published_total": None,
                        "published_total_unrounded": None,
                        "computed_value": None,
                        "computed_detail_sum": None,
                        "abs_difference": None,
                        "tolerance_used": None,
                        "detail_non_null_rows": 0,
                        "detail_censored_or_missing_rows": 0,
                        "evaluation_status": "ambiguous_summary_selector",
                        "consistent_within_rounding": None,
                    }
                )
                uncertainty_items.append(
                    {
                        "issue_type": "ambiguous_summary_selector",
                        "rule_id": rule_id_sc,
                        "table_id": s_tid_grp,
                        "summary_label": sc_lbl_raw,
                        "detail": f"Summary label '{sc_lbl_raw}' matched {len(sr_list)} rows in '{s_tid_grp}'; specify summary_source_row.",
                    }
                )
                continue

            s_row = sr_list[0]
            checked_summary_pairs.add((s_row["table_id"], s_row["source_row"], sc_col))
            pub_v = s_row["unrounded_decimals"].get(sc_col)
            pub_disp = str(s_row["values"].get(sc_col)) if s_row["values"].get(sc_col) is not None else None
            if pub_v is None:
                aggregate_checks.append(
                    {
                        "rule_id": rule_id_sc,
                        "table_id": s_row["table_id"],
                        "summary_source_row": s_row["source_row"],
                        "summary_label": s_row["summary_label"],
                        "column": sc_col,
                        "aggregation": sc_agg,
                        "published_total": None,
                        "published_total_unrounded": None,
                        "computed_value": None,
                        "computed_detail_sum": None,
                        "abs_difference": None,
                        "tolerance_used": None,
                        "detail_non_null_rows": 0,
                        "detail_censored_or_missing_rows": 0,
                        "evaluation_status": "unevaluable_missing_summary_value",
                        "consistent_within_rounding": None,
                    }
                )
                continue

            if sc_agg not in ("sum", "mean", "average", "weighted_mean", "count", "min", "max"):
                aggregate_checks.append(
                    {
                        "rule_id": rule_id_sc,
                        "table_id": s_row["table_id"],
                        "summary_source_row": s_row["source_row"],
                        "summary_label": s_row["summary_label"],
                        "column": sc_col,
                        "aggregation": sc_agg,
                        "published_total": pub_disp,
                        "published_total_unrounded": f"{pub_v:f}",
                        "computed_value": None,
                        "computed_detail_sum": None,
                        "abs_difference": None,
                        "tolerance_used": None,
                        "detail_non_null_rows": 0,
                        "detail_censored_or_missing_rows": 0,
                        "evaluation_status": f"unsupported_aggregation:{sc_agg}",
                        "consistent_within_rounding": None,
                    }
                )
                uncertainty_items.append(
                    {
                        "issue_type": "unsupported_summary_aggregation",
                        "rule_id": rule_id_sc,
                        "table_id": s_row["table_id"],
                        "column": sc_col,
                        "aggregation": sc_agg,
                        "detail": f"Unsupported summary_checks aggregation '{sc_agg}'.",
                    }
                )
                continue

            eff_scope = sc_tid if sc_tid else s_row["table_id"]
            comp_res = _resolve_scoped_components_for_column(eff_scope, sc_col, raw_comp_keys)
            cand_rows = comp_res["selected_rows"]
            unmatched_selectors = comp_res["unmatched_selectors"]
            ambiguous_selectors = comp_res["ambiguous_selectors"]
            selected_conflict_pks = comp_res["selected_conflict_pks"]

            if ambiguous_selectors:
                aggregate_checks.append(
                    {
                        "rule_id": rule_id_sc,
                        "table_id": s_row["table_id"],
                        "summary_source_row": s_row["source_row"],
                        "summary_label": s_row["summary_label"],
                        "column": sc_col,
                        "aggregation": sc_agg,
                        "published_total": pub_disp,
                        "published_total_unrounded": f"{pub_v:f}",
                        "computed_value": None,
                        "computed_detail_sum": None,
                        "abs_difference": None,
                        "tolerance_used": None,
                        "ambiguous_component_selectors": ambiguous_selectors,
                        "detail_non_null_rows": 0,
                        "detail_censored_or_missing_rows": len(ambiguous_selectors),
                        "evaluation_status": "ambiguous_component_selector",
                        "consistent_within_rounding": None,
                    }
                )
                uncertainty_items.append(
                    {
                        "issue_type": "ambiguous_component_selector",
                        "rule_id": rule_id_sc,
                        "table_id": s_row["table_id"],
                        "column": sc_col,
                        "ambiguous_selectors": ambiguous_selectors,
                        "detail": f"Component selector arity mismatch on composite primary key {pk_cols}.",
                    }
                )
                continue

            if selected_conflict_pks:
                aggregate_checks.append(
                    {
                        "rule_id": rule_id_sc,
                        "table_id": s_row["table_id"],
                        "summary_source_row": s_row["source_row"],
                        "summary_label": s_row["summary_label"],
                        "column": sc_col,
                        "aggregation": sc_agg,
                        "published_total": pub_disp,
                        "published_total_unrounded": f"{pub_v:f}",
                        "computed_value": None,
                        "computed_detail_sum": None,
                        "abs_difference": None,
                        "tolerance_used": None,
                        "conflicting_component_keys": selected_conflict_pks,
                        "unmatched_component_keys": unmatched_selectors,
                        "detail_non_null_rows": 0,
                        "detail_censored_or_missing_rows": len(unmatched_selectors),
                        "evaluation_status": "unevaluable_component_pk_conflict",
                        "consistent_within_rounding": None,
                    }
                )
                continue

            weight_col_raw = sc_rule.get("weight_column")
            weight_col = alias_map.get(str(weight_col_raw).lower(), str(weight_col_raw)) if weight_col_raw else None
            if sc_agg == "weighted_mean" and (not weight_col or weight_col not in ordered_canon_cols):
                aggregate_checks.append(
                    {
                        "rule_id": rule_id_sc,
                        "table_id": s_row["table_id"],
                        "summary_source_row": s_row["source_row"],
                        "summary_label": s_row["summary_label"],
                        "column": sc_col,
                        "aggregation": sc_agg,
                        "published_total": pub_disp,
                        "published_total_unrounded": f"{pub_v:f}",
                        "computed_value": None,
                        "computed_detail_sum": None,
                        "abs_difference": None,
                        "tolerance_used": None,
                        "detail_non_null_rows": 0,
                        "detail_censored_or_missing_rows": 0,
                        "evaluation_status": "unevaluable_missing_weight_column",
                        "consistent_within_rounding": None,
                    }
                )
                continue

            vals: list[Decimal] = []
            weights: list[Decimal] = []
            missing_or_censored_details: list[dict[str, Any]] = []
            for cr in cand_rows:
                cv = cr["unrounded_decimals"].get(sc_col)
                if cv is None:
                    missing_or_censored_details.append(
                        {"record_id": cr["record_id"], "primary_key": cr["primary_key"], "status": cr["statuses"].get(sc_col)}
                    )
                elif sc_agg == "weighted_mean" and weight_col:
                    wv = cr["unrounded_decimals"].get(weight_col)
                    if wv is None or wv < 0:
                        missing_or_censored_details.append(
                            {"record_id": cr["record_id"], "primary_key": cr["primary_key"], "status": "missing_or_negative_weight"}
                        )
                    else:
                        vals.append(cv)
                        weights.append(wv)
                else:
                    vals.append(cv)

            miss_cnt = len(missing_or_censored_details) + len(unmatched_selectors)
            if not vals or (sc_agg == "weighted_mean" and sum(weights, Decimal("0")) == 0):
                aggregate_checks.append(
                    {
                        "rule_id": rule_id_sc,
                        "table_id": s_row["table_id"],
                        "summary_source_row": s_row["source_row"],
                        "summary_label": s_row["summary_label"],
                        "column": sc_col,
                        "aggregation": sc_agg,
                        "published_total": pub_disp,
                        "published_total_unrounded": f"{pub_v:f}",
                        "computed_value": None,
                        "computed_detail_sum": None,
                        "abs_difference": None,
                        "tolerance_used": None,
                        "detail_non_null_rows": 0,
                        "detail_censored_or_missing_rows": miss_cnt,
                        "missing_or_censored_components": missing_or_censored_details,
                        "unmatched_component_keys": unmatched_selectors,
                        "evaluation_status": "unevaluable_no_quantitative_components",
                        "consistent_within_rounding": None,
                    }
                )
                continue

            if sc_agg in ("mean", "average"):
                comp_v = sum(vals, Decimal("0")) / Decimal(len(vals))
            elif sc_agg == "weighted_mean":
                w_sum = sum(weights, Decimal("0"))
                comp_v = sum((v * w for v, w in zip(vals, weights)), Decimal("0")) / w_sum
            elif sc_agg == "count":
                comp_v = Decimal(len(vals))
            elif sc_agg == "min":
                comp_v = min(vals)
            elif sc_agg == "max":
                comp_v = max(vals)
            else:
                comp_v = sum(vals, Decimal("0"))

            diff = (comp_v - pub_v).copy_abs()
            tol = _compute_source_precision_tolerance(s_row, cand_rows, sc_col, sc_rule.get("tolerance"), sc_agg)

            cspec_sc = columns_spec.get(sc_col, {})
            col_min_b = cspec_sc.get("min_value")
            col_qc_p = str(cspec_sc.get("qc_violation_policy") or default_qc_policy)
            col_has_retained_neg_or_violation = any(
                (r["unrounded_decimals"].get(sc_col) is not None and r["unrounded_decimals"][sc_col] < 0)
                or (r["unrounded_censor_limits"].get(sc_col) is not None and r["unrounded_censor_limits"][sc_col] < 0)
                for r in staged_detail_rows
            ) or any(qf.get("column") == sc_col and qf.get("rule_type") == "physical_or_dictionary_bound" for qf in qc_findings)
            # Only trust nonnegative lower-bound shortcut when domain declares >= 0 AND no retained negatives/bound violations exist!
            strictly_enforced_nonneg = (
                sc_agg == "sum"
                and col_min_b is not None
                and Decimal(str(col_min_b)) >= 0
                and (col_qc_p in ("exclude_row", "nullify_invalid") or not col_has_retained_neg_or_violation)
                and not any(v < 0 for v in vals)
            )

            if miss_cnt == 0:
                matches_opt: bool | None = diff <= tol
                eval_st = "verified_consistent" if matches_opt else "discrepancy_detected"
            elif strictly_enforced_nonneg and (comp_v - pub_v) > tol:
                matches_opt = False
                eval_st = "partial_sum_exceeds_published_total"
            else:
                matches_opt = None
                eval_st = "incomplete_strata"

            aggregate_checks.append(
                {
                    "rule_id": rule_id_sc,
                    "table_id": s_row["table_id"],
                    "summary_source_row": s_row["source_row"],
                    "summary_label": s_row["summary_label"],
                    "column": sc_col,
                    "aggregation": sc_agg,
                    "component_record_ids": [r["record_id"] for r in cand_rows],
                    "missing_or_censored_components": missing_or_censored_details,
                    "unmatched_component_keys": unmatched_selectors,
                    "conflict_resolutions": comp_res["conflict_resolutions"],
                    "published_total": pub_disp,
                    "published_total_unrounded": f"{pub_v:f}",
                    "computed_value": f"{comp_v:f}",
                    "computed_detail_sum": f"{comp_v:f}",
                    "abs_difference": f"{diff:f}",
                    "tolerance_used": f"{tol:f}",
                    "detail_non_null_rows": len(vals),
                    "detail_censored_or_missing_rows": miss_cnt,
                    "evaluation_status": eval_st,
                    "consistent_within_rounding": matches_opt,
                }
            )
            if matches_opt is False:
                qc_findings.append(
                    {
                        "record_id": s_row["record_id"],
                        "table_id": s_row["table_id"],
                        "source_row": s_row["source_row"],
                        "primary_key": s_row["primary_key"],
                        "column": sc_col,
                        "rule_id": rule_id_sc,
                        "rule_type": "aggregate_total_discrepancy",
                        "raw_value": pub_disp,
                        "evaluated_value": f"{comp_v:f}",
                        "action": "reported_never_imputed",
                        "detail": f"Explicit summary check [{rule_id_sc}] '{s_row['summary_label']}' ({pub_disp}) != {sc_agg}({comp_v:f}); diff={diff:f}, tol={tol:f}.",
                    }
                )

    # Automatic `Total` checks ONLY evaluate columns where `aggregation_rule == 'sum'` is explicitly declared!
    additive_labels = {"total", "totals", "grand total", "sum", "合计", "总计", "总和"}
    for s_row in all_summary_rows_for_audit:
        s_lbl_low = s_row["summary_label"].lower()
        if s_lbl_low not in additive_labels:
            if not any(t_id == s_row["table_id"] and s_r == s_row["source_row"] for t_id, s_r, _ in checked_summary_pairs):
                aggregate_checks.append(
                    {
                        "rule_id": f"auto_subtotal_scope_guard:{s_row['table_id']}#row{s_row['source_row']}",
                        "table_id": s_row["table_id"],
                        "summary_source_row": s_row["source_row"],
                        "summary_label": s_row["summary_label"],
                        "column": "*",
                        "evaluation_status": "unevaluable_without_explicit_subtotal_scope",
                        "consistent_within_rounding": None,
                    }
                )
            continue

        tid = s_row["table_id"]
        for cname in ordered_canon_cols:
            if (tid, s_row["source_row"], cname) in checked_summary_pairs:
                continue
            pub_total = s_row["unrounded_decimals"].get(cname)
            if pub_total is None:
                continue
            pub_disp_auto = str(s_row["values"].get(cname)) if s_row["values"].get(cname) is not None else None
            cspec = columns_spec.get(cname, {})
            agg_rule = str(cspec.get("aggregation_rule") or "auto").lower()

            # Do NOT assume generic extensive units imply non-overlapping additive strata without declared `aggregation_rule == 'sum'`!
            if agg_rule != "sum":
                continue

            comp_res_auto = _resolve_scoped_components_for_column(tid, cname, [])
            cand_rows_auto = comp_res_auto["selected_rows"]
            if not cand_rows_auto and not comp_res_auto["selected_conflict_pks"]:
                continue

            if comp_res_auto["selected_conflict_pks"]:
                aggregate_checks.append(
                    {
                        "rule_id": f"auto_sum:{tid}:{cname}",
                        "table_id": tid,
                        "summary_source_row": s_row["source_row"],
                        "summary_label": s_row["summary_label"],
                        "column": cname,
                        "aggregation": "sum",
                        "conflicting_component_keys": comp_res_auto["selected_conflict_pks"],
                        "published_total": pub_disp_auto,
                        "published_total_unrounded": f"{pub_total:f}",
                        "computed_detail_sum": None,
                        "abs_difference": None,
                        "tolerance_used": None,
                        "detail_non_null_rows": 0,
                        "detail_censored_or_missing_rows": 0,
                        "evaluation_status": "unevaluable_intra_table_pk_conflict",
                        "consistent_within_rounding": None,
                    }
                )
                continue

            detail_vals = [r["unrounded_decimals"][cname] for r in cand_rows_auto if r["unrounded_decimals"].get(cname) is not None]
            missing_details = [
                {"record_id": r["record_id"], "primary_key": r["primary_key"], "status": r["statuses"].get(cname)}
                for r in cand_rows_auto
                if r["unrounded_decimals"].get(cname) is None
            ]
            missing_in_detail = len(missing_details)
            if not detail_vals:
                continue
            comp_sum = sum(detail_vals, Decimal("0"))
            diff = (comp_sum - pub_total).copy_abs()
            tol = _compute_source_precision_tolerance(s_row, cand_rows_auto, cname, None, "sum")
            col_min_b = cspec.get("min_value")
            col_qc_p = str(cspec.get("qc_violation_policy") or default_qc_policy)
            col_has_retained_neg_auto = any(
                (r["unrounded_decimals"].get(cname) is not None and r["unrounded_decimals"][cname] < 0)
                or (r["unrounded_censor_limits"].get(cname) is not None and r["unrounded_censor_limits"][cname] < 0)
                for r in staged_detail_rows
            ) or any(qf.get("column") == cname and qf.get("rule_type") == "physical_or_dictionary_bound" for qf in qc_findings)
            strictly_nonneg = (
                col_min_b is not None
                and Decimal(str(col_min_b)) >= 0
                and (col_qc_p in ("exclude_row", "nullify_invalid") or not col_has_retained_neg_auto)
                and not any(v < 0 for v in detail_vals)
            )

            if missing_in_detail == 0:
                matches_opt = diff <= tol
                eval_status = "verified_consistent" if matches_opt else "discrepancy_detected"
            elif strictly_nonneg and (comp_sum - pub_total) > tol:
                matches_opt = False
                eval_status = "partial_sum_exceeds_published_total"
            else:
                matches_opt = None
                eval_status = "incomplete_strata"

            aggregate_checks.append(
                {
                    "rule_id": f"auto_sum:{tid}:{cname}",
                    "table_id": tid,
                    "summary_source_row": s_row["source_row"],
                    "summary_label": s_row["summary_label"],
                    "column": cname,
                    "aggregation": "sum",
                    "component_record_ids": [r["record_id"] for r in cand_rows_auto],
                    "missing_or_censored_components": missing_details,
                    "conflict_resolutions": comp_res_auto["conflict_resolutions"],
                    "published_total": pub_disp_auto,
                    "published_total_unrounded": f"{pub_total:f}",
                    "computed_value": f"{comp_sum:f}",
                    "computed_detail_sum": f"{comp_sum:f}",
                    "abs_difference": f"{diff:f}",
                    "tolerance_used": f"{tol:f}",
                    "detail_non_null_rows": len(detail_vals),
                    "detail_censored_or_missing_rows": missing_in_detail,
                    "evaluation_status": eval_status,
                    "consistent_within_rounding": matches_opt,
                }
            )
            if matches_opt is False:
                qc_findings.append(
                    {
                        "record_id": s_row["record_id"],
                        "table_id": tid,
                        "source_row": s_row["source_row"],
                        "primary_key": s_row["primary_key"],
                        "column": cname,
                        "rule_id": f"auto_sum:{tid}:{cname}",
                        "rule_type": "aggregate_total_discrepancy",
                        "raw_value": pub_disp_auto,
                        "evaluated_value": f"{comp_sum:f}",
                        "action": "reported_never_imputed",
                        "detail": f"Published '{s_row['summary_label']}' ({pub_disp_auto}) != sum of detail strata ({comp_sum:f}); diff={diff:f}, tol={tol:f}.",
                    }
                )
                uncertainty_items.append(
                    {
                        "issue_type": "aggregate_total_discrepancy",
                        "table_id": tid,
                        "source_row": s_row["source_row"],
                        "column": cname,
                        "detail": f"Published total {pub_disp_auto} differs from component sum {comp_sum:f} by {diff:f}.",
                    }
                )

    active_output_cols = [
        c for c in ordered_canon_cols if c.lower() not in unit_helper_cols or not parse_bool_token(columns_spec.get(c, {}).get("drop_helper"), False)
    ]
    companion_cols_meta: list[dict[str, str]] = []
    if emit_flags:
        for cname in active_output_cols:
            if cname in pk_cols:
                continue
            statuses_seen = {r["statuses"].get(cname, "valid") for r in final_detail_rows}
            has_special_status = bool(
                statuses_seen & {"not_detected", "below_detection_limit", "above_quantification_limit", "invalid_fault"}
            )
            has_censor_any = any(
                (r["censor_limits"].get(cname) is not None) or (cname in r.get("censor_meta", {}))
                for r in final_detail_rows
            )
            has_disp = any(r["dispersions"].get(cname) is not None for r in final_detail_rows)
            if has_special_status or (
                columns_spec.get(cname, {}).get("type") in ("numeric", "float", "decimal", "number", "integer", "int")
                and ("missing_entry" in statuses_seen and "true_zero" in statuses_seen)
            ):
                companion_cols_meta.append({"base_col": cname, "col_name": f"{cname}__status", "kind": "status"})
            if has_censor_any:
                companion_cols_meta.append({"base_col": cname, "col_name": f"{cname}__censor_limit", "kind": "censor_limit"})
            if has_disp:
                companion_cols_meta.append({"base_col": cname, "col_name": f"{cname}__dispersion", "kind": "dispersion"})

    effective_spec = copy.deepcopy(spec)
    effective_spec["columns"] = columns_spec
    retained_flagged_summaries = sum(1 for r in final_detail_rows if r.get("is_summary_row"))
    published_output_rows_cnt = len(final_detail_rows)
    analytical_detail_rows_cnt = published_output_rows_cnt - retained_flagged_summaries

    # Build complete `table_coverage` accounting across 100% of discovered tables in `table_inventory`!
    pub_by_tid: dict[str, int] = {}
    detail_by_tid: dict[str, int] = {}
    for r in final_detail_rows:
        pub_by_tid[r["table_id"]] = pub_by_tid.get(r["table_id"], 0) + 1
        if not r.get("is_summary_row"):
            detail_by_tid[r["table_id"]] = detail_by_tid.get(r["table_id"], 0) + 1
    sep_sum_by_tid: dict[str, int] = {}
    for r in separated_summary_rows:
        sep_sum_by_tid[r["table_id"]] = sep_sum_by_tid.get(r["table_id"], 0) + 1
    exc_qc_by_tid: dict[str, int] = {}
    for r in excluded_qc_rows:
        exc_qc_by_tid[r["table_id"]] = exc_qc_by_tid.get(r["table_id"], 0) + 1

    table_coverage_records: list[dict[str, Any]] = []
    for inv_t in ingest_bundle.get("table_inventory", []):
        tid = inv_t["table_id"]
        s_role = str(inv_t.get("suggested_role") or "")
        if not inv_t.get("included_in_loaded_tables", True) or s_role.startswith("rule_"):
            op_used = "rule_only"
            rat_used = f"ingested_as_rule_or_workorder_table({s_role})"
        else:
            plan_rec = confirmed_table_plan.get(tid, {"operation": "excluded", "rationale": "unplanned"})
            op_used = plan_rec["operation"]
            rat_used = plan_rec["rationale"]

        j_st = join_stats_by_right_tid.get(tid, {})
        ing_rows = int(inv_t.get("row_count", 0)) if op_used == "append" else 0
        table_coverage_records.append(
            {
                "table_id": tid,
                "display_id": inv_t.get("display_id", tid),
                "source_path": inv_t.get("source_path"),
                "relative_source_path": inv_t.get("relative_source_path"),
                "suggested_role": s_role,
                "role_reasons": inv_t.get("role_reasons", []),
                "confirmed_operation": op_used,
                "selection_rationale": rat_used,
                "raw_rows": int(inv_t.get("row_count", 0)),
                "rejected_malformed_rows": int(inv_t.get("rejected_malformed_rows", 0)),
                "ingested_rows": ing_rows,
                "published_output_rows": pub_by_tid.get(tid, 0),
                "analytical_detail_rows": detail_by_tid.get(tid, 0),
                "dropped_duplicate_rows": dropped_dup_ids_by_table.get(tid, 0),
                "separated_summary_rows": sep_sum_by_tid.get(tid, 0),
                "excluded_qc_rows": exc_qc_by_tid.get(tid, 0),
                "matched_right_rows": j_st.get("matched_right_rows", 0),
                "unmatched_right_rows": j_st.get("unmatched_right_rows", 0),
                "enriched_left_rows": j_st.get("enriched_left_rows", 0),
            }
        )

    return {
        "spec_applied": effective_spec,
        "primary_key": pk_cols,
        "canonical_columns": active_output_cols,
        "companion_columns": companion_cols_meta,
        "selected_append_tables": append_tables,
        "raw_snapshot_records": raw_snapshot_records,
        "table_coverage": table_coverage_records,
        "quarantined_rows": list(ingest_bundle.get("quarantined_rows", [])),
        "cleaned_rows": final_detail_rows,
        "separated_summary_rows": separated_summary_rows,
        "excluded_qc_rows": excluded_qc_rows,
        "row_accounting": {
            "raw_data_rows_total": raw_data_rows_total,
            "dropped_empty_or_repeated_header_rows": dropped_empty_or_header_rows_total,
            "rejected_malformed_rows": rejected_malformed_rows_total,
            "published_output_rows": published_output_rows_cnt,
            "analytical_detail_rows": analytical_detail_rows_cnt,
            "cleaned_detail_rows": published_output_rows_cnt,
            "retained_flagged_summary_rows": retained_flagged_summaries,
            "dropped_exact_duplicates": dropped_exact_duplicates,
            "dropped_near_duplicates": dropped_near_duplicates,
            "dropped_conflict_resolved_duplicates": dropped_conflict_resolved_duplicates,
            "separated_summary_rows": len(separated_summary_rows),
            "excluded_qc_rows": len(excluded_qc_rows),
        },
        "schema_alignment": schema_alignment,
        "cell_provenance_ledger": cell_ledger,
        "conversion_ledger": conversion_ledger,
        "duplicate_resolution": duplicate_groups,
        "aggregate_checks": aggregate_checks,
        "qc_findings": qc_findings,
        "uncertainty": uncertainty_items,
    }

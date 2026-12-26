#!/usr/bin/env python3
"""Minimal example plotting script providing make_figure()."""
import matplotlib.pyplot as plt
import numpy as np


def make_figure():
    fig, ax = plt.subplots(figsize=(7.5, 5.5))
    x = np.linspace(0.0, 6.0, 120)
    y = np.exp(-0.25 * x) * np.sin(2.0 * np.pi * x)
    ax.fill_between(x, y - 0.15, y + 0.15, color="#4c78a8", alpha=0.25, label="95% CI 置信区间")
    ax.plot(x, y, color="#e45756", lw=0.4, label="Damped Response α(t)")
    ax.set_xlabel("Time t (ms) — 时间")
    ax.set_ylabel("Amplitude ΔU (±10⁻³ V)")
    ax.set_title("阻尼振荡响应 (−10 ℃ ~ +50 ℃)")
    ax.legend(bbox_to_anchor=(1.02, 1.0), loc="upper left")
    return fig

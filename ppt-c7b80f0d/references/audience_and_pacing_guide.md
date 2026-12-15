# Audience Adaptation, Pacing & Assertion-Evidence Blueprint (v3.0)

## 1. Narrative Slot Reservation by Talk Duration & Slide Budget

Always obey frozen `exact_slide_count` or `[min_slides, max_slides]` from `case.json` / `task.md` first (`task_summary.json -> frozen_constraints`). Within budget `N`, reserve slots so the **primary empirical result** is never evicted:

| Talk Archetype | Budget | Reserved Slot Structure | Pacing & Framing Focus |
|---|---|---|---|
| **Ultra-Short / Flash Talk** | 3–5 min (`4` slides) | `1` Cover · `1` Problem & Core Mechanism · `1` **Primary Empirical Result (`Fig`/`Table`)** · `1` Scope & Takeaways | Integer `allocated_seconds` sum to exact `round(duration * 60)`; figure-dominant result slide with verbatim units. |
| **Short Conference Pitch** | 5–7 min (`5–7` slides) | `1` Cover · `1` Problem & Gap · `1` Core Method (`schematic`) · `1–2` Empirical Results · `1` Limitations & Takeaways | Fast problem hook; clear separation between method schematic and measured benchmark gains. |
| **Standard Peer Conference** | 10–12 min (`8–11` slides) | `1` Cover · `1` Problem & Baseline Gap · `2` Method & Mechanism · `1` Setup · `2–3` Main Results & Ablation · `1` Limitations · `1` Conclusions | Exact conditions (`n`, hardware/context cap), explicit baseline citations (`[N]`), error bars (`±`), and `p`-values. |
| **Thesis Defense / Review** | 15–20 min (`12–16` slides) | `1` Cover · `2` Motivation & Formulation · `3` Method · `1` Setup · `4–5` Results, Ablation & Error Analysis · `1–2` Limitations · `1` Summary | Full assumption boundaries, failure cases, and strict demarcation of own empirical results vs. prior work or simulation. |

---

## 2. Assertion-Evidence & Quantitative Attribution Rules

| Failure Mode to Avoid | Required v3.0 Practice |
|---|---|
| Generic noun title (`"Results"`, `"实验分析"`) | Verifiable assertion headline (`"关键实测结果：DCSA 在 64k 序列下将延迟降低 38.4%（Fig. 2）"`) |
| Stripping minus signs or altering scientific exponents (`-12 ms` -> `12 ms`, `-3.4e-4` -> `-3.4`) | Preserve exact sign, exponent, unit, and qualifying condition (`延迟变化 -12.0 ms`, `梯度漂移 -3.4e-4`) |
| Reusing a number from another metric/row or another document (`Fig. 1` collision) | Bind `doc_XX::Fig. Y` and verify `(value, unit, metric_name, condition_or_method, doc_id)` via `query-evidence` |
| Presenting `Fig. 1` schematic or a hyperparameter setup table as empirical proof | Classify `schematic_conceptual` (`[方法/机理示意图]`), `setup_or_taxonomy` (`[实验配置/分类表]`), `mixed_comparison` (`[基线与本文对比]`), and `experimental_data` (`[论文实测数据]`) accurately |
| Speaker notes repeating slide bullets verbatim | 3-part spoken walkthrough (`transition_hook`, `core_explanation`, `qa_backup`) with `Jaccard < 0.45` while keeping necessary method/metric names |

---

## 3. Starting-Deck & Two-PPTX Re-Templating Checklist

1. Inspect `task_summary.json` and `starting_deck_diagnosis.json` (`shape_inventory`, `charts`, `groups`, `tables`, `detected_defects`).
2. Choose per-slide `operation` deliberately:
   - `"keep"` + `"source_slide_number"`: retain curated charts/groups/merged tables and notes intact (cannot reuse the same `source_slide_number` twice).
   - `"edit_in_place"` + `"source_slide_number"`: supply explicit `target_shape_id` (supports grouped children via `source_shape_to_dest_map`) or `target_placeholder_idx`; add `"clear_bullets": true` only when clearing text, and `"replace_target_shape_id"` when replacing a visual.
   - `"add"`: compile new slides directly on target master/layout placeholders.

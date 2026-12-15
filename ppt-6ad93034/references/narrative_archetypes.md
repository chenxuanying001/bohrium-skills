# Academic Narrative Archetypes, Audience Adaptation & Time-Budget Rules

## 1. Audience Adaptation Matrix

| Audience (`meta.audience`) | Primary Listener Concern | Slide Emphasis & Trade-off | Max Bullets / Slide | Recommended Speaking Pace |
| :--- | :--- | :--- | :--- | :--- |
| **`group_meeting`** (课题组组会) | Experimental details, negative ablations, reproducibility, next debugging steps | Include `experimental_setup`, dataset/hyperparameter specifics, failure cases, and open bottlenecks | `<= 5` | ~200 CJK chars/min (~125 EN words/min) |
| **`thesis_defense`** (开题/中期/学位答辩) | Research systematicity, methodological rigor, completeness of evidence, honest limitations | Clear problem gap -> method design -> main benchmark -> component ablations -> explicit boundary conditions | `<= 4` | ~190 CJK chars/min (~118 EN words/min) |
| **`grant_review`** (基金申请/项目评审) | Bottleneck urgency, core novelty, preliminary feasibility evidence, risk mitigation | Lead with high-stakes bottleneck & quantitative milestone gain; merge micro-implementation details | `<= 4` | ~185 CJK chars/min (~115 EN words/min) |
| **`conference_talk`** (学术会议同行报告) | One memorable insight, clean mechanism diagram, headline gain over SOTA, key ablation | High visual-to-text ratio; 1 claim + 1 primary chart/diagram on method and result pages | `<= 4` | ~195 CJK chars/min (~120 EN words/min) |

---

## 2.Assertion-Evidence Headline Transformation Rules

Never use passive topic labels on content slides (`slide_number > 1`). State the **verified scientific claim + primary verbatim number**:

- **Bad (Topic Noun)**: `实验结果` / `Experimental Results`
- **Good (Assertion-Evidence)**: `BlockSparse 在 L = 4096 下准确率达 91.4%（+2.8%），推理延迟降至 1.42 ms`
- **Bad (Topic Noun)**: `消融实验` / `Ablation Study`
- **Good (Assertion-Evidence)**: `去除动态路由与局部窗口分别导致准确率下降 1.7% 与 3.2%，证实双机制协同必要`
- **Bad (Topic Noun)**: `局限性` / `Limitations`
- **Good (Assertion-Evidence)**: `适用边界：当序列长度 L < 512 时 0.18 ms 路由调度开销抵消稀疏加速收益`

---

## 3. Canonical Slide-Count Allocations

- **5 Slides (5–6 min)**: `1. Title` -> `2. Motivation & Bottleneck` -> `3. Core Method & Architecture` -> `4. Headline Experimental Gain` -> `5. Limitations & Takeaway`
- **6 Slides (7–9 min)**: `1. Title` -> `2. Motivation & Gap` -> `3. Method & Diagram` -> `4. Main Results (Chart)` -> `5. Ablation / Comparison (Table or Chart)` -> `6. Limitations & Conclusion`
- **8 Slides (10–12 min)**: `1. Title` -> `2. Problem & Prior Limits` -> `3. Method Overview` -> `4. Key Mechanism / Formulation` -> `5. Experimental Setup & Baselines` -> `6. Primary Results` -> `7. Ablation Analysis` -> `8. Limitations & Conclusion`
- **10–12 Slides (15–18 min)**: Expand `Primary Results` into 2–3 orthogonal evaluation questions (e.g., accuracy vs. latency/scaling vs. case study) while keeping **one core claim per slide**.

---

## 4. Bilingual (`ZH <-> EN`) & Cross-Audience Rewriting Rules

When translating or switching audience on an existing deck:
1. **Invariant Scientific Tokens**: Keep model names, mathematical variables (`L = 4096`, `k = 8`, `p < 0.001`), units (`ms`, `GB`, `dB`, `%`), citation IDs (`Fig. 2`, `Table 1`), and all numeric values **100% verbatim**.
2. **Non-Redundant Oral Notes**: Speaker notes must provide spoken framing (e.g., *"Looking at the horizontal axis of Figure 2..."*, *"Reviewers often ask why L < 512 behaves differently..."*) with 3-gram Jaccard similarity `< 0.65` relative to on-slide bullets.

# Illustrative Synthetic Source Notes (`[ILLUSTRATIVE EXAMPLE ONLY]`)

## Abstract & Main Table
Across `n = 50` validation trials on edge sensor streams:
- `Baseline-A` achieves `84.2 ± 0.5%` validation accuracy.
- `Method-B` achieves `89.6 ± 0.4%` validation accuracy (`+5.4` percentage points gain over `Baseline-A`) while reducing peak activation memory by `38.5%`.

## Section 4: Limitations
Net latency speedup holds when input channels `>= 16`. Below `16` channels, gate mask indexing introduces `0.12 ms` net dispatch overhead.

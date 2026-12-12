# Accuracy Benchmark: GradeForge Human-Marked Ground Truth Suite v1

| Setup | Model | OCR Mode | Q Exact % | Within ±1m | Q MAE | Mark-Pt Acc | Total (Pred / GT / Max) | Time (s) | Cost (USD) |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| qwen3-vl-2b (HybridVision) | `local_vlm:qwen3-vl-2b` | `hybrid_multimodal` | 0.0% | 0.0% | 2.25 | 47.1% | 4 / 13 / 17 | 228.7s | $0.0000 |

## Per-Question Breakdown — qwen3-vl-2b (HybridVision) (`local_vlm:qwen3-vl-2b` · `hybrid_multimodal`)

| Script | Question | Ground Truth | Predicted | Delta | Exact |
| :--- | :--- | ---: | ---: | ---: | :---: |
| `T01_FP1_Q1` | `Q1` | 3/4 | 1/4 | -2 | NO |
| `T06_FP1_Q9` | `Q9` | 4/5 | 1/5 | -3 | NO |
| `T09_GRAPH_CURVE` | `Q1` | 3/4 | 1/4 | -2 | NO |
| `T10_MATCHING_LINES` | `Q1` | 3/4 | 1/4 | -2 | NO |

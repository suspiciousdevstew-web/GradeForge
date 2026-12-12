# Accuracy & Token-Savings Benchmark: GradeForge Human-Marked Ground Truth Suite v1

| Setup | Model | OCR Mode | Q Exact % | Within ±1m | Q MAE | Mark-Pt Acc | Total (Pred / GT / Max) | Cloud In Tok | Cloud Imgs | Time (s) | Cost (USD) |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| deepseek-flash (OnDeviceHybridVLM+Mod2) | `deepseek:deepseek-flash` | `on_device_hybrid_vlm` | 50.0% | 65.0% | 1.70 | 56.4% | 30 / 62 / 78 | 163,002 | 0 | 1044.5s | $0.1597 |
| deepseek-flash (OnDeviceMultiOCR+CV+Mod2) | `deepseek:deepseek-flash` | `on_device_ensemble_cv` | 65.0% | 70.0% | 1.25 | 68.0% | 39 / 62 / 78 | 128,963 | 0 | 676.0s | $0.1347 |

## Per-Question Breakdown — deepseek-flash (OnDeviceHybridVLM+Mod2) (`deepseek:deepseek-flash` · `on_device_hybrid_vlm`)

| Script | Question | Ground Truth | Predicted | Delta | Exact |
| :--- | :--- | ---: | ---: | ---: | :---: |
| `T01_FP1_Q1` | `Q1` | 3/4 | 2/4 | -1 | NO |
| `T02_FP1_Q3` | `Q3(a)` | 4/4 | 3/4 | -1 | NO |
| `T02_FP1_Q3` | `Q3(b)` | 2/3 | 2/3 | 0 | YES |
| `T03_FP1_Q4` | `Q4(i)` | 4/4 | 0/4 | -4 | NO |
| `T03_FP1_Q4` | `Q4(ii)` | 4/4 | 0/4 | -4 | NO |
| `T04_FP1_Q6` | `Q6(a)` | 2/2 | 2/2 | 0 | YES |
| `T04_FP1_Q6` | `Q6(b)` | 4/4 | 4/4 | 0 | YES |
| `T04_FP1_Q6` | `Q6(c)` | 0/2 | 0/2 | 0 | YES |
| `T04_FP1_Q6` | `Q6(d)` | 2/2 | 2/2 | 0 | YES |
| `T05_FP1_Q8` | `Q8(a)` | 0/1 | 0/1 | 0 | YES |
| `T05_FP1_Q8` | `Q8(b)` | 4/4 | 4/4 | 0 | YES |
| `T05_FP1_Q8` | `Q8(c)` | 8/8 | 0/8 | -8 | NO |
| `T06_FP1_Q9` | `Q9` | 4/5 | 4/5 | 0 | YES |
| `T07_FP2_Q5` | `Q5(a)` | 4/4 | 0/4 | -4 | NO |
| `T07_FP2_Q5` | `Q5(b)` | 5/6 | 0/6 | -5 | NO |
| `T08_FP2_Q8` | `Q8(a)` | 3/3 | 0/3 | -3 | NO |
| `T08_FP2_Q8` | `Q8(b)` | 3/5 | 0/5 | -3 | NO |
| `T08_FP2_Q8` | `Q8(c)` | 0/5 | 0/5 | 0 | YES |
| `T09_GRAPH_CURVE` | `Q1` | 3/4 | 4/4 | +1 | NO |
| `T10_MATCHING_LINES` | `Q1` | 3/4 | 3/4 | 0 | YES |

## Per-Question Breakdown — deepseek-flash (OnDeviceMultiOCR+CV+Mod2) (`deepseek:deepseek-flash` · `on_device_ensemble_cv`)

| Script | Question | Ground Truth | Predicted | Delta | Exact |
| :--- | :--- | ---: | ---: | ---: | :---: |
| `T01_FP1_Q1` | `Q1` | 3/4 | 3/4 | 0 | YES |
| `T02_FP1_Q3` | `Q3(a)` | 4/4 | 4/4 | 0 | YES |
| `T02_FP1_Q3` | `Q3(b)` | 2/3 | 0/3 | -2 | NO |
| `T03_FP1_Q4` | `Q4(i)` | 4/4 | 4/4 | 0 | YES |
| `T03_FP1_Q4` | `Q4(ii)` | 4/4 | 4/4 | 0 | YES |
| `T04_FP1_Q6` | `Q6(a)` | 2/2 | 2/2 | 0 | YES |
| `T04_FP1_Q6` | `Q6(b)` | 4/4 | 4/4 | 0 | YES |
| `T04_FP1_Q6` | `Q6(c)` | 0/2 | 0/2 | 0 | YES |
| `T04_FP1_Q6` | `Q6(d)` | 2/2 | 2/2 | 0 | YES |
| `T05_FP1_Q8` | `Q8(a)` | 0/1 | 0/1 | 0 | YES |
| `T05_FP1_Q8` | `Q8(b)` | 4/4 | 4/4 | 0 | YES |
| `T05_FP1_Q8` | `Q8(c)` | 8/8 | 0/8 | -8 | NO |
| `T06_FP1_Q9` | `Q9` | 4/5 | 5/5 | +1 | NO |
| `T07_FP2_Q5` | `Q5(a)` | 4/4 | 0/4 | -4 | NO |
| `T07_FP2_Q5` | `Q5(b)` | 5/6 | 0/6 | -5 | NO |
| `T08_FP2_Q8` | `Q8(a)` | 3/3 | 1/3 | -2 | NO |
| `T08_FP2_Q8` | `Q8(b)` | 3/5 | 0/5 | -3 | NO |
| `T08_FP2_Q8` | `Q8(c)` | 0/5 | 0/5 | 0 | YES |
| `T09_GRAPH_CURVE` | `Q1` | 3/4 | 3/4 | 0 | YES |
| `T10_MATCHING_LINES` | `Q1` | 3/4 | 3/4 | 0 | YES |

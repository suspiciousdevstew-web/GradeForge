# Accuracy & Token-Savings Benchmark: GradeForge Human-Marked Ground Truth Suite v1

| Setup | Model | OCR Mode | Q Exact % | Within ±1m | Q MAE | Mark-Pt Acc | Total (Pred / GT / Max) | Cloud In Tok | Cloud Imgs | Time (s) | Cost (USD) |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| deepseek-flash (OnDeviceHybridVLM+Mod2) | `deepseek:deepseek-flash` | `on_device_hybrid_vlm` | 35.0% | 45.0% | 2.00 | 48.7% | 22 / 62 / 78 | 113,254 | 0 | 1552.5s | $0.1869 |
| deepseek-flash (OnDeviceMultiOCR+CV+Mod2) | `deepseek:deepseek-flash` | `on_device_ensemble_cv` | 40.0% | 40.0% | 2.10 | 46.2% | 20 / 62 / 78 | 134,331 | 0 | 475.7s | $0.1544 |
| deepseek-flash (CloudImages+Mod2) | `deepseek:deepseek-flash` | `cloud_multimodal` | 65.0% | 80.0% | 0.70 | 82.0% | 52 / 62 / 78 | 230,700 | 13 | 1053.0s | $0.4075 |

## Per-Question Breakdown — deepseek-flash (OnDeviceHybridVLM+Mod2) (`deepseek:deepseek-flash` · `on_device_hybrid_vlm`)

| Script | Question | Ground Truth | Predicted | Delta | Exact |
| :--- | :--- | ---: | ---: | ---: | :---: |
| `T01_FP1_Q1` | `Q1` | 3/4 | 3/4 | 0 | YES |
| `T02_FP1_Q3` | `Q3(a)` | 4/4 | 0/4 | -4 | NO |
| `T02_FP1_Q3` | `Q3(b)` | 2/3 | 0/3 | -2 | NO |
| `T03_FP1_Q4` | `Q4(i)` | 4/4 | 4/4 | 0 | YES |
| `T03_FP1_Q4` | `Q4(ii)` | 4/4 | 2/4 | -2 | NO |
| `T04_FP1_Q6` | `Q6(a)` | 2/2 | 2/2 | 0 | YES |
| `T04_FP1_Q6` | `Q6(b)` | 4/4 | 4/4 | 0 | YES |
| `T04_FP1_Q6` | `Q6(c)` | 0/2 | 0/2 | 0 | YES |
| `T04_FP1_Q6` | `Q6(d)` | 2/2 | 1/2 | -1 | NO |
| `T05_FP1_Q8` | `Q8(a)` | 0/1 | 0/1 | 0 | YES |
| `T05_FP1_Q8` | `Q8(b)` | 4/4 | 1/4 | -3 | NO |
| `T05_FP1_Q8` | `Q8(c)` | 8/8 | 1/8 | -7 | NO |
| `T06_FP1_Q9` | `Q9` | 4/5 | 2/5 | -2 | NO |
| `T07_FP2_Q5` | `Q5(a)` | 4/4 | 0/4 | -4 | NO |
| `T07_FP2_Q5` | `Q5(b)` | 5/6 | 0/6 | -5 | NO |
| `T08_FP2_Q8` | `Q8(a)` | 3/3 | 0/3 | -3 | NO |
| `T08_FP2_Q8` | `Q8(b)` | 3/5 | 0/5 | -3 | NO |
| `T08_FP2_Q8` | `Q8(c)` | 0/5 | 0/5 | 0 | YES |
| `T09_GRAPH_CURVE` | `Q1` | 3/4 | 2/4 | -1 | NO |
| `T10_MATCHING_LINES` | `Q1` | 3/4 | 0/4 | -3 | NO |

## Per-Question Breakdown — deepseek-flash (OnDeviceMultiOCR+CV+Mod2) (`deepseek:deepseek-flash` · `on_device_ensemble_cv`)

| Script | Question | Ground Truth | Predicted | Delta | Exact |
| :--- | :--- | ---: | ---: | ---: | :---: |
| `T01_FP1_Q1` | `Q1` | 3/4 | 3/4 | 0 | YES |
| `T02_FP1_Q3` | `Q3(a)` | 4/4 | 0/4 | -4 | NO |
| `T02_FP1_Q3` | `Q3(b)` | 2/3 | 0/3 | -2 | NO |
| `T03_FP1_Q4` | `Q4(i)` | 4/4 | 4/4 | 0 | YES |
| `T03_FP1_Q4` | `Q4(ii)` | 4/4 | 0/4 | -4 | NO |
| `T04_FP1_Q6` | `Q6(a)` | 2/2 | 0/2 | -2 | NO |
| `T04_FP1_Q6` | `Q6(b)` | 4/4 | 4/4 | 0 | YES |
| `T04_FP1_Q6` | `Q6(c)` | 0/2 | 0/2 | 0 | YES |
| `T04_FP1_Q6` | `Q6(d)` | 2/2 | 0/2 | -2 | NO |
| `T05_FP1_Q8` | `Q8(a)` | 0/1 | 0/1 | 0 | YES |
| `T05_FP1_Q8` | `Q8(b)` | 4/4 | 4/4 | 0 | YES |
| `T05_FP1_Q8` | `Q8(c)` | 8/8 | 0/8 | -8 | NO |
| `T06_FP1_Q9` | `Q9` | 4/5 | 2/5 | -2 | NO |
| `T07_FP2_Q5` | `Q5(a)` | 4/4 | 0/4 | -4 | NO |
| `T07_FP2_Q5` | `Q5(b)` | 5/6 | 0/6 | -5 | NO |
| `T08_FP2_Q8` | `Q8(a)` | 3/3 | 0/3 | -3 | NO |
| `T08_FP2_Q8` | `Q8(b)` | 3/5 | 0/5 | -3 | NO |
| `T08_FP2_Q8` | `Q8(c)` | 0/5 | 0/5 | 0 | YES |
| `T09_GRAPH_CURVE` | `Q1` | 3/4 | 3/4 | 0 | YES |
| `T10_MATCHING_LINES` | `Q1` | 3/4 | 0/4 | -3 | NO |

## Per-Question Breakdown — deepseek-flash (CloudImages+Mod2) (`deepseek:deepseek-flash` · `cloud_multimodal`)

| Script | Question | Ground Truth | Predicted | Delta | Exact |
| :--- | :--- | ---: | ---: | ---: | :---: |
| `T01_FP1_Q1` | `Q1` | 3/4 | 0/4 | -3 | NO |
| `T02_FP1_Q3` | `Q3(a)` | 4/4 | 4/4 | 0 | YES |
| `T02_FP1_Q3` | `Q3(b)` | 2/3 | 3/3 | +1 | NO |
| `T03_FP1_Q4` | `Q4(i)` | 4/4 | 4/4 | 0 | YES |
| `T03_FP1_Q4` | `Q4(ii)` | 4/4 | 1/4 | -3 | NO |
| `T04_FP1_Q6` | `Q6(a)` | 2/2 | 2/2 | 0 | YES |
| `T04_FP1_Q6` | `Q6(b)` | 4/4 | 4/4 | 0 | YES |
| `T04_FP1_Q6` | `Q6(c)` | 0/2 | 0/2 | 0 | YES |
| `T04_FP1_Q6` | `Q6(d)` | 2/2 | 2/2 | 0 | YES |
| `T05_FP1_Q8` | `Q8(a)` | 0/1 | 0/1 | 0 | YES |
| `T05_FP1_Q8` | `Q8(b)` | 4/4 | 4/4 | 0 | YES |
| `T05_FP1_Q8` | `Q8(c)` | 8/8 | 8/8 | 0 | YES |
| `T06_FP1_Q9` | `Q9` | 4/5 | 3/5 | -1 | NO |
| `T07_FP2_Q5` | `Q5(a)` | 4/4 | 4/4 | 0 | YES |
| `T07_FP2_Q5` | `Q5(b)` | 5/6 | 2/6 | -3 | NO |
| `T08_FP2_Q8` | `Q8(a)` | 3/3 | 3/3 | 0 | YES |
| `T08_FP2_Q8` | `Q8(b)` | 3/5 | 3/5 | 0 | YES |
| `T08_FP2_Q8` | `Q8(c)` | 0/5 | 0/5 | 0 | YES |
| `T09_GRAPH_CURVE` | `Q1` | 3/4 | 4/4 | +1 | NO |
| `T10_MATCHING_LINES` | `Q1` | 3/4 | 1/4 | -2 | NO |

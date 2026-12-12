# Accuracy & Token-Savings Benchmark: GradeForge Human-Marked Ground Truth Suite v1

| Setup | Model | OCR Mode | Q Exact % | Within ±1m | Q MAE | Mark-Pt Acc | Total (Pred / GT / Max) | Cloud In Tok | Cloud Imgs | Time (s) | Cost (USD) |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| deepseek-flash (OnDeviceHybridVLM) | `deepseek:deepseek-flash` | `on_device_hybrid_vlm` | 0.0% | 0.0% | 0.00 | 0.0% | 0 / 0 / 0 | 0 | 0 | 0.0s | $0.0000 |
| deepseek-flash (OnDeviceMultiOCR+CV) | `deepseek:deepseek-flash` | `on_device_ensemble_cv` | 0.0% | 0.0% | 0.00 | 0.0% | 0 / 0 / 0 | 0 | 0 | 0.0s | $0.0000 |
| deepseek-flash (1DTextOCR) | `deepseek:deepseek-flash` | `ocr_text_only` | 0.0% | 0.0% | 0.00 | 0.0% | 0 / 0 / 0 | 0 | 0 | 0.0s | $0.0000 |
| deepseek-flash (CloudImages) | `deepseek:deepseek-flash` | `cloud_multimodal` | 0.0% | 0.0% | 0.00 | 0.0% | 0 / 0 / 0 | 0 | 0 | 0.0s | $0.0000 |

## Per-Question Breakdown — deepseek-flash (OnDeviceHybridVLM) (`deepseek:deepseek-flash` · `on_device_hybrid_vlm`)

| Script | Question | Ground Truth | Predicted | Delta | Exact |
| :--- | :--- | ---: | ---: | ---: | :---: |

## Per-Question Breakdown — deepseek-flash (OnDeviceMultiOCR+CV) (`deepseek:deepseek-flash` · `on_device_ensemble_cv`)

| Script | Question | Ground Truth | Predicted | Delta | Exact |
| :--- | :--- | ---: | ---: | ---: | :---: |

## Per-Question Breakdown — deepseek-flash (1DTextOCR) (`deepseek:deepseek-flash` · `ocr_text_only`)

| Script | Question | Ground Truth | Predicted | Delta | Exact |
| :--- | :--- | ---: | ---: | ---: | :---: |

## Per-Question Breakdown — deepseek-flash (CloudImages) (`deepseek:deepseek-flash` · `cloud_multimodal`)

| Script | Question | Ground Truth | Predicted | Delta | Exact |
| :--- | :--- | ---: | ---: | ---: | :---: |

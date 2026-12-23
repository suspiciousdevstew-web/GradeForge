# GradeForge - local paper marking assistant.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

from .config import ROOT_DIR
from .extraction import UploadedDocument


SAMPLES_DIR = ROOT_DIR / "samples"


SAMPLE_CATALOG: dict[str, dict[str, Any]] = {
    "cs_9618_single": {
        "id": "cs_9618_single",
        "mode": "single",
        "title": "Computer Science 9618 Mock (Multi-part 1a/1b + Tabular Scheme)",
        "subject": "Sciences",
        "paperTitle": "CS 9618 Paper 1 Mock",
        "maxMarks": 10.0,
        "reportLanguage": "en",
        "markScheme": (
            "cs_9618_mark_scheme.txt",
            """Cambridge International AS & A Level
9618/12 Sample Mark Scheme
Question | Answer | Marks | Guidance
1(a)(i) | Memory Address Register (MAR) holds the address of the memory location currently being read from or written to | 1 | Accept MAR
(ii) | Memory Data Register (MDR) holds the data or instruction fetched from or being written to memory | 1 | Accept MBR
(b) | Award one mark each for: manages hardware resources, provides user interface, manages memory allocation, handles file storage | 2 | Do not accept: runs the CPU speed
2(a) | Primary key uniquely identifies each record in a relational table | 1 | Ignore: cannot be null alone
(b) | Foreign key links to a primary key in another table ; enforces referential integrity and prevents orphan records | 2 | Allow ECF
3 | M1: 240 / 8 = 30 ; A1: 30 MB ; B1: lossless compression preserves all original data without quality loss | 3 | Deduct if missing MB unit
""",
        ),
        "markerSpecs": (
            "cs_9618_marker_specs.txt",
            "Q1(b) allow equivalent operating system terminology if technical meaning is unambiguous.\n"
            "Q3 deduct 1 mark if required units (MB) are missing from the final numeric answer.",
        ),
        "students": [
            (
                "Alex_Rivera_CS9618.txt",
                """1(a)(i) The MAR stores the memory address being read from or written to.
1a(ii) The MDR holds the data or instruction fetched from memory.
1(b) The operating system manages hardware resources and provides a user interface for the user.
2(a) A primary key uniquely identifies each record in a table.
2(b) A foreign key references the primary key in another table to maintain referential integrity and stop orphan records.
3) 240 / 8 = 30 MB. Lossless compression reduces file size while keeping all original data intact.
""",
            )
        ],
    },
    "biology_class_batch": {
        "id": "biology_class_batch",
        "mode": "batch",
        "title": "Biology Class Batch (4 Students — Photosynthesis & Respiration)",
        "subject": "Sciences",
        "paperTitle": "Biology Unit 4 Cellular Energetics",
        "maxMarks": 10.0,
        "reportLanguage": "en",
        "markScheme": (
            "bio_unit4_scheme.txt",
            """Question | Answer | Marks | Guidance
1(a) | Award one mark each for: chlorophyll absorbs light energy, carbon dioxide and water are reactants, glucose and oxygen are produced | 3 | Reject: mitochondria for photosynthesis
(b) | Limiting factors — award one mark each for: light intensity, carbon dioxide concentration, temperature | 2 | Any two from three
2(a) | Aerobic respiration occurs in mitochondria ; uses glucose and oxygen to release energy as ATP | 3 |
(b) | Anaerobic respiration in muscle cells produces lactic acid and releases less ATP per glucose molecule | 2 | Do not accept: alcohol or ethanol in human muscle
""",
        ),
        "markerSpecs": (
            "bio_unit4_specs.txt",
            "Allow standard chemical formulas (CO2, H2O, O2) as equivalent to full English chemical names.",
        ),
        "students": [
            (
                "Alice_Chen.txt",
                """1(a) Chlorophyll absorbs light energy so carbon dioxide and water react to form glucose and oxygen.
1(b) Light intensity and carbon dioxide concentration are two limiting factors.
2(a) Aerobic respiration happens in the mitochondria, using glucose and oxygen to produce ATP energy.
2(b) Anaerobic respiration in human muscle cells forms lactic acid and yields much less ATP.
""",
            ),
            (
                "Ben_Patel.txt",
                """1(a) Chlorophyll takes in light and uses carbon dioxide and water to make glucose.
1(b) Temperature and light intensity affect the rate.
2(a) Aerobic respiration in mitochondria uses glucose and oxygen to release ATP.
2(b) Anaerobic respiration in muscles makes ethanol and less ATP.
""",
            ),
            (
                "Chloe_Wang.txt",
                """1(a) Plants use chlorophyll, water and carbon dioxide to produce glucose and oxygen.
1(b) Light intensity.
2(a) Respiration releases energy in cells using oxygen.
2(b) It happens without oxygen when sprinting.
""",
            ),
            (
                "David_Kim.txt",
                """1(a) Photosynthesis happens in mitochondria to make energy for the plant.
1(b) Soil pH.
2(a) Breathing oxygen into the lungs.
""",
            ),
        ],
    },
    "zh_physics_single": {
        "id": "zh_physics_single",
        "mode": "single",
        "title": "物理双语示例（中文作答与评分标准 — 功与机械能）",
        "subject": "Sciences",
        "paperTitle": "高一物理：功与机械能测验",
        "maxMarks": 8.0,
        "reportLanguage": "zh",
        "markScheme": (
            "zh_physics_scheme.txt",
            """Q1(a) 解释动能定理。给分点：合外力做功、动能变化量、等于末动能减初动能。 4 marks
Q1(b) 机械能守恒条件。给分点：只有重力或弹力做功、机械能总量保持不变、无摩擦力损耗。 4 marks
""",
        ),
        "markerSpecs": (
            "zh_physics_specs.txt",
            "Q1 允许物理意义等价的表述。",
        ),
        "students": [
            (
                "Lin_Wei_Physics.txt",
                """Q1(a) 动能定理指出物体所受合外力做功等于物体动能变化量，即末动能减初动能。
Q1(b) 当系统只有重力或弹力做功且无摩擦力损耗时，机械能总量保持不变。
""",
            )
        ],
    },
}


def ensure_sample_files_on_disk() -> Path:
    """Materialize built-in sample papers into samples/ so users can also upload/inspect them on disk."""
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    for key, spec in SAMPLE_CATALOG.items():
        folder = SAMPLES_DIR / key
        folder.mkdir(parents=True, exist_ok=True)
        ms_name, ms_text = spec["markScheme"]
        (folder / ms_name).write_text(ms_text.strip() + "\n", encoding="utf-8")
        if spec.get("markerSpecs"):
            sp_name, sp_text = spec["markerSpecs"]
            (folder / sp_name).write_text(sp_text.strip() + "\n", encoding="utf-8")
        students_dir = folder / "students"
        students_dir.mkdir(parents=True, exist_ok=True)
        for st_name, st_text in spec["students"]:
            (students_dir / st_name).write_text(st_text.strip() + "\n", encoding="utf-8")
    return SAMPLES_DIR


def list_samples() -> list[dict[str, Any]]:
    ensure_sample_files_on_disk()
    return [
        {
            "id": spec["id"],
            "mode": spec["mode"],
            "title": spec["title"],
            "subject": spec["subject"],
            "paperTitle": spec["paperTitle"],
            "maxMarks": spec["maxMarks"],
            "reportLanguage": spec["reportLanguage"],
            "studentCount": len(spec["students"]),
            "folderPath": str(SAMPLES_DIR / spec["id"]),
        }
        for spec in SAMPLE_CATALOG.values()
    ]


def get_sample_uploads(sample_id: str) -> dict[str, Any]:
    spec = SAMPLE_CATALOG.get(sample_id)
    if not spec:
        raise ValueError(f"Unknown sample dataset: {sample_id}")

    ms_name, ms_text = spec["markScheme"]
    mark_scheme = UploadedDocument(
        role="mark_scheme",
        file_name=ms_name,
        content_type="text/plain",
        data=ms_text.encode("utf-8"),
    )
    marker_specs: list[UploadedDocument] = []
    if spec.get("markerSpecs"):
        sp_name, sp_text = spec["markerSpecs"]
        marker_specs.append(
            UploadedDocument(
                role="marker_specs",
                file_name=sp_name,
                content_type="text/plain",
                data=sp_text.encode("utf-8"),
            )
        )
    students = [
        UploadedDocument(
            role="student_paper",
            file_name=st_name,
            content_type="text/plain",
            data=st_text.encode("utf-8"),
        )
        for st_name, st_text in spec["students"]
    ]
    return {
        "spec": spec,
        "mark_scheme": [mark_scheme],
        "marker_specs": marker_specs,
        "students": students,
    }


def build_sample_zip(sample_id: str) -> bytes:
    bundle = get_sample_uploads(sample_id)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for doc in bundle["mark_scheme"]:
            zf.writestr(f"mark_scheme/{doc.file_name}", doc.data)
        for doc in bundle["marker_specs"]:
            zf.writestr(f"marker_specs/{doc.file_name}", doc.data)
        for doc in bundle["students"]:
            zf.writestr(f"students/{doc.file_name}", doc.data)
    return buf.getvalue()

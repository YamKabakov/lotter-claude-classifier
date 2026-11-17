"""The Lotter taxonomy labels a model must return for each device, and the cache folders."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

HERE = Path(__file__).parent
PDF_DIR = HERE / "cache" / "pdf_cache"
TXT_DIR = HERE / "cache" / "text_cache"


class Device(BaseModel):
    ifu_quote: str
    data_type: Literal["Images", "Signals", "Omics", "EHR"]
    clinical_function: Literal["Assessment", "Intervention"]
    ai_function: list[Literal["Analysis", "Generation"]] = Field(min_length=1)
    ai_subclass: list[
        Literal[
            "triage",
            "detection",
            "diagnosis",
            "detection/diagnosis",
            "predictive",
            "quantification/feature localization",
            "image enhancement",
            "synthetic data generation",
            "acquisition guidance",
        ]
    ] = Field(min_length=1)
    confidence: Literal["high", "medium", "low"]
    notes: str

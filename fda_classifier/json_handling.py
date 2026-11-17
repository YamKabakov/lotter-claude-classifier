"""JSON reading/writing and result naming for classification output."""

import re
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


def json_path(output_dir, submission_number, model: str) -> Path:
    """output_dir/<submission_number>_<model>.json (unsafe characters in the model become '-')"""
    safe = re.sub(r"[^\w.-]+", "-", model).strip("-_")
    return Path(output_dir) / f"{str(submission_number).strip().upper()}_{safe}.json"


def save_json(obj: BaseModel, path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(obj.model_dump_json(indent=2), encoding="utf-8")


def load_json(path, data_model: type[T]) -> T:
    return data_model.model_validate_json(Path(path).read_text(encoding="utf-8"))

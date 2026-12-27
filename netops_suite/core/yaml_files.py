"""Read YAML with the C parser of PyYAML, about ten times faster than its own."""
from __future__ import annotations

from typing import Any

import yaml

_FAST_LOADER = getattr(yaml, "CSafeLoader", None)


def load_yaml(text: str) -> Any:
    """Same result as ``yaml.safe_load``, and the same error for a broken file."""
    if _FAST_LOADER is not None:
        try:
            return yaml.load(text, Loader=_FAST_LOADER)  # noqa: S506 - a safe loader
        except yaml.YAMLError:
            pass  # Read again below: its messages name the line in the file.
    return yaml.safe_load(text)


__all__ = ["load_yaml"]

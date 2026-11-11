# parsing_utils.py
"""Centralized parsing and validation utilities for 68BL Operations App.
Ensures numeric inputs, weights, pH, and VOC values are parsed safely
without silent truncation or corruption.
"""

import re
from typing import Optional, Union, Tuple

class ValidationError(ValueError):
    """Raised when user input fails validation requirements."""
    pass

def parse_number(
    val: Union[str, int, float, None],
    field_name: str = "Value",
    *,
    required: bool = False,
    default: Optional[float] = None,
    min_val: Optional[float] = None,
    max_val: Optional[float] = None
) -> Optional[float]:
    """Parse numeric input (handles commas, currency symbols, units, whitespace).
    
    Raises ValidationError if required is True and value is empty,
    or if value is non-numeric (e.g. typos like '12,5OO' with letter O).
    """
    if val is None:
        if required:
            raise ValidationError(f"{field_name} is required.")
        return default
        
    s = str(val).strip().replace(',', '').replace('$', '').replace('lbs', '').replace('LBS', '').strip()
    if not s:
        if required:
            raise ValidationError(f"{field_name} cannot be blank.")
        return default
        
    try:
        num = float(s)
    except (ValueError, TypeError):
        raise ValidationError(f"{field_name}: '{val}' is not a valid number.")
        
    if min_val is not None and num < min_val:
        raise ValidationError(f"{field_name} cannot be less than {min_val} (got {num}).")
    if max_val is not None and num > max_val:
        raise ValidationError(f"{field_name} cannot be greater than {max_val} (got {num}).")
        
    return num

def safe_float(val: Union[str, int, float, None], default: float = 0.0) -> float:
    """Safe float conversion that falls back to default on any error (legacy helper)."""
    try:
        res = parse_number(val, default=default)
        return default if res is None else res
    except ValidationError:
        return default

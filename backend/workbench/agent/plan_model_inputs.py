"""Historical references to the shared model preparation hooks."""
from ..design_precheck import (
    check_model_inputs, coerce_model_columns as _coerce, prepare_iv_inputs as _prepare_iv,
)

__all__ = ["check_model_inputs"]

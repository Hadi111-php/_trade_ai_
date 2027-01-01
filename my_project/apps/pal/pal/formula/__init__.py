"""PAL formula subsystem: safe DSL, spec validation, causal engine, self-check."""
from .dsl import FormulaError, parse, check, tokenize  # noqa: F401
from .spec import validate_spec, expand_grid, param_set_id, content_sha256  # noqa: F401
from .engine import evaluate, prefix_consistency  # noqa: F401

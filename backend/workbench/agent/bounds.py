"""Agent column encoding and compact list labels with shared Workbench evidence limits."""
from __future__ import annotations


from ..services.family_evidence import (
    Cut, column_table, expand_column_table,
    head,
    listed,
    bounded_anova_rows as _bounded_anova_rows,
    bounded_honest_did as _bounded_honest_did,
    bounded_label as _bounded_label,
    bounded_labels as _bounded_labels,
    bounded_numeric_fields as _bounded_numeric_fields,
    bounded_ordinal_probabilities as _bounded_ordinal_probabilities,
    bounded_probability_map as _bounded_probability_map,
    bounded_quantile_fits as _bounded_quantile_fits,
    public_positive_int as _public_positive_int,
    public_stat_number as _public_stat_number,
)
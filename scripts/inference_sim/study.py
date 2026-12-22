"""Dispatch a deterministic block from the preregistered simulation manifest."""

from .common import FIELDS, generator, record
from .designs import anova_cell, hac_cell, iv_cell, lmm_cell, quantile_cell, staggered_cell, survey_cell
from .likelihood import likelihood_cell
from .linear import cluster_cell, linear_cell

FAMILIES = {"iv":iv_cell, "hac":hac_cell, "survey":survey_cell, "likelihood":likelihood_cell,
            "quantile":quantile_cell, "staggered":staggered_cell, "lmm":lmm_cell, "anova":anova_cell}


def simulate_block(cell, block, size=100, pilot=False):
    section = cell["section"]
    rng = generator(cell["seed"],block,0,pilot)
    if section in ("ols","aw","fw"):
        wild = generator(cell["seed"],block,1,pilot)
        return linear_cell(cell,rng,wild,size)
    if section=="cluster":
        wild = generator(cell["seed"],block,2,pilot)
        return cluster_cell(cell,rng,wild,size)
    return FAMILIES[section](cell,rng,size)

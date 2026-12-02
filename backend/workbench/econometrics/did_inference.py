"""Describe the influence-function grouping actually used by CS and SA."""
from collections.abc import Mapping


def did_covariance_fields(metadata, entity):
    """Translate the estimator's completed grouping receipt into model result fields."""
    if not isinstance(metadata, Mapping):
        return {}
    level = metadata.get("cluster_level")
    count = metadata.get("n_clusters")
    requested = metadata.get("cluster_var")
    if not isinstance(level, str) or not level or type(count) is not int or count < 2:
        return {}
    units = metadata.get("n_units")
    if units is not None and (type(units) is not int or count > units):
        return {}
    if requested is not None and not isinstance(requested, str):
        return {}
    # 'entity' is the default marker, but it may also be the literal name of
    # a higher-level grouping column. The selected cluster resolves that case.
    if requested and requested != entity and level == requested:
        column, by_entity = requested, False
    elif level == "entity" and isinstance(entity, str) and entity and requested in (None, "", entity):
        column, by_entity = entity, True
    else:
        return {}
    estimator = f"Clustered influence function ({column})"
    return {"covariance": "clustered", "covariance_estimator": estimator,
            "covariance_evidence": {"covariance": "clustered", "covariance_estimator": estimator,
                                    "cluster_variable": column, "cluster_count": count,
                                    "cluster_entity": by_entity}}

"""Retrospective chart selection on already settled opportunity outcomes."""

import numpy as np

from .opportunities import review_indices


def marker_indices(labels, spec, *, every=False):
    """Keep the catalog successes and sample clean reaches that subsequently retraced.

    Sample each outcome independently over the full day, before viewport filtering.
    Otherwise panning or adding failures would change which catalog examples appear.
    """
    held = labels["label"] != 0
    retraced = (
        ~held
        & (labels["first_side"] != 0)
        & (labels["adverse_ticks"] <= spec.adverse * labels["target_ticks"])
        & (labels["min_retained"] < spec.retain)
    )
    if every:
        return np.flatnonzero(held | retraced)
    return np.array(
        sorted([*review_indices(labels), *review_indices({**labels, "label": retraced})]),
        dtype=np.int64,
    )

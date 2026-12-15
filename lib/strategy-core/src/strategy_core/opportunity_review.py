"""Retrospective chart selection on already settled opportunity outcomes."""

import numpy as np

from .opportunities import review_indices


def marker_indices(labels, spec, *, every=False):
    """Keep catalog successes and sample clean reaches that crossed their starting price.

    Sample each outcome independently over the full day, before viewport filtering.
    Otherwise panning or adding failures would change which catalog examples appear.
    """
    held = labels["label"] != 0
    crossed_start = (
        ~held
        & (labels["first_side"] != 0)
        & (labels["adverse_ticks"] <= spec.adverse * labels["target_ticks"])
        & (labels["min_retained"] < 0)
    )
    if every:
        return np.flatnonzero(held | crossed_start)
    return np.array(
        sorted([*review_indices(labels), *review_indices({**labels, "label": crossed_start})]),
        dtype=np.int64,
    )

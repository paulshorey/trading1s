"""A ridge baseline fitted on the frozen decision inputs in bounded space."""

import numpy as np

ALPHA = 1.0


def fit(batches, width):
    """Fit standardized inputs from daily (inputs, target) batches.

    Merge centered cross products rather than storing the sample matrix. The
    last column tracks the target mean and its covariance with each input.
    """
    count = 0
    mean = np.zeros(width + 1)
    products = np.zeros((width + 1, width + 1))
    for inputs, target in batches:
        n = len(target)
        if not n:
            continue
        batch = np.column_stack((inputs, target))
        center = batch.mean(axis=0)
        batch -= center
        delta = center - mean
        products += batch.T @ batch + np.outer(delta, delta) * (count * n / (count + n))
        count += n
        mean += delta * (n / count)
    if count < 2:
        raise ValueError("Fitting needs at least two eligible training examples")
    scale = np.sqrt(products.diagonal()[:-1] / count)
    scale[scale == 0] = 1
    design = products[:-1, :-1] / np.outer(scale, scale)
    weights = np.linalg.solve(design + ALPHA * np.eye(width), products[:-1, -1] / scale)
    return count, dict(
        center=mean[:-1].tolist(),
        scale=scale.tolist(),
        coefficients=weights.tolist(),
        intercept_ticks=float(mean[-1]),
    )


def predict(model, inputs):
    return (inputs - model["center"]) / model["scale"] @ model["coefficients"] + model[
        "intercept_ticks"
    ]

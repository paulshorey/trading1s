# Strategy core

Pure Python calculation and state for one-second decisions. The runner handles files, dataset publication and CLI/API access.

- `second_features.py` registers each delivery-local feature with its unit and readiness rule. At completed ordinal o, a width-W window ends at o and its previous same-phase window ends at o−W. The minute, 15-minute and hourly widths are 60, 900 and 3,600 scheduled seconds.
- `reference_calendar` resolves trade dates, segments, contract dates and events. Its edition is pinned with the dataset.
- `state.py` exports and restores the delivery checkpoints. Use bulk, arbitrary-chunk and single-second parity checks for feature changes.

To add an input, declare its unit, normalization, missing-data behavior and readiness in the [one-second feature workflow](../../docs/project/one-second-decisions.md). Keep raw prices for source and execution logic. Update the project inventory in the same change.

The [earlier stage graph and MBP-1 engine](../../docs/project/engine.md) remain historical references.

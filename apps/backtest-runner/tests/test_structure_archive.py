import json
from datetime import date, timedelta

import pytest
from backtest_runner import structure_archive
from backtest_runner.feature_archive import fingerprint
from backtest_runner.gc_benchmark import GC_2021_SOURCE


def test_sealed_manifest_read_is_compatible_with_earlier_builder(tmp_path):
    contract = structure_archive.contract() | {"core": "1" * 64, "builder": "2" * 64}
    days = {}
    for offset in range(252):
        day = date(2021, 1, 1) + timedelta(days=offset)
        days[day.isoformat()] = dict(
            file=f"{day}.npz", rows=1, sha256="3" * 64, selected=None, reason="fixture"
        )
    days["2021-01-19"]["rows"] = 151_200  # The holiday trade date spans two sessions.
    bundle = {"contract": contract, "source": GC_2021_SOURCE, "days": days}

    def write():
        path = tmp_path / (fingerprint(bundle) + ".json")
        path.write_text(json.dumps(bundle))
        return path

    assert structure_archive.open_dataset(write()) == bundle

    original = contract["format"]
    contract["format"] = "unsupported"
    with pytest.raises(ValueError, match="Unsupported or modified structure dataset"):
        structure_archive.open_dataset(write())
    contract["format"] = original
    days["2021-01-01"]["file"] = "../wrong.npz"
    with pytest.raises(ValueError, match="Unsupported or modified structure dataset"):
        structure_archive.open_dataset(write())
    days["2021-01-01"]["file"] = "2021-01-01.npz"
    contract["columns"].reverse()
    with pytest.raises(ValueError, match="Unsupported or modified structure dataset"):
        structure_archive.open_dataset(write())

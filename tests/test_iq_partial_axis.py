"""Direct UART byte loss is not evidence of a missing suffix."""

import pytest

from csi_lab.iq_archive import _axis


@pytest.mark.parametrize("missing", [1, 75, 102, 237, 358912])
def test_direct_partial_has_no_invented_gap_coordinates(missing):
    pre = {
        "sample_count": 179456,
        "sample_rate_hz": 20000000,
        "center_hz": 2462000000,
        "order": "QI",
        "order_verified": False,
    }
    run = {"item_id": "abc", "snapshot": {"preflight": pre}}
    partial = bytes(358912 - missing)
    axis = _axis(run, 1, "test", partial, "IQ_DATA_GAP")
    assert axis["valid_range"] == [0, 0] and axis["gaps"] == []
    assert axis["missing_bytes"] == missing and axis["gap_location"] == "unknown"
    assert axis["byte_count"] == len(partial)
    assert axis["sample_count"] == len(partial) // 2
    complete = _axis(run, 2, "test", bytes(358912))
    assert complete["valid_range"] == [0, 179456] and complete["gaps"] == []
    assert "missing_bytes" not in complete and "gap_location" not in complete

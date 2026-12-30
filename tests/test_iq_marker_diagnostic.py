import numpy as np
import pytest

from tools.acceptance.iq_marker_diagnostic import marker_scores


def test_isolated_loss_does_not_get_replaced_by_better_windows():
    rng = np.random.default_rng(7)
    left = rng.integers(-70, 70, (2200, 2), dtype=np.int8)
    right = left[:, ::-1].copy()
    right[972:1228] = 0
    result = marker_scores(
        left.tobytes(), bytes(60) + right.tobytes(), "IQ", "QI", 0, 30, 2200
    )
    assert result[:2] + result[3:] == pytest.approx([1] * 4)
    assert result[2] < 0.3


@pytest.mark.parametrize(
    "offset,length", [(-1, 1400), (False, 1400), (0, 1343), (1, 1600)]
)
def test_diagnostic_needs_complete_frames(offset, length):
    with pytest.raises(ValueError, match="INVALID_FRAME_BOUNDS"):
        marker_scores(bytes(3200), bytes(3200), "IQ", "IQ", 0, offset, length)

import pytest
from engine.ml_signal_lab import walk_forward_splits


def test_no_lookahead_or_partial_test_fold():
    assert walk_forward_splits(11, 5, 3) == [
        dict(train_start=0, train_end=5, test_start=5, test_end=8),
        dict(train_start=3, train_end=8, test_start=8, test_end=11)]
    assert len(walk_forward_splits(10, 5, 3)) == 1
    assert walk_forward_splits(7, 5, 3) == []


@pytest.mark.parametrize("sizes", [(5, 0, 2), (5, 3, 0), (-1, 2, 1)])
def test_invalid_lengths(sizes):
    with pytest.raises(ValueError):
        walk_forward_splits(*sizes)

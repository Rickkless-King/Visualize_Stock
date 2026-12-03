import pytest
from engine.risk_calc import calc_position_size_and_rr, is_extended_session_probe


def test_position_budget_and_exact_rr():
    r = calc_position_size_and_rr(10000, 100, 95, 110)
    assert r["approved"] is True and (r["shares"], r["rr"]) == (40, 2.0)
    assert calc_position_size_and_rr(199, 100, 99, 103)["shares"] == 1


@pytest.mark.parametrize("stop,target", [(100, 120), (101, 120), (95, 109.99)])
def test_invalid_or_poor_risk(stop, target):
    r = calc_position_size_and_rr(10000, 100, stop, target)
    assert r["approved"] is False and r["shares"] == 0 and r["reason"]


@pytest.mark.parametrize("session", ["overnight", "premarket", "afterhours"])
def test_probe_then_regular_confirmation(session):
    probe = is_extended_session_probe(session, 95, 100)
    assert (probe["probe"], probe["confirmed"], probe["line_style"]) == (True, False, "dashed")
    assert is_extended_session_probe("regular", 95, 100)["confirmed"] is True
    assert is_extended_session_probe("regular", 100, 100)["line_style"] == "none"
    with pytest.raises(ValueError):
        is_extended_session_probe("unknown", 95, 100)

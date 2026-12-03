import pytest
from providers.broker_gateway import LocalPaperBroker

DRAFT = dict(symbol="US:NVDA", side="buy", quantity=3, price=20)


def test_confirmed_paper_order_and_snapshot():
    broker = LocalPaperBroker(100)
    assert broker.submit_order_draft(DRAFT, human_confirmed=True, risk_approved=True)["approved"] is True
    summary = broker.get_account_summary()
    assert summary["cash"] == 40 and summary["positions"]["US:NVDA"] == 3
    summary["positions"].clear()
    sell = dict(DRAFT, side="sell", quantity=2, price=21)
    assert broker.submit_order_draft(sell, human_confirmed=True, risk_approved=True)["approved"]
    actual = broker.get_account_summary()
    assert actual["cash"] == 82 and actual["positions"]["US:NVDA"] == 1
    assert LocalPaperBroker(100).get_account_summary()["positions"] == {}


@pytest.mark.parametrize("confirmed,approved", [(True, False), (False, True), ("true", True), (True, 1)])
def test_no_automatic_orders(confirmed, approved):
    broker = LocalPaperBroker(100)
    before = broker.get_account_summary()
    assert not broker.submit_order_draft(DRAFT, human_confirmed=confirmed, risk_approved=approved)["approved"]
    assert broker.get_account_summary() == before


@pytest.mark.parametrize("change", [dict(quantity=6), dict(side="sell"), dict(quantity=0.5), dict(price=-1)])
def test_rejected_draft_preserves_cash_and_inventory(change):
    broker = LocalPaperBroker(100)
    before = broker.get_account_summary()
    assert not broker.submit_order_draft(dict(DRAFT, **change), human_confirmed=True, risk_approved=True)["approved"]
    assert broker.get_account_summary() == before

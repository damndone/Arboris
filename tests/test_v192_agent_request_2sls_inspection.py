"""Ordinary Ask exposes the selected estimator before the first contract read."""
from tests.test_v192_agent_request_projection import offered, setup


def test_first_request_distinguishes_2sls_from_gmm_before_contract_inspection(tmp_path, monkeypatch):
    _, _, ask = setup(tmp_path, monkeypatch)

    def inspection(question):
        return offered(ask(question))["inspect_operation_contract"]

    ordinary = inspection("Fit an instrumental variables model.")
    for question in ("请沿用已登记数据源，提交一项 IV/2SLS 拟合。", "Fit two-stage least squares."):
        tool = inspection(question)
        assert tool["parameters"] == ordinary["parameters"]
        assert 'step_operation_ids=["model.genesis"]' in tool["description"]
        assert "iv_2sls" in tool["description"] and "inspected_address" in tool["description"]
    assert inspection("Fit an IV-GMM model.") == ordinary
    assert inspection("Fit GMM instead of 2SLS.") == ordinary

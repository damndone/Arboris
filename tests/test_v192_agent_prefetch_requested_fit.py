"""Only a requested new fit should influence the design in the ordinary Ask packet."""
import pytest

from tests.test_v192_agent_prefetch import chain, initial_packets, panel_seed
from tests.test_v192_agent_prefetch_explicit_fit import fit_contract


@pytest.mark.parametrize(("question", "requested"), [
    ("Fit 2SLS using the declared instrument.", True),
    ("Fit OLS instead of 2SLS.", False),
    ("Fit OLS. Compare with the saved 2SLS result.", False),
    ("拟合 OLS，不要使用 2SLS。", False),
    ("Compare the saved OLS and 2SLS results.", False),
])
def test_requested_estimator_reaches_the_normal_ask_packet(panel_seed, monkeypatch, question, requested):
    focus = {"kind": "node", "id": "model:ols_1", "run_id": panel_seed[1].name}
    _, _, send = chain(panel_seed, monkeypatch, focus=focus)
    body = send(question)
    packets = initial_packets(body)
    assert any(p.get("design", {}).get("requested_family") == "iv_2sls" for p in packets) == requested
    assert (fit_contract(body) is not None) == requested
    if requested:
        assert packets[0]["design_advice"]["candidates"] == []
        assert any("instrument" in note for note in packets[0]["design_advice"]["needs_confirmation"])

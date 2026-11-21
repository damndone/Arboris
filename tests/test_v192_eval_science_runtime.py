def test_science_acceptance_uses_original_python_budget_and_sole_approved_tree():
    from agent_eval_v192_generic import runtime_policy
    from agent_eval_v192_science import SITE, PYTHON, CHECKS

    assert runtime_policy().content_digest == "ff562846046d1c322393ca29d5038f6f85ffd30a001e28aadbfd9d476a54154d"
    assert str(PYTHON) == "/usr/bin/python3"
    assert SITE.parts[-3:] == ("local", "a03-runtime-cp39-20261121", "site")
    assert set(CHECKS) == {"numpy", "scipy", "pandas", "statsmodels", "sklearn"}

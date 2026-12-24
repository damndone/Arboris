# Contributing to Arboris

[中文读者](README.zh-CN.md)：可以用中文提交 issue 和 PR 说明；代码与提交说明使用英文。

## Report a problem or suggest a change

Open an [issue](https://github.com/damndone/Arboris/issues/new/choose). For a wrong number, include the
smallest data set and settings that reproduce it, the value you expected and where that value comes from.
Do not attach private or personal data. Report security problems as described in [SECURITY.md](SECURITY.md).

## Set up

Follow [Quick start](README.md#quick-start) to install and start Arboris. The
[developer handbook](docs/manual/README.md#for-people-extending-arboris) explains the architecture and
how to add an operation, model or test.

## Make a change

1. Agree on the scope in an issue first when the change is more than a small fix.
2. Branch from `main`.
3. Add the smallest test that fails without your change.
4. Run the checks below, then open a pull request against `main`.

```bash
.venv/bin/python -m pytest
(cd frontend && npm test && npm run typecheck && npm run lint)
python3 scripts/lint_rules.py
```

[`AGENTS.md`](AGENTS.md) holds the full project rules, for people and coding agents. The ones that most
often affect a contribution:

- Numbers on the default path stay bit-identical. Never widen a reference tolerance.
- New statistics are checked against at least two independent reference implementations.
- Every capability works in the interface without a model. The GUI, the CLI and the Agent call the same
  declared operation.
- When a method cannot be computed, refuse and name the cause.
- No code comments; rename or add a test instead. Docstrings are fine.
- A new dependency needs approval first.

## License

Contributions are accepted under the project license, [AGPL-3.0-only](LICENSE).

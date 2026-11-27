"""Path and retained-byte parsers must agree on approved export inputs."""
import pytest

from workbench import config, jsonl_store


@pytest.mark.parametrize("raw, expected_error", [
    (b'{"event":"ready"}\r\n{"event":', None),
    ('{"value":"A\u2028B"}\r{"event":"next"}\r'.encode(), None),
    (b'{"event":"ready"}\r\n?\r\n', "invalid JSONL record at line 2"),
    (b'{"event":"ready"}\r\n[]\r\n', "JSONL record at line 2 is not an object"),
])
def test_retained_workflow_bytes_preserve_path_reader_outcomes(tmp_path, raw, expected_error):
    path = tmp_path / "workflow.jsonl"
    path.write_bytes(raw)
    if expected_error:
        for read in (lambda: jsonl_store.read_jsonl(path), lambda: jsonl_store.parse_jsonl(raw)):
            with pytest.raises(ValueError, match=expected_error):
                read()
    else:
        assert jsonl_store.parse_jsonl(raw) == jsonl_store.read_jsonl(path)


@pytest.mark.parametrize("raw", [b"", b"max_rows: 23\r\nfuture_option: true\r\n", b"[]\n", b"\xff"])
def test_retained_config_bytes_preserve_path_loader_outcomes(tmp_path, raw):
    path = tmp_path / "config.yml"
    path.write_bytes(raw)
    try:
        expected = config.load_config(path)
    except ValueError as error:
        with pytest.raises(type(error)) as result:
            config.parse_config(raw, path=path)
        assert str(result.value) == str(error)
    else:
        assert config.parse_config(raw, path=path) == expected

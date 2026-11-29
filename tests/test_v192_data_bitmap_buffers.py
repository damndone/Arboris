from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, columns_from_registered_frame


def test_registered_frame_borrows_validity_buffer_at_native_boundary(monkeypatch):
    native = bitmaps.library()
    if native is None:
        pytest.skip("optional native/data_core build absent")
    pack = bitmaps.pack
    native_pack = native.arboris_data_pack
    sources, received = [], []

    def capture_source(valid):
        sources.append(valid)
        return pack(valid)

    def capture_native(address, rows, output, length):
        received.append((address, rows))
        return native_pack(address, rows, output, length)

    monkeypatch.setattr(bitmaps, "pack", capture_source)
    monkeypatch.setattr(native, "arboris_data_pack", capture_native)
    record = {"artifact_id": "raw", "sha256": "0" * 64}
    pinned = SimpleNamespace(lmm_source_record=lambda *, artifact_id: record)
    frame = pd.DataFrame({"x": [1, None, 99, 2, None, 3, 4, 5, 6]})
    result = columns_from_registered_frame(pinned, "raw", frame, ["x"],
                                           labels={"user_missing_values": {"x": [99]}})
    assert result.columns["x"].validity.tobytes() == bytes([0xe9, 0x01])
    assert received == [(sources[0].ctypes.data, len(frame))]


@pytest.mark.parametrize("use_native", [True, False])
def test_readonly_noncanonical_bool_bit_order_and_padding(monkeypatch, use_native):
    if use_native and bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    if not use_native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    raw = np.array([255, 0, 128, 2, 1, 0, 7, 32, 128] * 9, dtype=np.uint8)
    raw.flags.writeable = False
    for flags in (raw, raw[::-2], raw[:0]):
        expected = np.packbits(flags != 0, bitorder="little")
        actual = bitmaps.pack(flags.view(np.bool_))
        np.testing.assert_array_equal(actual, expected)

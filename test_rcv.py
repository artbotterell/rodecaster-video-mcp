"""Run: python3 test_rcv.py"""
import struct

from rcv import decode, encode

# Byte-for-byte frame from PROTOCOL.md: /show/LastRecording ,s ""
DOC_FRAME = bytes.fromhex(
    "1c000000"
    "2f73686f772f4c6173745265636f7264696e6700"
    "2c730000"
    "00000000"
)


def test_doc_frame():
    assert encode("/show/LastRecording", "") == DOC_FRAME
    assert decode(DOC_FRAME[4:]) == ("/show/LastRecording", [""])


def test_byte_orders():
    f = encode("/device/button", 2, 1)
    assert struct.unpack_from("<I", f)[0] == len(f) - 4          # prefix little-endian
    assert f[-8:] == bytes.fromhex("00000002 00000001")         # args big-endian


def test_round_trip_types():
    for args in [(), (1,), (0.5,), ("scene", 2), (True,)]:
        addr, got = decode(encode("/x/y", *args)[4:])
        assert addr == "/x/y"
        assert got == [int(a) if isinstance(a, bool) else a for a in args]


if __name__ == "__main__":
    test_doc_frame(); test_byte_orders(); test_round_trip_types()
    print("ok")

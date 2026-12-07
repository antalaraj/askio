"""Pure-Python minimal MaxMind DB (.mmdb) binary builder for synthetic GeoLite2 tests."""

from __future__ import annotations

import ipaddress
import struct
import time
from typing import Any

_METADATA_MARKER = b"\xab\xcd\xefMaxMind.com"


def _encode_ctrl_and_size(type_num: int, size: int) -> bytes:
    if size < 29:
        size_bits = size
        extra = b""
    elif size < 285:
        size_bits = 29
        extra = bytes([size - 29])
    else:
        size_bits = 30
        extra = struct.pack("!H", size - 285)

    if type_num <= 7:
        return bytes([(type_num << 5) | size_bits]) + extra
    return bytes([size_bits, type_num - 7]) + extra


def _encode_uint(val: int, *, force_type: int | None = None) -> bytes:
    if force_type == 5:
        raw = val.to_bytes(2, "big") if val else b""
        return _encode_ctrl_and_size(5, len(raw)) + raw
    if force_type == 6:
        raw = val.to_bytes(4, "big") if val else b""
        return _encode_ctrl_and_size(6, len(raw)) + raw
    if force_type == 9:
        raw = val.to_bytes(8, "big") if val else b""
        return _encode_ctrl_and_size(9, len(raw)) + raw
    if val == 0:
        return _encode_ctrl_and_size(6, 0)
    raw = val.to_bytes((val.bit_length() + 7) // 8, "big")
    type_num = 6 if len(raw) <= 4 else 9
    return _encode_ctrl_and_size(type_num, len(raw)) + raw


def encode_mmdb_value(val: Any) -> bytes:
    if isinstance(val, bool):
        return _encode_ctrl_and_size(14, 1 if val else 0)
    if isinstance(val, int):
        return _encode_uint(val)
    if isinstance(val, float):
        return _encode_ctrl_and_size(3, 8) + struct.pack("!d", val)
    if isinstance(val, str):
        raw = val.encode("utf-8")
        return _encode_ctrl_and_size(2, len(raw)) + raw
    if isinstance(val, list):
        header = _encode_ctrl_and_size(11, len(val))
        return header + b"".join(encode_mmdb_value(item) for item in val)
    if isinstance(val, dict):
        header = _encode_ctrl_and_size(7, len(val))
        parts = [header]
        for k, v in val.items():
            parts.append(encode_mmdb_value(str(k)))
            parts.append(encode_mmdb_value(v))
        return b"".join(parts)
    raise TypeError(f"Unsupported MMDB test type: {type(val)!r}")


class _TrieNode:
    __slots__ = ("left", "right", "data_offset")

    def __init__(self) -> None:
        self.left: _TrieNode | int | None = None
        self.right: _TrieNode | int | None = None
        self.data_offset: int | None = None


def _encode_metadata(metadata: dict[str, Any]) -> bytes:
    header = _encode_ctrl_and_size(7, len(metadata))
    parts = [header]
    uint_types = {
        "binary_format_major_version": 5,
        "binary_format_minor_version": 5,
        "ip_version": 5,
        "record_size": 5,
        "node_count": 6,
        "build_epoch": 9,
    }
    for k, v in metadata.items():
        parts.append(encode_mmdb_value(str(k)))
        if k in uint_types and isinstance(v, int):
            parts.append(_encode_uint(v, force_type=uint_types[k]))
        else:
            parts.append(encode_mmdb_value(v))
    return b"".join(parts)


def build_synthetic_geolite2_city_mmdb(
    entries: list[tuple[str, dict[str, Any]]],
    *,
    build_epoch: int | None = None,
) -> bytes:
    """
    Build a valid MaxMind DB IPv6 binary tree (supporting both IPv4 via ::/96 and IPv6)
    readable by `geoip2.database.Reader` / `maxminddb` C & pure-Python readers.
    """
    data_buf = bytearray()
    root = _TrieNode()

    def _alloc_data(record: dict[str, Any]) -> int:
        offset = len(data_buf)
        data_buf.extend(encode_mmdb_value(record))
        return offset

    for cidr, record in entries:
        net = ipaddress.ip_network(cidr, strict=False)
        if isinstance(net, ipaddress.IPv4Network):
            start_int = int(net.network_address)
            bits = 128
            prefix_len = 96 + net.prefixlen
        else:
            start_int = int(net.network_address)
            bits = 128
            prefix_len = net.prefixlen

        data_offset = _alloc_data(record)
        node = root
        for bit_idx in range(prefix_len):
            shift = bits - 1 - bit_idx
            bit = (start_int >> shift) & 1
            is_last = bit_idx == (prefix_len - 1)
            if bit == 0:
                if is_last:
                    node.left = data_offset
                else:
                    if not isinstance(node.left, _TrieNode):
                        node.left = _TrieNode()
                    node = node.left
            else:
                if is_last:
                    node.right = data_offset
                else:
                    if not isinstance(node.right, _TrieNode):
                        node.right = _TrieNode()
                    node = node.right

    nodes: list[_TrieNode] = []

    def _collect(n: _TrieNode) -> int:
        idx = len(nodes)
        nodes.append(n)
        if isinstance(n.left, _TrieNode):
            _collect(n.left)
        if isinstance(n.right, _TrieNode):
            _collect(n.right)
        return idx

    _collect(root)
    node_count = max(1, len(nodes))
    node_ids = {id(n): i for i, n in enumerate(nodes)}

    tree_buf = bytearray()
    for n in nodes:
        for child in (n.left, n.right):
            if child is None:
                val = node_count
            elif isinstance(child, _TrieNode):
                val = node_ids[id(child)]
            else:
                # Data pointer in MMDB: node_count + separator(16) + offset_in_data_section
                val = node_count + 16 + child
            tree_buf.extend(val.to_bytes(3, "big"))

    metadata = {
        "binary_format_major_version": 2,
        "binary_format_minor_version": 0,
        "build_epoch": int(build_epoch if build_epoch is not None else time.time()),
        "database_type": "GeoLite2-City",
        "description": {"en": "Askio Synthetic GeoLite2 City Test DB"},
        "ip_version": 6,
        "languages": ["en"],
        "node_count": node_count,
        "record_size": 24,
    }
    return bytes(tree_buf) + (b"\x00" * 16) + bytes(data_buf) + _METADATA_MARKER + _encode_metadata(metadata)

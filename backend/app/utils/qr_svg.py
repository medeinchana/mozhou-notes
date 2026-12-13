"""Pure-Python zero-dependency ISO/IEC 18004 QR Code SVG generator (Versions 1-10, EC Level L)."""
from __future__ import annotations

from typing import List, Optional, Tuple

# (total_codewords, ec_codewords_per_block, num_blocks_group1, data_per_block_g1, num_blocks_group2, data_per_block_g2)
_VERSION_L_SPECS: dict[int, Tuple[int, int, int, int, int, int]] = {
    1: (26, 7, 1, 19, 0, 0),
    2: (44, 10, 1, 34, 0, 0),
    3: (70, 15, 1, 55, 0, 0),
    4: (100, 20, 1, 80, 0, 0),
    5: (134, 26, 1, 108, 0, 0),
    6: (172, 18, 2, 68, 0, 0),
    7: (196, 20, 2, 78, 0, 0),
    8: (242, 24, 2, 97, 0, 0),
    9: (292, 30, 2, 116, 0, 0),
    10: (346, 18, 2, 68, 2, 69),
}

_ALIGN_POS: dict[int, List[int]] = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        root = _GF_EXP[i]
        for j, coeff in enumerate(poly):
            nxt[j] ^= coeff
            nxt[j + 1] ^= _gf_mul(coeff, root)
        poly = nxt
    return poly


def _rs_encode(data: List[int], ec_len: int) -> List[int]:
    gen = _rs_generator(ec_len)
    rem = [0] * ec_len
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        if factor:
            for i in range(ec_len):
                rem[i] ^= _gf_mul(gen[i + 1], factor)
    return rem


def _format_bits_level_l(mask: int) -> int:
    # EC Level L = 0b01
    data = (0b01 << 3) | (mask & 0b111)
    rem = data << 10
    for i in range(4, -1, -1):
        if rem & (1 << (i + 10)):
            rem ^= 0x537 << i
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(ver: int) -> int:
    rem = ver << 12
    for i in range(5, -1, -1):
        if rem & (1 << (i + 12)):
            rem ^= 0x1F25 << i
    return (ver << 12) | rem


def _encode_codewords(payload: bytes) -> Tuple[int, List[int]]:
    n = len(payload)
    chosen_ver = 0
    for ver, (_, _, b1, d1, b2, d2) in _VERSION_L_SPECS.items():
        cap = b1 * d1 + b2 * d2
        len_bits = 8 if ver <= 9 else 16
        needed_bytes = (4 + len_bits + n * 8 + 7) // 8
        if needed_bytes <= cap:
            chosen_ver = ver
            break
    if not chosen_ver:
        raise ValueError("QR payload too long (max ~270 bytes)")

    _, ec_len, b1, d1, b2, d2 = _VERSION_L_SPECS[chosen_ver]
    total_data = b1 * d1 + b2 * d2
    bits: List[int] = [0, 1, 0, 0]  # Byte mode = 0100
    len_width = 8 if chosen_ver <= 9 else 16
    for i in range(len_width - 1, -1, -1):
        bits.append((n >> i) & 1)
    for byte in payload:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)

    max_bits = total_data * 8
    bits.extend([0] * min(4, max_bits - len(bits)))
    while len(bits) % 8 != 0:
        bits.append(0)

    data_bytes = [
        sum(bits[idx + b] << (7 - b) for b in range(8))
        for idx in range(0, len(bits), 8)
    ]
    pad_seq = (0xEC, 0x11)
    p_idx = 0
    while len(data_bytes) < total_data:
        data_bytes.append(pad_seq[p_idx % 2])
        p_idx += 1

    blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []
    pos = 0
    for count, size in ((b1, d1), (b2, d2)):
        for _ in range(count):
            blk = data_bytes[pos : pos + size]
            pos += size
            blocks.append(blk)
            ec_blocks.append(_rs_encode(blk, ec_len))

    interleaved: List[int] = []
    max_d = max(d1, d2)
    for col in range(max_d):
        for blk in blocks:
            if col < len(blk):
                interleaved.append(blk[col])
    for col in range(ec_len):
        for eblk in ec_blocks:
            interleaved.append(eblk[col])
    return chosen_ver, interleaved


def build_qr_matrix(text: str) -> List[List[bool]]:
    ver, codewords = _encode_codewords(text.encode("utf-8"))
    size = 17 + 4 * ver
    grid: List[List[Optional[bool]]] = [[None] * size for _ in range(size)]
    is_func: List[List[bool]] = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, val: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            is_func[r][c] = True

    def _place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_ring = dr in (0, 6) or dc in (0, 6)
                    in_core = 2 <= dr <= 4 and 2 <= dc <= 4
                    _set_func(r, c, bool(in_outer and (on_ring or in_core)))

    _place_finder(0, 0)
    _place_finder(0, size - 7)
    _place_finder(size - 7, 0)

    for i in range(8, size - 8):
        _set_func(6, i, i % 2 == 0)
        _set_func(i, 6, i % 2 == 0)

    centers = _ALIGN_POS[ver]
    for cr in centers:
        for cc in centers:
            if (cr == 6 and cc == 6) or (cr == 6 and cc == size - 7) or (cr == size - 7 and cc == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = max(abs(dr), abs(dc)) in (0, 2)
                    _set_func(cr + dr, cc + dc, val)

    # Reserve format info & dark module
    for i in range(9):
        if i != 6:
            _set_func(8, i, False)
            _set_func(i, 8, False)
    for i in range(8):
        _set_func(8, size - 1 - i, False)
        _set_func(size - 1 - i, 8, False)
    _set_func(size - 8, 8, True)

    if ver >= 7:
        vbits = _version_bits(ver)
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            r, c = i // 3, size - 11 + (i % 3)
            _set_func(r, c, bit)
            _set_func(c, r, bit)

    # Place data bits
    bit_stream: List[int] = []
    for cw in codewords:
        for i in range(7, -1, -1):
            bit_stream.append((cw >> i) & 1)

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[row][c]:
                    val = bool(bit_stream[bit_idx]) if bit_idx < len(bit_stream) else False
                    bit_idx += 1
                    # Mask 0: (row + c) % 2 == 0
                    if (row + c) % 2 == 0:
                        val = not val
                    grid[row][c] = val
        upward = not upward
        col -= 2

    fbits = _format_bits_level_l(0)
    for i in range(6):
        _set_func(8, i, bool((fbits >> (14 - i)) & 1))
    _set_func(8, 7, bool((fbits >> 8) & 1))
    _set_func(8, 8, bool((fbits >> 7) & 1))
    _set_func(7, 8, bool((fbits >> 6) & 1))
    for i in range(6):
        _set_func(5 - i, 8, bool((fbits >> (5 - i)) & 1))

    for i in range(7):
        _set_func(size - 1 - i, 8, bool((fbits >> (14 - i)) & 1))
    for i in range(8):
        _set_func(8, size - 8 + i, bool((fbits >> (7 - i)) & 1))

    return [[bool(cell) for cell in row] for row in grid]


def render_qr_svg(text: str, *, dark: str = "#103B34", light: str = "#FCFBF8", border: int = 3) -> str:
    matrix = build_qr_matrix(text)
    n = len(matrix)
    dim = n + border * 2
    rects: List[str] = []
    for r, row in enumerate(matrix):
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                w = c - start
                rects.append(f"M{start + border},{r + border}h{w}v1h-{w}z")
            else:
                c += 1
    path_d = "".join(rects)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'shape-rendering="crispEdges" role="img" aria-label="墨舟笔记配对二维码">'
        f'<rect width="{dim}" height="{dim}" rx="2.5" fill="{light}"/>'
        f'<path d="{path_d}" fill="{dark}"/>'
        f"</svg>"
    )

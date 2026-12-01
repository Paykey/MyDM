"""앱과 확장 프로그램 아이콘(PNG)을 표준 라이브러리만으로 그린다.

실행: python tools/make_icons.py
"""
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SS = 4  # 안티앨리어싱용 서브샘플 수(한 축당)


def _png(width, height, rgba_rows):
    raw = b"".join(b"\x00" + bytes(row) for row in rgba_rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def _in_rounded_rect(x, y, r):
    cx = min(max(x, r), 1 - r)
    cy = min(max(y, r), 1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def _in_triangle(x, y, a, b, c):
    def sign(p, q, r):
        return (p[0] - r[0]) * (q[1] - r[1]) - (q[0] - r[0]) * (p[1] - r[1])
    d1, d2, d3 = sign((x, y), a, b), sign((x, y), b, c), sign((x, y), c, a)
    neg = d1 < 0 or d2 < 0 or d3 < 0
    pos = d1 > 0 or d2 > 0 or d3 > 0
    return not (neg and pos)


def _in_arrow(x, y):
    shaft = 0.41 <= x <= 0.59 and 0.17 <= y <= 0.50
    head = _in_triangle(x, y, (0.22, 0.46), (0.78, 0.46), (0.5, 0.73))
    base = 0.22 <= x <= 0.78 and 0.79 <= y <= 0.87
    return shaft or head or base


def render(size):
    rows = []
    top, bottom = (59, 130, 246), (29, 78, 216)
    for py in range(size):
        row = []
        for px in range(size):
            bg = fg = 0
            for sy in range(SS):
                for sx in range(SS):
                    x = (px + (sx + 0.5) / SS) / size
                    y = (py + (sy + 0.5) / SS) / size
                    if _in_rounded_rect(x, y, 0.22):
                        bg += 1
                        if _in_arrow(x, y):
                            fg += 1
            total = SS * SS
            t = py / max(1, size - 1)
            base = [round(top[i] + (bottom[i] - top[i]) * t) for i in range(3)]
            if bg == 0:
                row += [0, 0, 0, 0]
                continue
            f = fg / bg
            color = [round(base[i] * (1 - f) + 255 * f) for i in range(3)]
            row += color + [round(255 * bg / total)]
        rows.append(row)
    return _png(size, size, rows)


def _ico(pngs):
    """여러 크기의 PNG를 Windows 아이콘(.ico) 하나로 묶는다 (Vista 이후 PNG 내장 형식)."""
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries, data = b"", b""
    for size, png in pngs:
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
        data += png
    return header + entries + data


def main():
    targets = [(os.path.join(ROOT, "extension", "icons"), (16, 32, 48, 128)),
               (os.path.join(ROOT, "app", "assets"), (64,))]
    for folder, sizes in targets:
        os.makedirs(folder, exist_ok=True)
        for s in sizes:
            path = os.path.join(folder, f"icon{s}.png")
            with open(path, "wb") as f:
                f.write(render(s))
            print("wrote", path)
    ico = os.path.join(ROOT, "app", "assets", "icon.ico")
    with open(ico, "wb") as f:
        f.write(_ico([(s, render(s)) for s in (16, 24, 32, 48, 64, 128, 256)]))
    print("wrote", ico)


if __name__ == "__main__":
    main()

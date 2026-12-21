#!/usr/bin/env python3
"""像素级比对（纯标准库，无 Pillow 依赖）。

用法：python3 tools/perf/pixdiff.py a.png b.png [--max-diff 0]
退出码：0 完全相同（或差异像素<=阈值），1 有差异，2 参数/格式错误。
支持 Chrome 截图常见的 8bit RGB/RGBA 非隔行 PNG。
"""
import argparse
import sys
import zlib


def _read_png(path):
    data = open(path, "rb").read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG: %s" % path)
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    idat = []
    while pos < len(data):
        length = int.from_bytes(data[pos:pos + 4], "big")
        ctype = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width = int.from_bytes(body[0:4], "big")
            height = int.from_bytes(body[4:8], "big")
            bit_depth = body[8]
            color_type = body[9]
            interlace = body[12]
        elif ctype == b"IDAT":
            idat.append(body)
        elif ctype == b"IEND":
            break
    if bit_depth != 8 or interlace != 0 or color_type not in (2, 6):
        raise ValueError("unsupported PNG (bit_depth=%s color_type=%s interlace=%s)"
                         % (bit_depth, color_type, interlace))
    channels = 3 if color_type == 2 else 4
    raw = zlib.decompress(b"".join(idat))
    stride = width * channels
    out = bytearray(width * height * channels)
    prev = bytearray(stride)
    pos = 0
    for y in range(height):
        ftype = raw[pos]
        pos += 1
        line = bytearray(raw[pos:pos + stride])
        pos += stride
        if ftype == 1:      # Sub
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif ftype == 2:    # Up
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:    # Average
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:    # Paeth
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        elif ftype != 0:
            raise ValueError("bad filter %s at row %s" % (ftype, y))
        out[y * stride:(y + 1) * stride] = line
        prev = line
    return width, height, channels, bytes(out)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("a")
    parser.add_argument("b")
    parser.add_argument("--max-diff", type=int, default=0,
                        help="允许的最大差异像素数（默认 0 = 像素级完全一致）")
    parser.add_argument("--max-channel", type=int, default=0,
                        help="允许的单通道最大差值（默认 0）")
    args = parser.parse_args()

    wa, ha, ca, pa = _read_png(args.a)
    wb, hb, cb, pb = _read_png(args.b)
    if (wa, ha, ca) != (wb, hb, cb):
        print("尺寸/通道不一致：%sx%s/%sch vs %sx%s/%sch" % (wa, ha, ca, wb, hb, cb))
        return 1
    diff_pixels = 0
    max_channel = 0
    first = None
    x0 = y0 = 10 ** 9
    x1 = y1 = -1
    step = ca
    for y in range(ha):
        row = y * wa * step
        for x in range(wa):
            i = row + x * step
            delta = 0
            for c in range(step):
                d = abs(pa[i + c] - pb[i + c])
                if d > delta:
                    delta = d
            if delta > args.max_channel:
                diff_pixels += 1
                if delta > max_channel:
                    max_channel = delta
                if first is None:
                    first = (x, y)
                x0, y0 = min(x0, x), min(y0, y)
                x1, y1 = max(x1, x), max(x1, y)
    print("尺寸 %sx%s，差异像素 %d / %d，最大通道差 %d"
          % (wa, ha, diff_pixels, wa * ha, max_channel))
    if diff_pixels:
        print("差异范围 x=%s..%s y=%s..%s，首个差异点 %s" % (x0, x1, y0, y1, first))
    ok = diff_pixels <= args.max_diff
    print("结论：%s" % ("像素级一致" if ok else "存在差异"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

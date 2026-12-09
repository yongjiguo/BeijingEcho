#!/usr/bin/env python3.11
"""为景点图片生成列表页缩略图。

- content/images/*.jpg → content/images/thumbs/*.webp（128px 宽，WEBP 压缩）
- 列表页 64px 显示尺寸的缩略图不再加载 1280-1600px 原图（22MB → ~0.5MB）
- 幂等：目标文件已存在则跳过
"""
from __future__ import annotations

import os
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'content' / 'images'
OUT = SRC / 'thumbs'
MAX_W = 128
QUALITY = 72


def main() -> None:
    OUT.mkdir(exist_ok=True)
    total_in = 0
    total_out = 0
    for f in sorted(os.listdir(SRC)):
        src_file = SRC / f
        if not f.lower().endswith(('.jpg', '.jpeg')) or not src_file.is_file():
            continue
        dest = OUT / (src_file.stem + '.webp')
        if dest.exists():
            total_out += dest.stat().st_size
            continue
        with Image.open(src_file) as im:
            im = im.convert('RGB')
            if im.width > MAX_W:
                im = im.resize((MAX_W, round(im.height * MAX_W / im.width)), Image.LANCZOS)
            im.save(dest, 'WEBP', quality=QUALITY, method=6)
        total_in += src_file.stat().st_size
        total_out += dest.stat().st_size

    count = len([f for f in os.listdir(OUT) if f.endswith('.webp')])
    print(f'完成：{count} 张缩略图')
    print(f'缩略图总体积: {total_out / 1024:.0f}KB（对应原图 {total_in / 1024 / 1024:.1f}MB）')


if __name__ == '__main__':
    main()

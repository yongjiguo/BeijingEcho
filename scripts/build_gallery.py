#!/usr/bin/env python3.11
"""把 douyin_images/ 的雪景图集构建为画廊静态资源。

- 每个文件夹映射为英文 slug（URL 子路径），图片压缩到 1600px 内 JPEG
- 生成 content/gallery.json（画册清单：slug/英文标题/中文原题/封面/图列表/原帖链接）
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'douyin_images'
OUT = ROOT / 'content' / 'gallery'
MAX_W = 1400
QUALITY = 78

# 文件夹 → (slug, 英文标题)
SLUGS: dict[str, tuple[str, str]] = {
    '北京初雪颐和园苏州街': ('suzhou-street-first-snow', 'Suzhou Street in First Snow'),
    '大雪北京紫禁城': ('heavy-snow-forbidden-city', 'The Forbidden City in Heavy Snow'),
    '大雪提前来了': ('early-heavy-snow', "An Early Heavy Snowfall"),
    '景山俯瞰故宫雪景': ('jingshan-snow-view', 'Jingshan Overlook: A Snowy Forbidden City'),
    '白塔初雪之约': ('white-dagoba-first-snow', "The White Dagoba's First Snow"),
    '白塔寺看雪': ('miaoying-temple-snow', 'Snow at Miaoying Temple'),
    '皇上四哥你赢了': ('emperor-yongzheng-you-win', 'Emperor Yongzheng, You Win!'),
    '落雪的故宫变成紫禁城': ('snow-falls-forbidden-city', 'Snow Turns It Back to the Forbidden City'),
    '雍和瑞雪': ('yonghe-temple-snow', 'Yonghe Temple in Auspicious Snow'),
    '雪后的颐和园红墙披素': ('summer-palace-red-walls-snow', 'Red Walls in White: Summer Palace After Snow'),
}


def clean_title(raw: str) -> str:
    """去掉话题标签、表情等，保留主标题中文。"""
    main = raw.split('#')[0].strip(' ❤️❄️😭🤍❅ \u3000')
    main = re.sub(r'[\U0001F300-\U0001FAFF\u2700-\u27BF\u2600-\u26FF]', '', main)
    return main.strip(' 　·.,!?！？')


def compress(src: Path, dest: Path) -> None:
    with Image.open(src) as im:
        im = im.convert('RGB')
        if im.width > MAX_W:
            im = im.resize((MAX_W, round(im.height * MAX_W / im.width)), Image.LANCZOS)
        im.save(dest, 'WEBP', quality=QUALITY, method=6)


def main() -> None:
    albums: list[dict] = []
    total_files = 0
    for folder in os.listdir(SRC):
        dd = SRC / folder
        if not dd.is_dir() or folder not in SLUGS:
            continue
        slug, title_en = SLUGS[folder]
        meta = json.loads((dd / 'manifest.json').read_text(encoding='utf-8'))
        album_dir = OUT / slug
        album_dir.mkdir(parents=True, exist_ok=True)

        images: list[str] = []
        idx = 0
        for f in meta['files']:
            src_file = dd / f['file']
            if not src_file.exists():
                continue
            idx += 1
            dest = album_dir / f'{idx:02d}.webp'
            if not dest.exists():
                compress(src_file, dest)
            images.append(f'gallery/{slug}/{dest.name}')
        total_files += len(images)
        cover = images[0] if images else ''
        albums.append({
            'slug': slug,
            'title': title_en,
            'titleZh': clean_title(meta.get('title') or folder),
            'source': meta.get('source') or '',
            'cover': cover,
            'count': len(images),
            'images': images,
        })
        print(f'{slug}: {len(images)}张 ← {folder}')

    (ROOT / 'content' / 'gallery.json').write_text(
        json.dumps({'albums': albums}, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8',
    )
    size = sum(
        os.path.getsize(os.path.join(r, f))
        for r, _, fs in os.walk(OUT) for f in fs
    )
    print(f'完成：{len(albums)}个画册 / {total_files}张 / {size / 1024 / 1024:.1f}MB')


if __name__ == '__main__':
    main()

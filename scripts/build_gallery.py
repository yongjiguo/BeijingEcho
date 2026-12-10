#!/usr/bin/env python3.11
"""把 douyin_images/ 的雪景图集构建为画廊静态资源。

- 每个文件夹映射为英文 slug（URL 子路径），图片压缩到 1600px 内 JPEG
- 生成 content/gallery.json（画册清单：slug/英文标题/中文原题/封面/图列表）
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
    '落雪的故宫变成紫禁城': ('snow-falls-forbidden-city', 'Snow Turns It Back to the Forbidden City'),
    '雍和瑞雪': ('yonghe-temple-snow', 'Yonghe Temple in Auspicious Snow'),
    '雪后的颐和园红墙披素': ('summer-palace-red-walls-snow', 'Red Walls in White: Summer Palace After Snow'),
    '慕田峪长城赏雪': ('mutianyu-great-wall-snow', 'Snow Day at Mutianyu Great Wall'),
    '中山公园雪景': ('zhongshan-park-snow', 'Zhongshan Park in Snow'),
    '古北水镇水墨': ('gubei-water-town', 'Gubei Water Town'),
}

# 画册合并：源文件夹的图片追加到目标画册末尾（不单独成册）
MERGES: dict[str, str] = {
    '皇上四哥你赢了': 'yonghe-temple-snow',
    '古北水镇雪后': 'gubei-water-town',
}

# 构建时旋转（PIL rotate 正值=逆时针）：源素材方向不正的画册在此声明
ROTATE: dict[str, int] = {
    '古北水镇水墨': 90,
}

# 手动撰写的完整中文副标题（抖音接口只返回约30字截断文案，故人工补齐）
SUBTITLE_OVERRIDES: dict[str, str] = {
    'suzhou-street-first-snow': '北京初雪，雪后的颐和园苏州街美哭了',
    'summer-palace-red-walls-snow': '雪后的颐和园红墙披素、金瓦覆雪，长廊静谧、昆明湖如镜，古建与雪色相映成画',
    'jingshan-snow-view': '雪落京城，景山俯瞰故宫绝色雪景，北京的这场雪把北平的浪漫都还给了这座城',
    'yonghe-temple-snow': '雍和瑞雪，红墙金瓦映白雪',
    'early-heavy-snow': '“大雪”节气居然提前来了，故宫角楼、北海琼岛、颐和园、天坛一夜银装素裹',
    'miaoying-temple-snow': '故宫没约上，转来白塔寺看雪，雪落到地面上，没什么人，安静得刚好',
    'snow-falls-forbidden-city': '落雪的故宫就变回了紫禁城（摄于2026年12月8日）',
    'heavy-snow-forbidden-city': '2026年12月6日，大雪落下，北京紫禁城一片素白',
    'white-dagoba-first-snow': '京城初雪，赴白塔初雪之约，揽一捧清雪，纳万般福运',
    'mutianyu-great-wall-snow': '今天不上班，今天长城赏雪',
    'zhongshan-park-snow': '中山公园雪景，坛台古柏披银装',
    'gubei-water-town': '长城脚下的冬日古镇，雪后的古北水镇美成一幅水墨画',
}

# 中文副标题的英文翻译（详情页与中文并排展示）
SUBTITLE_EN: dict[str, str] = {
    'suzhou-street-first-snow': "Beijing's first snow — Suzhou Street in the Summer Palace turns breathtakingly beautiful",
    'summer-palace-red-walls-snow': 'After the snowfall, red walls wear white and golden roofs glisten; the Long Corridor lies quiet, Kunming Lake mirrors the sky — ancient architecture and snow form a living painting',
    'jingshan-snow-view': "Snow falls on the capital; from Jingshan Hill the Forbidden City unfolds in its snowy splendor — this snowfall gives the city back all the romance of old Peiping",
    'yonghe-temple-snow': 'Auspicious snow at Yonghe Temple — red walls and golden roofs set against the white snow',
    'early-heavy-snow': "The 'Major Snow' solar term arrived early — the Forbidden City corner towers, Beihai's Jade Island, the Summer Palace and the Temple of Heaven all wrapped in silver overnight",
    'miaoying-temple-snow': "Couldn't get Forbidden City tickets, so came to see the snow at the White Dagoba Temple — snow on the ground, hardly anyone around, perfectly peaceful",
    'snow-falls-forbidden-city': 'When snow falls, the Palace Museum becomes the Forbidden City again (shot on Dec 8, 2026)',
    'heavy-snow-forbidden-city': 'December 6, 2026 — heavy snow fell, and the Forbidden City in Beijing turned a pristine white',
    'white-dagoba-first-snow': "The capital's first snow — keeping a date with the White Dagoba, scooping up a handful of pure snow to welcome every good fortune",
    'mutianyu-great-wall-snow': 'No work today — enjoying the snow at the Great Wall instead',
    'zhongshan-park-snow': 'Snow at Zhongshan Park — altar terraces and ancient cypresses dressed in white',
    'gubei-water-town': "A winter town at the foot of the Great Wall — after snowfall, Gubei Water Town turns into a living ink painting",
}


def clean_title(raw: str) -> str:
    """去掉话题标签、表情等，保留主标题中文。"""
    main = raw.split('#')[0].strip(' ❤️❄️😭🤍❅ \u3000')
    main = re.sub(r'[\U0001F300-\U0001FAFF\u2700-\u27BF\u2600-\u26FF]', '', main)
    return main.strip(' 　·.,!?！？')


def compress(src: Path, dest: Path, rotate: int = 0) -> None:
    with Image.open(src) as im:
        im = im.convert('RGB')
        if rotate:
            im = im.rotate(rotate, expand=True)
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
        rotate = ROTATE.get(folder, 0)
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
                compress(src_file, dest, rotate)
            images.append(f'gallery/{slug}/{dest.name}')
        total_files += len(images)
        cover = images[0] if images else ''
        albums.append({
            'slug': slug,
            'title': title_en,
            'titleZh': SUBTITLE_OVERRIDES.get(slug, clean_title(meta.get('title') or folder)),
            'subtitleEn': SUBTITLE_EN.get(slug, ''),
            'cover': cover,
            'count': len(images),
            'images': images,
        })
        print(f'{slug}: {len(images)}张 ← {folder}')

    # 处理合并画册：源文件夹图片接续编号追加到目标画册
    for folder, target_slug in MERGES.items():
        dd = SRC / folder
        album = next((a for a in albums if a['slug'] == target_slug), None)
        if not dd.is_dir() or album is None:
            continue
        album_dir = OUT / target_slug
        meta = json.loads((dd / 'manifest.json').read_text(encoding='utf-8'))
        added = 0
        for f in meta['files']:
            src_file = dd / f['file']
            if not src_file.exists():
                continue
            album['count'] += 1
            dest = album_dir / f"{album['count']:02d}.webp"
            if not dest.exists():
                compress(src_file, dest)
            album['images'].append(f'gallery/{target_slug}/{dest.name}')
            added += 1
        total_files += added
        print(f'{folder} → 合并进 {target_slug}：+{added}张（共{album["count"]}张）')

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

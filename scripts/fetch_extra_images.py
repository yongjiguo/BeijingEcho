#!/usr/bin/env python3.11
"""从 Wikimedia Commons 抓取景点补充图片（GitHub Actions runner 上执行）。

本机网络对 Wikimedia 阻断时，由海外 runner 执行本脚本：
按分类检索 CC 协议横向大图 → 下载 1600px 版本 → 压缩 →
追加到 content/spots.json 对应景点的 images 数组（保留原主图在首位）。
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
import unicodedata
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
API = 'https://commons.wikimedia.org/w/api.php'
UA = 'BeijingEchoContentBot/1.0 (github.com/yongjiguo/BeijingEcho)'

# 每个分类最多取 1 张，按顺序凑够 --max 张为止；前面的分类视角更典型。
CATEGORIES: dict[str, list[str]] = {
    'forbidden-city': [
        'Category:Hall of Supreme Harmony (Beijing)',
        'Category:Corner towers of the Forbidden City',
        'Category:Meridian Gate (Beijing)',
        'Category:Gate of Divine Might (Beijing)',
        'Category:Hall of Preserving Harmony',
        'Category:Forbidden City',
    ],
}

ALLOWED_LICENSES = ('CC BY', 'CC0', 'Public domain')
MIN_WIDTH = 1600
MIN_HEIGHT = 800
RATIO_MIN, RATIO_MAX = 0.8, 2.4
# 自动模式下排除：人物照、展品模型、室内陈设等不适合做景点图的标题
AUTO_EXCLUDE = re.compile(
    r'portrait|people|person|woman|man |tourist|visitor|model|museum|'
    r'exhibition|display case|interior of (hall|palace) room',
    re.I,
)


def clean_html(text: str) -> str:
    """extmetadata 的作者/协议字段是 HTML 片段，去标签并解码实体。"""
    text = re.sub(r'<[^>]+>', '', text or '')
    text = html.unescape(text)
    text = unicodedata.normalize('NFKC', text).strip()
    return re.sub(r'\s+', ' ', text)


def license_ok(value: str) -> bool:
    v = value.strip().lower()
    return any(v.startswith(p.lower()) or p.lower() in v for p in ALLOWED_LICENSES)


def candidates(category: str) -> list[dict]:
    """列出分类下满足协议/尺寸/比例要求的 JPEG 候选，按文件名稳定排序。"""
    params = {
        'action': 'query', 'format': 'json',
        'generator': 'categorymembers',
        'gcmtitle': category, 'gcmtype': 'file', 'gcmlimit': '50',
        'prop': 'imageinfo',
        'iiprop': 'url|size|mime|extmetadata',
        'iiurlwidth': '1600',
    }
    resp = requests.get(API, params=params, headers={'User-Agent': UA}, timeout=30)
    resp.raise_for_status()
    pages = (resp.json().get('query') or {}).get('pages') or {}
    out: list[dict] = []
    for page in pages.values():
        info = (page.get('imageinfo') or [{}])[0]
        meta = info.get('extmetadata') or {}
        license_name = clean_html(meta.get('LicenseShortName', {}).get('value', ''))
        width, height = info.get('width') or 0, info.get('height') or 0
        mime = info.get('mime') or ''
        title = str(page.get('title') or '')
        if 'jpeg' not in mime:
            continue
        if not license_ok(license_name):
            continue
        if width < MIN_WIDTH or height < MIN_HEIGHT:
            continue
        ratio = width / height if height else 0
        if not (RATIO_MIN <= ratio <= RATIO_MAX):
            continue
        # 排除地图、平面图、拼贴等非实拍内容
        if re.search(r'\b(map|plan|diagram|chart|collage|logo)\b', title, re.I):
            continue
        out.append({
            'title': title,
            'thumb': info.get('thumburl') or info.get('url'),
            'width': width, 'height': height,
            'license': license_name,
            'artist': clean_html(meta.get('Artist', {}).get('value', 'Unknown')),
        })
    out.sort(key=lambda c: c['title'].lower())
    return out


def fetch_exact(titles: list[str]) -> list[dict]:
    """按精确文件标题取图信息（人工精选模式）。"""
    params = {
        'action': 'query', 'format': 'json',
        'titles': '|'.join(titles),
        'prop': 'imageinfo',
        'iiprop': 'url|size|mime|extmetadata',
        'iiurlwidth': '1600',
    }
    resp = requests.get(API, params=params, headers={'User-Agent': UA}, timeout=30)
    resp.raise_for_status()
    out: list[dict] = []
    for page in (resp.json().get('query') or {}).get('pages', {}).values():
        if 'missing' in page:
            print(f"  跳过不存在的文件：{page.get('title')}")
            continue
        info = (page.get('imageinfo') or [{}])[0]
        meta = info.get('extmetadata') or {}
        license_name = clean_html(meta.get('LicenseShortName', {}).get('value', ''))
        out.append({
            'title': str(page.get('title') or ''),
            'thumb': info.get('thumburl') or info.get('url'),
            'width': info.get('width') or 0,
            'height': info.get('height') or 0,
            'license': license_name,
            'artist': clean_html(meta.get('Artist', {}).get('value', 'Unknown')),
        })
    return out


def download(url: str, dest: Path) -> None:
    resp = requests.get(url, headers={'User-Agent': UA}, timeout=60)
    resp.raise_for_status()
    dest.write_bytes(resp.content)


def compress(path: Path, max_width: int = 1600, quality: int = 82) -> None:
    """统一压到 1600px 宽以内，与现有景点图风格一致。"""
    from PIL import Image
    with Image.open(path) as image:
        image = image.convert('RGB')
        if image.width > max_width:
            image = image.resize(
                (max_width, round(image.height * max_width / image.width)),
                Image.LANCZOS,
            )
        image.save(path, 'JPEG', quality=quality, optimize=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spot', default='forbidden-city')
    parser.add_argument('--max', type=int, default=3)
    parser.add_argument('--branch', default='content-images-trial')
    parser.add_argument(
        '--list', action='store_true',
        help='只打印各分类候选清单（标题/尺寸/协议/作者），不下载',
    )
    parser.add_argument(
        '--files', default='',
        help="人工精选模式：'|' 分隔的精确文件标题（维基文件名禁止竖线，可安全作分隔符；"
             '文件名常含逗号，不能用逗号分隔）',
    )
    args = parser.parse_args()

    spots_path = ROOT / 'content' / 'spots.json'
    data = json.loads(spots_path.read_text(encoding='utf-8'))
    spot = next((s for s in data['spots'] if s['id'] == args.spot), None)
    if spot is None:
        print(f'未找到景点 {args.spot}', file=sys.stderr)
        return 1

    # 列清单模式：打印候选后直接返回（供人工精选）
    if args.list:
        for category in CATEGORIES.get(args.spot, []):
            print(f'== {category} ==')
            try:
                for pick in candidates(category):
                    print(
                        f"  {pick['title']} | {pick['width']}x{pick['height']}"
                        f" | {pick['license']} | {pick['artist']}"
                    )
            except Exception as exc:
                print(f'  检索失败：{exc}')
            time.sleep(1)
        return 0

    images_dir = ROOT / 'content' / 'images'

    # 人工精选模式：按指定文件标题下载
    if args.files:
        picks = fetch_exact([t.strip() for t in args.files.split('|') if t.strip()])
    else:
        picks = []
        for category in CATEGORIES.get(args.spot, []):
            if len(picks) >= args.max:
                break
            print(f'检索分类 {category} ...')
            try:
                cands = [
                    c for c in candidates(category) if not AUTO_EXCLUDE.search(c['title'])
                ]
            except Exception as exc:
                print(f'  分类检索失败，跳过：{exc}')
                continue
            picks.extend(cands)
        picks = picks[: args.max]

    added: list[dict] = []
    for pick in picks:
        index = len(spot.get('images') or []) + len(added) + 1
        filename = f'spot-{args.spot}-{index}.jpg'
        dest = images_dir / filename
        if dest.exists():
            # 人工重选时跳过已合格文件（如 -4 角楼照），按需先删除不合格文件
            print(f"  已存在，跳过：{filename}")
            continue
        print(
            f"  选用 {pick['title']} | {pick['width']}x{pick['height']}"
            f" | {pick['license']} | {pick['artist']}"
        )
        try:
            download(pick['thumb'], dest)
            compress(dest)
        except Exception as exc:
            print(f'  下载失败，跳过：{exc}')
            dest.unlink(missing_ok=True)
            continue
        credit = f"Photo: {pick['artist']}, {pick['license']} · via Wikimedia Commons"
        added.append({'url': f'images/{filename}', 'credit': credit})
        time.sleep(1)  # Wikimedia 要求的礼貌抓取速率

    if not added:
        print('没有新增任何图片', file=sys.stderr)
        return 1

    spot['images'] = (spot.get('images') or []) + added
    spots_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8'
    )
    print(f"已为 {args.spot} 追加 {len(added)} 张图片（目标分支 {args.branch}）")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

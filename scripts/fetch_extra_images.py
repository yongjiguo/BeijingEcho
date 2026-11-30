#!/usr/bin/env python3.11
"""从 Wikimedia Commons 批量抓取景点图片（GitHub Actions runner 上执行）。

本机网络对 Wikimedia 阻断时，由海外 runner 执行本脚本：
按景点分类映射检索 CC 协议横向大图 → 下载 1600px 版本 → 压缩 →
追加到 content/spots.json 对应景点的 images 数组（保留原主图在首位）。

模式：
  --list            只打印候选清单，不下载（供人工精选）
  --files 'A|B'     按精确文件标题下载（'|' 分隔，文件名常含逗号）
  --all             批量模式：跑 CATEGORIES 表里全部景点
  --only id1,id2    批量模式：只跑指定景点
  （默认单景点自动模式：--spot id）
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

ALLOWED_LICENSES = ('CC BY', 'CC0', 'Public domain')
MIN_WIDTH = 1600
MIN_HEIGHT = 800
RATIO_MIN, RATIO_MAX = 0.8, 2.4
# 自动模式排除：人物照、展品模型、室内陈设、地图、档案照、交通工具、活动特写等
AUTO_EXCLUDE = re.compile(
    r'portrait|people|person|woman|man |tourist|visitor|model|museum shop|'
    r'exhibition|display case|map|plan|diagram|chart|collage|logo|'
    r'painting|drawing|ink |stamp|postcard|vintage|archive|black and white|'
    r'metro|subway|station|\bbus\b|bicycle|tricycle|wheel|\bcars?\b|'
    r'ceremony|festival|lantern|1900|1910|1920|1930',
    re.I,
)

# 人工调优的专属搜索词：按景点英文名自动生成的搜索词效果不佳时使用
SEARCH_OVERRIDES: dict[str, str] = {
    'shichahai': 'Houhai lake boat Beijing',
    'nanluoguxiang': 'Nanluoguxiang hutong Beijing',
    'guozijian-confucius-temple': 'Guozijian Beijing pavilion',
    'summer-palace': 'Summer Palace Kunming Lake boat Beijing',
    'old-summer-palace': 'Yuanmingyuan ruins stone Beijing',
    'wangfujing': 'Wangfujing street pedestrian Beijing',
    'ming-tombs': 'Sacred Way Ming Tombs Beijing',
    'capital-museum': 'Capital Museum Beijing exterior',
    'dongjiaominxiang': 'Former Legation Quarter building Beijing',
    'juyongguan': 'Juyongguan cloud platform pass Beijing',
    'ditan-park': 'Temple of Earth altar Beijing park',
    'ritan-park': 'Ritan park temple sun altar Beijing',
    'wofu-temple': 'Wofo Temple reclining Buddha Beijing',
    'lugou-bridge': 'Lugou Bridge lion carving Beijing',
    'yuandadu-park': 'Yuan Dadu sculpture park Beijing',
    'huguang-guild-hall': 'Huguang Guild Hall theatre Beijing',
}

# 每个景点的 Commons 候选分类（按视角典型度排序，每分类取 1 张直到凑够）。
# 分类名拿不准的景点给多个命名变体兜底；分类不存在或无合格图时景点少几张，
# 失败景点会在日志汇总，便于后续人工补。
CATEGORIES: dict[str, list[str]] = {
    # ---- 热度 100 ----
    'temple-of-heaven': [
        'Category:Hall of Prayer for Good Harvests',
        'Category:Temple of Heaven',
    ],
    'badaling-great-wall': ['Category:Badaling'],
    'mutianyu-great-wall': ['Category:Mutianyu'],
    'summer-palace': [
        'Category:Tower of Buddhist Incense',
        'Category:Kunming Lake',
        'Category:Summer Palace',
    ],
    'tiananmen-square': [
        'Category:Tiananmen Square',
        'Category:Tiananmen',
    ],
    # ---- 热度 90 ----
    'jingshan-park': ['Category:Jingshan Park'],
    'beihai-park': [
        'Category:Beihai Park',
        'Category:White Dagoba (Beijing)',
    ],
    'shichahai': ['Category:Shichahai'],
    'nanluoguxiang': ['Category:Nanluoguxiang'],
    'yonghe-temple': ['Category:Yonghe Temple'],
    'qianmen-dashilan': [
        'Category:Dashilanr',
        'Category:Qianmen Street',
        'Category:Qianmen',
    ],
    'old-summer-palace': [
        'Category:Old Summer Palace',
        'Category:Dashuifa',
    ],
    '798-art-zone': ['Category:798 Art Zone'],
    'wangfujing': ['Category:Wangfujing'],
    'prince-gong-mansion': ['Category:Prince Gong Mansion'],
    'national-museum': ['Category:National Museum of China'],
    'olympic-green': [
        'Category:Beijing National Stadium',
        'Category:Olympic Green',
    ],
    # ---- 热度 80 ----
    'guozijian-confucius-temple': [
        'Category:Beijing Temple of Confucius',
        'Category:Guozijian (Beijing)',
    ],
    'ming-tombs': ['Category:Ming Dynasty Tombs', 'Category:Changling (Ming Dynasty Tombs)'],
    'drum-bell-towers': [
        'Category:Beijing Drum Tower',
        'Category:Beijing Bell Tower',
    ],
    'houhai': ['Category:Houhai'],
    'panjiayuan-market': ['Category:Panjiayuan Market'],
    'fragrant-hills': ['Category:Fragrant Hills'],
    'beijing-zoo': ['Category:Beijing Zoo'],
    'simatai': ['Category:Simatai'],
    'juyongguan': ['Category:Juyongguan'],
    'silk-street': ['Category:Silk Street', 'Category:Silk Market Beijing'],
    'hongqiao-market': ['Category:Hongqiao Market'],
    # ---- 热度 70 ----
    'liulichang': ['Category:Liulichang'],
    'ancient-observatory': ['Category:Beijing Ancient Observatory'],
    'capital-museum': ['Category:Capital Museum'],
    'ming-city-wall-park': [
        'Category:Ming City Wall Relics Park',
        'Category:Ming City Wall (Beijing)',
    ],
    'baita-temple': ['Category:Miaoying Temple'],
    'dongjiaominxiang': [
        'Category:Dongjiaominxiang',
        'Category:Beijing Legation Quarter',
    ],
    'soong-ching-ling': ['Category:Former Residence of Soong Ching-ling'],
    'ditan-park': ['Category:Temple of Earth (Beijing)', 'Category:Ditan'],
    'ritan-park': ['Category:Temple of the Sun (Beijing)', 'Category:Ritan'],
    'taimiao': ['Category:Imperial Ancestral Temple'],
    'zhongshan-park': ['Category:Zhongshan Park (Beijing)'],
    'baiyun-guan': ['Category:White Cloud Temple'],
    'dongyue-temple': ['Category:Beijing Dongyue Temple'],
    'tanzhe-temple': ['Category:Tanzhe Temple'],
    'jietai-temple': ['Category:Jietai Temple'],
    'lugou-bridge': ['Category:Lugou Bridge', 'Category:Marco Polo Bridge'],
    'zhoukoudian': ['Category:Zhoukoudian'],
    'cuandixia': ['Category:Cuandixia'],
    # ---- 热度 60 ----
    'yuetan-park': ['Category:Temple of the Moon (Beijing)', 'Category:Yuetan'],
    'big-bell-temple': ['Category:Big Bell Temple'],
    'zhihua-temple': ['Category:Zhihua Temple'],
    'fayuan-temple': ['Category:Fayuan Temple'],
    'wanshou-temple': ['Category:Wanshou Temple'],
    'dajue-temple': ['Category:Dajue Temple'],
    'biyun-temple': [
        'Category:Temple of Azure Clouds',
        'Category:Biyun Temple',
    ],
    'wofu-temple': ['Category:Wofo Temple'],
    'yunju-temple': ['Category:Yunju Temple'],
    'yuandadu-park': [
        'Category:Yuan Dadu City Wall Relics Park',
        'Category:Yuandadu Park',
    ],
    'huguang-guild-hall': ['Category:Huguang Guild Hall'],
    # ---- 故宫（已人工完成，批量模式跳过，保留单景点模式可用）----
    'forbidden-city': [
        'Category:Hall of Supreme Harmony (Beijing)',
        'Category:Corner towers of the Forbidden City',
        'Category:Meridian Gate (Beijing)',
        'Category:Gate of Divine Might (Beijing)',
    ],
}


def clean_html(text: str) -> str:
    """extmetadata 的作者/协议字段是 HTML 片段，去标签并解码实体。"""
    text = re.sub(r'<[^>]+>', '', text or '')
    text = html.unescape(text)
    text = unicodedata.normalize('NFKC', text).strip()
    return re.sub(r'\s+', ' ', text)


def license_ok(value: str) -> bool:
    v = value.strip().lower()
    return any(v.startswith(p.lower()) or p.lower() in v for p in ALLOWED_LICENSES)


def api_get(params: dict) -> dict:
    """带 429 退避重试的 API 请求（Commons 对数据中心 IP 限流严格）。"""
    last_exc: Exception | None = None
    for attempt in range(4):
        try:
            resp = requests.get(API, params=params, headers={'User-Agent': UA}, timeout=30)
        except requests.RequestException as exc:
            last_exc = exc
            time.sleep(10)
            continue
        if resp.status_code == 429 and attempt < 3:
            wait = 15 * (attempt + 1)
            print(f'    429 限流，等待 {wait}s 后重试...')
            time.sleep(wait)
            continue
        resp.raise_for_status()
        return resp.json()
    raise RuntimeError(f'API 请求重试耗尽：{last_exc}')


def parse_info(page: dict) -> dict | None:
    """把 API page 解析为候选结构；不满足过滤条件返回 None。"""
    info = (page.get('imageinfo') or [{}])[0]
    meta = info.get('extmetadata') or {}
    license_name = clean_html(meta.get('LicenseShortName', {}).get('value', ''))
    width, height = info.get('width') or 0, info.get('height') or 0
    mime = info.get('mime') or ''
    title = str(page.get('title') or '')
    if 'jpeg' not in mime:
        return None
    if not license_ok(license_name):
        return None
    if width < MIN_WIDTH or height < MIN_HEIGHT:
        return None
    ratio = width / height if height else 0
    if not (RATIO_MIN <= ratio <= RATIO_MAX):
        return None
    if re.search(r'\b(map|plan|diagram|chart|collage|logo)\b', title, re.I):
        return None
    return {
        'title': title,
        'thumb': info.get('thumburl') or info.get('url'),
        'width': width, 'height': height,
        'license': license_name,
        'artist': clean_html(meta.get('Artist', {}).get('value', 'Unknown')),
    }


def candidates(category: str, exclude_titles: set[str]) -> list[dict]:
    """列出分类下满足协议/尺寸/比例要求的 JPEG 候选，按文件名稳定排序。"""
    params = {
        'action': 'query', 'format': 'json',
        'generator': 'categorymembers',
        'gcmtitle': category, 'gcmtype': 'file', 'gcmlimit': '50',
        'prop': 'imageinfo',
        'iiprop': 'url|size|mime|extmetadata',
        'iiurlwidth': '1600',
    }
    pages = (api_get(params).get('query') or {}).get('pages') or {}
    out = []
    for page in pages.values():
        parsed = parse_info(page)
        if parsed and parsed['title'] not in exclude_titles:
            out.append(parsed)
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
    out: list[dict] = []
    for page in (api_get(params).get('query') or {}).get('pages', {}).values():
        if 'missing' in page:
            print(f"  跳过不存在的文件：{page.get('title')}")
            continue
        parsed = parse_info(page)
        if parsed is None:
            # 精选模式放宽尺寸/比例过滤，只要求协议与格式
            info = (page.get('imageinfo') or [{}])[0]
            meta = info.get('extmetadata') or {}
            license_name = clean_html(meta.get('LicenseShortName', {}).get('value', ''))
            parsed = {
                'title': str(page.get('title') or ''),
                'thumb': info.get('thumburl') or info.get('url'),
                'width': info.get('width') or 0,
                'height': info.get('height') or 0,
                'license': license_name,
                'artist': clean_html(meta.get('Artist', {}).get('value', 'Unknown')),
            }
        out.append(parsed)
    return out


def search_files(query: str, exclude_titles: set[str]) -> list[dict]:
    """文件名空间全文搜索（分类无图时的兜底），按相关度排序不重排。"""
    params = {
        'action': 'query', 'format': 'json',
        'generator': 'search',
        'gsrsearch': query, 'gsrnamespace': '6', 'gsrlimit': '30',
        'prop': 'imageinfo',
        'iiprop': 'url|size|mime|extmetadata',
        'iiurlwidth': '1600',
    }
    pages = (api_get(params).get('query') or {}).get('pages') or {}
    out = []
    for page in pages.values():
        parsed = parse_info(page)
        if parsed and parsed['title'] not in exclude_titles:
            out.append(parsed)
    return out


def search_query(spot: dict) -> str:
    """从景点英文名生成 Commons 搜索词：去括号/虚词，取前4词并加 Beijing 限定。"""
    name = re.sub(r'\(.*?\)', '', spot.get('name') or '')
    stop = {'the', 'a', 'at', 'of', 'and', 'in', 'on'}
    words = []
    for raw in name.split():
        word = raw.strip(".,&'’")
        if word and word.lower() not in stop:
            words.append(word)
    return ' '.join(words[:4] + ['Beijing'])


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


def enrich_spot(
    spot: dict, images_dir: Path, max_images: int,
    used_titles: set[str], auto_filter: bool,
) -> list[dict]:
    """为单个景点补图；返回新增的 images 条目。"""
    spot_id = spot['id']
    added: list[dict] = []
    existing = {img.get('url') for img in spot.get('images') or []}
    for category in CATEGORIES.get(spot_id, []):
        if len(added) >= max_images:
            break
        print(f'  检索 {category} ...')
        try:
            pool = candidates(category, used_titles)
        except Exception as exc:
            print(f'    分类检索失败：{exc}')
            continue
        if auto_filter:
            pool = [c for c in pool if not AUTO_EXCLUDE.search(c['title'])]
        time.sleep(2.5)  # 分类查询后的礼貌间隔
        for pick in pool:
            if len(added) >= max_images:
                break
            index = len(spot.get('images') or []) + len(added) + 1
            filename = f'spot-{spot_id}-{index}.jpg'
            if f'images/{filename}' in existing or (images_dir / filename).exists():
                continue
            print(
                f"    选用 {pick['title']} | {pick['width']}x{pick['height']}"
                f" | {pick['license']} | {pick['artist']}"
            )
            dest = images_dir / filename
            try:
                download(pick['thumb'], dest)
                compress(dest)
            except Exception as exc:
                print(f'    下载失败，跳过：{exc}')
                dest.unlink(missing_ok=True)
                continue
            used_titles.add(pick['title'])
            credit = (
                f"Photo: {pick['artist']}, {pick['license']}"
                ' · via Wikimedia Commons'
            )
            added.append({'url': f'images/{filename}', 'credit': credit})
            time.sleep(1)
    # 分类凑不齐时的兜底：按景点英文名（或专属词）在文件名空间搜索
    if len(added) < max_images:
        query = SEARCH_OVERRIDES.get(spot_id) or search_query(spot)
        print(f'  分类不足，搜索兜底："{query}"')
        try:
            pool = search_files(query, used_titles)
        except Exception as exc:
            print(f'    搜索失败：{exc}')
            pool = []
        if auto_filter:
            pool = [c for c in pool if not AUTO_EXCLUDE.search(c['title'])]
        for pick in pool:
            if len(added) >= max_images:
                break
            index = len(spot.get('images') or []) + len(added) + 1
            filename = f'spot-{spot_id}-{index}.jpg'
            if f'images/{filename}' in existing or (images_dir / filename).exists():
                continue
            print(
                f"    搜索选用 {pick['title']} | {pick['width']}x{pick['height']}"
                f" | {pick['license']} | {pick['artist']}"
            )
            dest = images_dir / filename
            try:
                download(pick['thumb'], dest)
                compress(dest)
            except Exception as exc:
                print(f'    下载失败，跳过：{exc}')
                dest.unlink(missing_ok=True)
                continue
            used_titles.add(pick['title'])
            credit = (
                f"Photo: {pick['artist']}, {pick['license']}"
                ' · via Wikimedia Commons'
            )
            added.append({'url': f'images/{filename}', 'credit': credit})
            time.sleep(1)
    return added


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spot', default='forbidden-city')
    parser.add_argument('--max', type=int, default=3)
    parser.add_argument('--branch', default='content-images-trial')
    parser.add_argument(
        '--list', action='store_true',
        help='只打印指定景点的候选清单（单景点人工精选用）',
    )
    parser.add_argument(
        '--files', default='',
        help="人工精选模式：'|' 分隔的精确文件标题",
    )
    parser.add_argument(
        '--all', action='store_true',
        help='批量模式：跑 CATEGORIES 表里全部景点（跳过机场欢迎点）',
    )
    parser.add_argument(
        '--only', default='',
        help='批量模式：逗号分隔的景点 id 列表',
    )
    parser.add_argument(
        '--no-auto-filter', action='store_true',
        help='关闭自动标题过滤（默认开启）',
    )
    args = parser.parse_args()

    spots_path = ROOT / 'content' / 'spots.json'
    data = json.loads(spots_path.read_text(encoding='utf-8'))
    spots_by_id = {s['id']: s for s in data['spots']}
    images_dir = ROOT / 'content' / 'images'

    # 列清单模式（单景点人工精选用）
    if args.list:
        spot_id = args.spot
        for category in CATEGORIES.get(spot_id, []):
            print(f'== {category} ==')
            try:
                for pick in candidates(category, set()):
                    print(
                        f"  {pick['title']} | {pick['width']}x{pick['height']}"
                        f" | {pick['license']} | {pick['artist']}"
                    )
            except Exception as exc:
                print(f'  检索失败：{exc}')
            time.sleep(1)
        return 0

    # 确定本次要处理的景点列表
    if args.all:
        targets = [
            s for s in data['spots']
            if s['id'] in CATEGORIES and 'airport' not in s['id']
        ]
    elif args.only:
        ids = [t.strip() for t in args.only.split(',') if t.strip()]
        targets = [spots_by_id[i] for i in ids if i in spots_by_id]
    else:
        spot = spots_by_id.get(args.spot)
        targets = [spot] if spot else []
        if spot is None:
            print(f'未找到景点 {args.spot}', file=sys.stderr)
            return 1

    # 人工精选模式（单景点按精确标题下载）
    if args.files:
        spot = spots_by_id[args.spot]
        picks = fetch_exact([t.strip() for t in args.files.split('|') if t.strip()])
        added: list[dict] = []
        for pick in picks:
            index = len(spot.get('images') or []) + len(added) + 1
            filename = f'spot-{args.spot}-{index}.jpg'
            dest = images_dir / filename
            if dest.exists():
                print(f"  已存在，跳过：{filename}")
                continue
            print(f"  选用 {pick['title']} | {pick['license']} | {pick['artist']}")
            try:
                download(pick['thumb'], dest)
                compress(dest)
            except Exception as exc:
                print(f'  下载失败，跳过：{exc}')
                dest.unlink(missing_ok=True)
                continue
            credit = (
                f"Photo: {pick['artist']}, {pick['license']}"
                ' · via Wikimedia Commons'
            )
            added.append({'url': f'images/{filename}', 'credit': credit})
            time.sleep(1)
        if not added:
            print('没有新增任何图片', file=sys.stderr)
            return 1
        spot['images'] = (spot.get('images') or []) + added
        spots_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8'
        )
        print(f'已为 {args.spot} 追加 {len(added)} 张图片')
        return 0

    # 批量 / 单景点自动模式
    used_titles: set[str] = set()
    summary: list[tuple[str, int]] = []
    if args.all or args.only:
        # 批量模式跳过已足量图的景点（如故宫已人工完成 5 张）
        before = len(targets)
        targets = [s for s in targets if len(s.get('images') or []) < args.max]
        skipped = before - len(targets)
        if skipped:
            print(f'已跳过 {skipped} 个足量景点（图片数已达标）')
    for spot in targets:
        print(f'== {spot["id"]} ==')
        added = enrich_spot(
            spot, images_dir, args.max, used_titles,
            auto_filter=not args.no_auto_filter,
        )
        if added:
            spot['images'] = (spot.get('images') or []) + added
        summary.append((spot['id'], len(added)))
        time.sleep(3)  # 景点间的礼貌间隔

    spots_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8'
    )
    print('\n===== 批量汇总 =====')
    short = [(sid, n) for sid, n in summary if n < args.max]
    for sid, n in summary:
        mark = 'OK' if n >= args.max else f'仅{n}张'
        print(f'  {sid}: +{n} {mark}')
    print(f'\n共 {len(summary)} 个景点，不足 {args.max} 张的 {len(short)} 个：')
    if short:
        print('  ' + ', '.join(sid for sid, _ in short))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

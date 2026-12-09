/** 2026 Snow Gallery — Douyin photo-album viewer (list + per-album pages). */

import { el } from './ui';

const BASE = import.meta.env.BASE_URL;
const asset = (p: string) => `${BASE}${p}`;

interface Album {
  slug: string;
  title: string;
  titleZh: string;
  source: string;
  cover: string;
  count: number;
  images: string[];
}

interface GalleryData {
  albums: Album[];
}

let overlay: HTMLElement | null = null;
let cache: GalleryData | null = null;

/** history.state payload marking our entries. */
interface GalleryState {
  echo: 'gallery' | 'gallery-album';
  slug?: string;
}

async function loadData(): Promise<GalleryData | null> {
  if (cache) return cache;
  try {
    const res = await fetch(asset('gallery.json'));
    if (!res.ok) return null;
    cache = (await res.json()) as GalleryData;
    return cache;
  } catch {
    return null;
  }
}

export function isGalleryOpen(): boolean {
  return overlay != null;
}

function closeGalleryInternal(): void {
  overlay?.remove();
  overlay = null;
  window.removeEventListener('popstate', onPopState);
}

export function closeGallery(): void {
  if (!overlay) return;
  history.back(); // popstate → closeGalleryInternal
}

function onPopState(): void {
  if (!overlay) {
    window.removeEventListener('popstate', onPopState);
    return;
  }
  const st = window.history.state as GalleryState | null;
  if (st?.echo === 'gallery') showAlbumList();
  else if (st?.echo === 'gallery-album' && st.slug) {
    const album = cache?.albums.find((a) => a.slug === st.slug);
    if (album) renderAlbum(overlay, album);
    else showAlbumList();
  } else {
    closeGalleryInternal();
  }
}

/** Opens the gallery overlay (landing-screen entry). Fetches gallery.json once. */
export async function openGallery(): Promise<void> {
  if (overlay) return;
  const data = await loadData();
  if (!data || data.albums.length === 0) {
    // 静默失败：极少数离线场景下入口无效
    return;
  }
  overlay = el('div', 'gallery-overlay');
  document.body.appendChild(overlay);
  window.addEventListener('popstate', onPopState);
  history.pushState({ echo: 'gallery' }, '', '#/gallery');
  showAlbumList();
}

function openAlbumFromList(slug: string): void {
  const album = cache?.albums.find((a) => a.slug === slug);
  if (!album || !overlay) return;
  history.pushState({ echo: 'gallery-album', slug }, '', `#/gallery/${slug}`);
  renderAlbum(overlay, album);
}

function backToList(): void {
  history.back();
}

function showAlbumList(): void {
  if (!overlay || !cache) return;
  overlay.innerHTML = '';
  const head = el('header', 'gallery-head');
  const back = el('button', 'gallery-close', '✕');
  back.setAttribute('aria-label', 'Close gallery');
  back.addEventListener('click', closeGallery);
  const title = el('h2', 'gallery-title', '2026 Snow Gallery');
  const note = el('p', 'gallery-note', 'Beijing in snow — photo collections from Douyin');
  head.append(back, title, note);

  const grid = el('div', 'gallery-grid');
  for (const album of cache.albums) {
    const card = el('button', 'gallery-card');
    card.setAttribute('data-slug', album.slug);
    const img = document.createElement('img');
    img.src = asset(album.cover);
    img.alt = album.title;
    img.loading = 'lazy';
    const label = el('div', 'gallery-card-label');
    label.append(
      el('p', 'gallery-card-title', album.title),
      el('p', 'gallery-card-sub', `${album.count} photos`),
    );
    card.append(img, label);
    card.addEventListener('click', () => openAlbumFromList(album.slug));
    grid.append(card);
  }
  overlay.append(head, grid);
  overlay.scrollTop = 0;
}

function renderAlbum(root: HTMLElement, album: Album): void {
  root.innerHTML = '';
  const head = el('header', 'gallery-head');
  const back = el('button', 'gallery-close', '←');
  back.setAttribute('aria-label', 'Back to album list');
  back.addEventListener('click', backToList);
  head.append(back, el('h2', 'gallery-title', album.title));
  const note = el(
    'p',
    'gallery-note',
    `${album.count} photos · ${album.titleZh} · from Douyin public posts`,
  );
  const source = album.source
    ? el('a', 'gallery-source', 'View original post ↗')
    : null;
  if (source) {
    source.href = album.source;
    source.target = '_blank';
    source.rel = 'noopener noreferrer';
    note.append(document.createTextNode(' · '), source);
  }

  const stream = el('div', 'album-stream');
  album.images.forEach((imgPath, i) => {
    const fig = el('figure', 'album-item');
    const img = document.createElement('img');
    img.src = asset(imgPath);
    img.alt = `${album.title} — photo ${i + 1}`;
    img.loading = 'lazy';
    // 下载：同源资源 + download 属性，浏览器直接保存不跳转
    const dl = document.createElement('a');
    dl.className = 'album-dl';
    dl.href = asset(imgPath);
    dl.download = `beijing-snow-${album.slug}-${String(i + 1).padStart(2, '0')}.webp`;
    dl.textContent = `⬇ Download photo ${i + 1}`;
    fig.append(img, dl);
    stream.append(fig);
  });
  root.append(head, note, stream);
  root.scrollTop = 0;
}

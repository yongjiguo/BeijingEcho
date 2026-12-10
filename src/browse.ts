import type { AudioPlayer } from './player';
import type { SpotsData, Spot } from './types';
import { getFavorites, isFavorite, toggleFavorite } from './favorites';
import { el } from './ui';
import { popularityScore, createPopularityBadge } from './popularity';

const BASE = import.meta.env.BASE_URL;
const asset = (p: string) => `${BASE}${p}`;
const MUSIC_CREDIT = 'Music: Kevin MacLeod, incompetech, CC-BY 4.0';
/** 原图 images/xxx.jpg → 128px 缩略图 images/thumbs/xxx.webp；gallery/<slug>/NN.webp → gallery/thumbs/<slug>/NN.webp */
const thumbOf = (url: string) =>
  url.startsWith('gallery/')
    ? url.replace(/^gallery\//, 'gallery/thumbs/')
    : url.replace(/^images\//, 'images/thumbs/').replace(/\.(jpe?g|png)$/i, '.webp');

export interface ListItem {
  id: string;
  name: string;
  summary: string;
  thumbnail: string | null;
}

export function buildListItems(data: SpotsData): ListItem[] {
  return [...data.spots]
    .sort((a, b) => (popularityScore(b.id) ?? -1) - (popularityScore(a.id) ?? -1))
    .map((s) => ({
    id: s.id,
    name: s.name,
    summary: s.summary,
    thumbnail: s.images?.[0]?.url ?? null,
  }));
}

let overlay: HTMLElement | null = null;
let currentData: SpotsData | null = null;
let currentPlayer: AudioPlayer | null = null;
// last detail page opened from a list — returning to any list scrolls back near it
let lastViewedSpotId: string | null = null;

/** history.state payload marking our entries — browser Back pops them instead of leaving the site. */
interface EchoState {
  echo: 'browse' | 'detail' | 'favorites' | 'lightbox';
  id?: string;
}

// ---- 全屏图片查看器（lightbox）：独立层，纳入 pushState 栈，Back 只关它 ----
let lightbox: HTMLElement | null = null;
let onLightboxIndexChange: ((idx: number) => void) | null = null;
let lightboxKeyHandler: ((e: KeyboardEvent) => void) | null = null;

function closeLightboxInternal(): void {
  lightbox?.remove();
  lightbox = null;
  onLightboxIndexChange = null;
  if (lightboxKeyHandler) {
    window.removeEventListener('keydown', lightboxKeyHandler);
    lightboxKeyHandler = null;
  }
}

export function closeLightbox(): void {
  if (!lightbox) return;
  history.back(); // popstate → onPopState 开头无条件清理
}

function openLightbox(spot: Spot, startIndex: number, syncIndex: (idx: number) => void): void {
  if (lightbox) return;
  onLightboxIndexChange = syncIndex;
  lightbox = el('div', 'lightbox-overlay');
  const track = el('div', 'lightbox-track');
  for (const image of spot.images) {
    const img = document.createElement('img');
    img.src = asset(image.url);
    img.alt = spot.name;
    img.loading = 'lazy';
    track.append(img);
  }
  const close = el('button', 'lightbox-close', '✕');
  close.setAttribute('aria-label', 'Close full screen');
  close.addEventListener('click', closeLightbox);
  const count = el('div', 'lightbox-count');
  lightbox.append(track, close, count);
  document.body.appendChild(lightbox);

  let imgIndex = startIndex;
  const syncCount = (): void => {
    count.textContent = `${imgIndex + 1} / ${spot.images.length}`;
  };
  const goTo = (idx: number, animate = true): void => {
    imgIndex = (idx + spot.images.length) % spot.images.length;
    track.style.transition = animate ? 'transform 0.3s ease' : 'none';
    track.style.transform = `translateX(-${imgIndex * 100}%)`;
    syncCount();
    onLightboxIndexChange?.(imgIndex);
  };
  goTo(startIndex, false); // 初始定位到当前图（无动画）

  // 跟手滑动 + 松手吸附（与详情页轨道一致）
  let sx = 0;
  let sy = 0;
  let dx = 0;
  let dragging = false;
  lightbox.addEventListener(
    'touchstart',
    (e) => {
      if (spot.images.length < 2) return;
      sx = e.touches[0].clientX;
      sy = e.touches[0].clientY;
      dx = 0;
      dragging = true;
      track.style.transition = 'none';
    },
    { passive: true },
  );
  lightbox.addEventListener(
    'touchmove',
    (e) => {
      if (!dragging) return;
      dx = e.touches[0].clientX - sx;
      const dy = e.touches[0].clientY - sy;
      if (Math.abs(dy) > Math.abs(dx)) {
        dragging = false;
        goTo(imgIndex);
        return;
      }
      let offset = dx;
      if ((imgIndex === 0 && dx > 0) || (imgIndex === spot.images.length - 1 && dx < 0)) {
        offset = dx * 0.35;
      }
      track.style.transform = `translateX(calc(-${imgIndex * 100}% + ${offset}px))`;
    },
    { passive: true },
  );
  lightbox.addEventListener('touchend', () => {
    if (!dragging) return;
    dragging = false;
    const w = lightbox!.clientWidth || 1;
    const threshold = Math.min(60, w * 0.2);
    if (dx < -threshold) goTo(imgIndex + 1);
    else if (dx > threshold) goTo(imgIndex - 1);
    else goTo(imgIndex);
  });

  // 桌面：Esc 关闭，方向键切换
  lightboxKeyHandler = (e: KeyboardEvent) => {
    if (e.key === 'Escape') closeLightbox();
    else if (e.key === 'ArrowLeft') goTo(imgIndex - 1);
    else if (e.key === 'ArrowRight') goTo(imgIndex + 1);
  };
  window.addEventListener('keydown', lightboxKeyHandler);

  history.pushState({ echo: 'lightbox', id: spot.id }, '', `#/browse/${spot.id}`);
}

export function isBrowseOpen(): boolean {
  return overlay != null;
}

function closeBrowseInternal(): void {
  currentPlayer?.stop();
  overlay?.remove();
  overlay = null;
  currentData = null;
  currentPlayer = null;
  window.removeEventListener('popstate', onPopState);
}

export function closeBrowse(): void {
  if (!overlay) return;
  history.back(); // popstate → closeBrowseInternal; single teardown path for button AND browser back
}

function onPopState(): void {
  if (lightbox) closeLightboxInternal(); // 任何历史回退都先关闭全屏层
  if (!overlay) {
    window.removeEventListener('popstate', onPopState);
    return;
  }
  const st = window.history.state as EchoState | null;
  if (st?.echo === 'browse') {
    showList();
  } else if (st?.echo === 'favorites') {
    showFavorites();
  } else if (st?.echo === 'detail' && st.id) {
    const spot = currentData?.spots.find((s) => s.id === st.id);
    if (spot) renderSpotDetail(overlay, spot, currentPlayer!, backToList);
    else showList();
  } else {
    closeBrowseInternal();
  }
}

function backToList(): void {
  history.back();
}

/** Opens the browse overlay. The auto-tour UI beneath stays intact (listening handle etc.). */
export function openBrowse(data: SpotsData, player: AudioPlayer): void {
  if (overlay) return;
  currentData = data;
  currentPlayer = player;
  overlay = el('div', 'browse-overlay');
  document.body.appendChild(overlay);
  window.addEventListener('popstate', onPopState);
  history.pushState({ echo: 'browse' }, '', '#/browse');
  showList();
}

/** Skips the list: opens the overlay straight onto one spot's detail page
 *  (used by tour-map pins). Back button / ← Back leads to the list as usual. */
export function openSpotDetail(data: SpotsData, spot: Spot, player: AudioPlayer): void {
  if (overlay) return;
  currentData = data;
  currentPlayer = player;
  overlay = el('div', 'browse-overlay');
  document.body.appendChild(overlay);
  window.addEventListener('popstate', onPopState);
  history.pushState({ echo: 'detail', id: spot.id }, '', `#/browse/${spot.id}`);
  renderSpotDetail(overlay, spot, player, backToList);
}

/** Opens the favorites list (landing-screen entry). Reuses the browse overlay
 *  stack: item tap → detail page, browser Back pops layer by layer. */
export function openFavorites(data: SpotsData, player: AudioPlayer): void {
  if (overlay) return;
  currentData = data;
  currentPlayer = player;
  overlay = el('div', 'browse-overlay');
  document.body.appendChild(overlay);
  window.addEventListener('popstate', onPopState);
  history.pushState({ echo: 'favorites' }, '', '#/favorites');
  showFavorites();
}

function openDetailFromOverlay(id: string): void {
  lastViewedSpotId = id;
  const spot = currentData?.spots.find((s) => s.id === id);
  if (spot && overlay) {
    history.pushState({ echo: 'detail', id }, '', `#/browse/${id}`);
    renderSpotDetail(overlay, spot, currentPlayer!, backToList);
  }
}

function scrollToLastViewed(): void {
  if (!lastViewedSpotId) return;
  const row = overlay?.querySelector(`.browse-item[data-spot-id="${CSS.escape(lastViewedSpotId)}"]`);
  row?.scrollIntoView({ block: 'center' });
}

function showList(): void {
  if (!overlay || !currentData) return;
  renderBrowseList(overlay, currentData, openDetailFromOverlay);
  scrollToLastViewed();
}

function showFavorites(): void {
  if (!overlay || !currentData) return;
  const favIds = getFavorites();
  const favSpots = favIds
    .map((id) => currentData!.spots.find((s) => s.id === id))
    .filter((s): s is Spot => s != null);
  renderFavoritesList(overlay, favSpots, openDetailFromOverlay);
  scrollToLastViewed();
}

export function renderBrowseList(
  container: HTMLElement,
  data: SpotsData,
  onOpen: (id: string) => void,
): void {
  container.innerHTML = '';
  const screen = el('main', 'screen browse-screen');
  const header = el('header', 'app-header');
  const closeBtn = el('button', 'btn btn-small', '× Close');
  closeBtn.addEventListener('click', closeBrowse);
  header.append(el('h1', 'app-title-small', `Beijing Spots (${data.spots.length})`), closeBtn);
  screen.append(header);
  screen.append(el('p', 'browse-credits', 'Sorted by editorial popularity score · not live visitor data.'));

  if (data.spots.length === 0) {
    screen.append(el('p', 'muted', 'No spots available yet.'));
    container.append(screen);
    return;
  }

  const list = el('div', 'browse-list');
  for (const item of buildListItems(data)) {
    const row = el('button', 'browse-item');
    row.dataset.spotId = item.id;
    if (item.thumbnail) {
      const img = el('img', 'browse-thumb') as HTMLImageElement;
      img.src = asset(thumbOf(item.thumbnail));
      img.alt = item.name;
      img.loading = 'lazy';
      row.append(img);
    } else {
      row.append(el('div', 'browse-thumb browse-thumb-empty', '京'));
    }
    const text = el('div', 'browse-item-text');
    text.append(el('p', 'browse-item-name', item.name), el('p', 'browse-item-summary', item.summary));
    const heat = createPopularityBadge(item.id);
    if (heat) text.append(heat);
    row.append(text);
    row.addEventListener('click', () => onOpen(item.id));
    list.append(row);
  }
  screen.append(list);
  container.append(screen);
}

/** Favorites list — same row style as browse, filtered to starred spots. */
function renderFavoritesList(
  container: HTMLElement,
  favSpots: Spot[],
  onOpen: (id: string) => void,
): void {
  container.innerHTML = '';
  const screen = el('main', 'screen browse-screen');
  const header = el('header', 'app-header');
  const closeBtn = el('button', 'btn btn-small', '× Close');
  closeBtn.addEventListener('click', closeBrowse);
  header.append(el('h1', 'app-title-small', `Favorites (${favSpots.length})`), closeBtn);
  screen.append(header);

  if (favSpots.length === 0) {
    screen.append(
      el(
        'p',
        'muted',
        'No favorites yet — tap the ★ on a spot\'s page (or next to "Nearest" in the tour) to save it here.',
      ),
    );
    container.append(screen);
    return;
  }

  const list = el('div', 'browse-list');
  for (const spot of favSpots) {
    const row = el('button', 'browse-item');
    row.dataset.spotId = spot.id;
    const thumbUrl = spot.images?.[0]?.url ?? null;
    if (thumbUrl) {
      const img = el('img', 'browse-thumb') as HTMLImageElement;
      img.src = asset(thumbOf(thumbUrl));
      img.alt = spot.name;
      img.loading = 'lazy';
      row.append(img);
    } else {
      row.append(el('div', 'browse-thumb browse-thumb-empty', '京'));
    }
    const text = el('div', 'browse-item-text');
    text.append(el('p', 'browse-item-name', spot.name), el('p', 'browse-item-summary', spot.summary));
    row.append(text);
    row.addEventListener('click', () => onOpen(spot.id));
    list.append(row);
  }
  screen.append(list);
  container.append(screen);
}

export function renderSpotDetail(
  container: HTMLElement,
  spot: Spot,
  player: AudioPlayer,
  onBack: () => void,
): void {
  container.innerHTML = '';
  container.scrollTop = 0; // overlay 被复用，必须归零，否则继承列表/上一个详情的滚动位置
  const screen = el('main', 'screen browse-screen');

  const header = el('header', 'app-header');
  const backBtn = el('button', 'btn btn-small', '← Back');
  backBtn.addEventListener('click', onBack);
  // five-pointed star toggle — solid gold = favorited, hollow = not
  const star = el('button', 'fav-star') as HTMLButtonElement;
  const syncStar = (): void => {
    star.textContent = isFavorite(spot.id) ? '★' : '☆';
    star.classList.toggle('fav-star-on', isFavorite(spot.id));
    star.title = isFavorite(spot.id) ? 'Remove from favorites' : 'Save to favorites';
  };
  syncStar();
  star.addEventListener('click', () => {
    toggleFavorite(spot.id);
    syncStar();
  });
  header.append(backBtn, star);
  screen.append(header);

  // image area: swipeable photo track + thumbnail strip when more exist
  if (spot.images.length > 0) {
    // 轨道式轮播：所有图横排，transform 平移切换，滑动跟手、松手吸附
    const wrap = el('div', 'browse-photo-wrap');
    const track = el('div', 'browse-photo-track');
    for (const image of spot.images) {
      const img = document.createElement('img');
      img.src = asset(image.url);
      img.alt = spot.name;
      img.loading = 'lazy';
      track.append(img);
    }
    wrap.append(track);
    screen.append(wrap);

    const thumbs: HTMLImageElement[] = [];
    if (spot.images.length > 1) {
      const strip = el('div', 'browse-strip');
      for (const image of spot.images) {
        const thumb = el('img', 'browse-strip-thumb') as HTMLImageElement;
        thumb.src = asset(thumbOf(image.url));
        thumb.alt = spot.name;
        thumbs.push(thumb);
        strip.append(thumb);
      }
      screen.append(strip);
    }

    // 统一切换：轨道平移（带过渡动画）+ 缩略条选中态；循环切换（swipe 与点缩略图共用）
    let imgIndex = 0;
    const setImage = (idx: number): void => {
      imgIndex = (idx + spot.images.length) % spot.images.length;
      track.style.transition = 'transform 0.3s ease';
      track.style.transform = `translateX(-${imgIndex * 100}%)`;
      thumbs.forEach((t, i) => t.classList.toggle('browse-strip-thumb-on', i === imgIndex));
    };
    thumbs.forEach((t, i) => t.addEventListener('click', () => setImage(i)));
    if (thumbs.length > 0) thumbs[0].classList.add('browse-strip-thumb-on');

    // 点击大图 → 全屏查看（从当前图开始）；滑动后抑制紧随的 click
    let suppressClick = false;
    wrap.addEventListener('click', () => {
      if (suppressClick) {
        suppressClick = false;
        return;
      }
      openLightbox(spot, imgIndex, (idx) => setImage(idx));
    });

    // 主图左右滑动：touchmove 图片跟手，touchend 按位移吸附到相邻图或回弹
    let sx = 0;
    let sy = 0;
    let dx = 0;
    let dragging = false;
    wrap.addEventListener(
      'touchstart',
      (e) => {
        if (spot.images.length < 2) return;
        sx = e.touches[0].clientX;
        sy = e.touches[0].clientY;
        dx = 0;
        dragging = true;
        track.style.transition = 'none';
      },
      { passive: true },
    );
    wrap.addEventListener(
      'touchmove',
      (e) => {
        if (!dragging) return;
        dx = e.touches[0].clientX - sx;
        const dy = e.touches[0].clientY - sy;
        if (Math.abs(dx) > 10) suppressClick = true; // 有明显位移则不触发全屏
        if (Math.abs(dy) > Math.abs(dx)) {
          dragging = false; // 垂直手势交给页面滚动
          setImage(imgIndex);
          return;
        }
        // 边界阻力：首图右滑/尾图左滑仅跟随 35% 位移
        let offset = dx;
        if ((imgIndex === 0 && dx > 0) || (imgIndex === spot.images.length - 1 && dx < 0)) {
          offset = dx * 0.35;
        }
        track.style.transform = `translateX(calc(-${imgIndex * 100}% + ${offset}px))`;
      },
      { passive: true },
    );
    wrap.addEventListener('touchend', () => {
      if (!dragging) return;
      dragging = false;
      const w = wrap.clientWidth || 1;
      const threshold = Math.min(60, w * 0.2);
      if (dx < -threshold) setImage(imgIndex + 1);
      else if (dx > threshold) setImage(imgIndex - 1);
      else setImage(imgIndex); // 位移不足，回弹
    });

    const credits = el('p', 'browse-credits', `${spot.images.map((i) => i.credit).join(' · ')} · ${MUSIC_CREDIT}`);
    screen.append(credits);
  } else {
    screen.append(el('p', 'browse-credits', `No photo available · ${MUSIC_CREDIT}`));
  }

  screen.append(el('h2', 'spot-name', spot.name));
  const badge = createPopularityBadge(spot.id);
  if (badge) {
    screen.append(
      badge,
      el('p', 'browse-credits', 'Editorial reference score based on landmark prominence — not live visitor data.'),
    );
  }
  const div = el('div', 'ornament');
  div.append(el('span', 'diamond'), el('span', 'line'), el('span', 'diamond'));
  screen.append(div);

  const playBtn = el('button', 'btn btn-primary', '▶ Play this story');
  // button shape tracks playback: ▶ Play → ⏸ Pause → ▶ Resume → back to ▶ when ended
  let playing = false;
  let paused = false;
  const syncPlayBtn = (): void => {
    playBtn.textContent = !playing ? '▶ Play this story' : paused ? '▶ Resume' : '⏸ Pause';
  };
  playBtn.addEventListener('click', () => {
    if (!playing) {
      player.stop();
      playing = true;
      paused = false;
      syncPlayBtn();
      void player.playSequence([asset(spot.audio)]).finally(() => {
        playing = false;
        paused = false;
        syncPlayBtn();
      });
      return;
    }
    if (paused) {
      player.resume();
      paused = false;
    } else {
      player.pause();
      paused = true;
    }
    syncPlayBtn();
  });
  screen.append(playBtn);

  const transcript = el('details', 'transcript');
  transcript.open = true;
  transcript.append(el('summary', null, 'Show transcript'), el('p', null, spot.transcript));
  screen.append(transcript);

  container.append(screen);
}

/** Guide Script — 故宫讲解词背诵模块：章节分页 + 段落音频（播放/暂停/停止/重播 + 进度条）。 */

import { el } from './ui';

const BASE = import.meta.env.BASE_URL;
const asset = (p: string) => `${BASE}${p}`;

interface Segment {
  id: string;
  time: string;
  section: string | null;
  en: string;
  zh: string;
  notes: string;
  audio: string;
}

interface Page {
  id: string;
  chapter: string;
  chapterZh: string;
  segments: Segment[];
}

interface GuideData {
  title: string;
  pages: Page[];
}

let overlay: HTMLElement | null = null;
let cache: GuideData | null = null;
let pageIndex = 0;
let audio: HTMLAudioElement | null = null;
/** 当前播放段落的控制引用——保证同一时间只播一段（互斥）。 */
let activeToggle: HTMLButtonElement | null = null;
let activeFill: HTMLElement | null = null;
let activeSegmentId: string | null = null;

interface GsState {
  echo: 'guide-script' | 'guide-script-page';
  page?: number;
}

async function loadData(): Promise<GuideData | null> {
  if (cache) return cache;
  try {
    const res = await fetch(asset('guide-script.json'));
    if (!res.ok) return null;
    cache = (await res.json()) as GuideData;
    return cache;
  } catch {
    return null;
  }
}

export function isGuideScriptOpen(): boolean {
  return overlay != null;
}

function stopAudio(): void {
  if (audio) {
    audio.pause();
    audio.currentTime = 0;
  }
  if (activeToggle) activeToggle.textContent = '▶ Play';
  if (activeFill) activeFill.style.width = '0%';
  activeToggle = null;
  activeFill = null;
  activeSegmentId = null;
}

function closeGuideScriptInternal(): void {
  stopAudio();
  overlay?.remove();
  overlay = null;
  window.removeEventListener('popstate', onPopState);
}

export function closeGuideScript(): void {
  if (!overlay) return;
  history.back(); // popstate → closeGuideScriptInternal
}

function onPopState(): void {
  if (!overlay) {
    window.removeEventListener('popstate', onPopState);
    return;
  }
  const st = window.history.state as GsState | null;
  if (st?.echo === 'guide-script') {
    showList(); // 从章节页返回列表
  } else if (
    st?.echo === 'guide-script-page' &&
    cache &&
    typeof st.page === 'number' &&
    st.page >= 0 &&
    st.page < cache.pages.length
  ) {
    pageIndex = st.page;
    renderPage(); // 浏览器返回键在页间回退
  } else {
    closeGuideScriptInternal();
  }
}

function ensureAudio(): HTMLAudioElement {
  if (!audio) {
    audio = new Audio();
    audio.addEventListener('timeupdate', () => {
      if (activeFill && audio && Number.isFinite(audio.duration) && audio.duration > 0) {
        activeFill.style.width = `${(audio.currentTime / audio.duration) * 100}%`;
      }
    });
    audio.addEventListener('ended', () => {
      // 播完自动复位当前段按钮与进度条
      if (activeToggle) activeToggle.textContent = '▶ Play';
      if (activeFill) activeFill.style.width = '0%';
      activeToggle = null;
      activeSegmentId = null;
    });
  }
  return audio;
}

/** 切换播放目标：复位上一段控件，绑定新段。返回可用的 audio 元素。 */
function switchTo(seg: Segment, toggle: HTMLButtonElement, fill: HTMLElement): HTMLAudioElement {
  const a = ensureAudio();
  if (activeSegmentId !== seg.id) {
    if (activeToggle) activeToggle.textContent = '▶ Play';
    if (activeFill) activeFill.style.width = '0%';
    a.src = asset(seg.audio);
    a.currentTime = 0;
    activeSegmentId = seg.id;
    activeToggle = toggle;
    activeFill = fill;
    fill.style.width = '0%';
  }
  return a;
}

function renderSegmentCard(seg: Segment): HTMLElement {
  const card = el('article', 'gs-card rise');
  const headRow = el('div', 'gs-card-head');
  if (seg.section) headRow.append(el('p', 'gs-section', seg.section));
  headRow.append(el('span', 'gs-time', seg.time));
  card.append(headRow);

  card.append(el('p', 'gs-en', seg.en));

  const zh = el('p', 'gs-zh');
  zh.append(el('span', 'gs-tag', '译'), document.createTextNode(` ${seg.zh}`));
  card.append(zh);

  if (seg.notes) {
    const notes = el('p', 'gs-notes');
    notes.append(el('span', 'gs-tag gs-tag-note', '注'), document.createTextNode(` ${seg.notes}`));
    card.append(notes);
  }

  const controls = el('div', 'gs-controls');
  const toggle = el('button', 'gs-btn gs-btn-play', '▶ Play');
  const stop = el('button', 'gs-btn', '⏹ Stop');
  const replay = el('button', 'gs-btn', '↺ Replay');
  const progress = el('div', 'gs-progress');
  const fill = el('div', 'gs-progress-fill');
  progress.append(fill);
  controls.append(toggle, stop, replay, progress);
  card.append(controls);

  toggle.addEventListener('click', () => {
    const a = switchTo(seg, toggle, fill);
    if (!a.paused) {
      a.pause();
      toggle.textContent = '▶ Play';
      return;
    }
    void a.play().catch(() => {
      toggle.textContent = '▶ Play'; // 资源缺失等播放失败时复位按钮
    });
    toggle.textContent = '⏸ Pause';
  });

  stop.addEventListener('click', () => {
    if (activeSegmentId !== seg.id) return; // 未在播本段，Stop 不动作
    const a = ensureAudio();
    a.pause();
    a.currentTime = 0;
    fill.style.width = '0%';
    toggle.textContent = '▶ Play';
  });

  replay.addEventListener('click', () => {
    const a = switchTo(seg, toggle, fill);
    a.currentTime = 0;
    fill.style.width = '0%';
    void a.play().catch(() => {
      toggle.textContent = '▶ Play';
    });
    toggle.textContent = '⏸ Pause';
  });

  return card;
}

function renderPage(): void {
  if (!overlay || !cache) return;
  stopAudio();
  const page = cache.pages[pageIndex];
  if (!page) return;
  overlay.innerHTML = '';
  overlay.scrollTop = 0;

  const head = el('header', 'gs-head');
  const back = el('button', 'gs-close', '←');
  back.setAttribute('aria-label', 'Back');
  back.addEventListener('click', closeGuideScript);
  const headTitle = el('div', 'gs-head-title');
  headTitle.append(
    el('p', 'gs-head-name', 'Guide Script'),
    el('p', 'gs-head-sub', '导游词 · 背诵'),
  );
  head.append(back, headTitle);
  overlay.append(head);

  const body = el('div', 'gs-body');

  const chapterBox = el('div', 'gs-chapter rise');
  chapterBox.append(
    el('h2', 'gs-chapter-en', page.chapter),
    el('p', 'gs-chapter-zh', page.chapterZh),
    el('p', 'gs-pager-info', `Page ${pageIndex + 1} / ${cache.pages.length}`),
  );
  body.append(chapterBox);

  for (const seg of page.segments) {
    body.append(renderSegmentCard(seg));
  }

  const pager = el('div', 'gs-pager rise');
  const prev = el('button', 'gs-btn', '‹ Prev');
  prev.disabled = pageIndex === 0;
  prev.addEventListener('click', () => goTo(-1));
  const next = el('button', 'gs-btn', 'Next ›');
  next.disabled = pageIndex >= cache.pages.length - 1;
  next.addEventListener('click', () => goTo(1));
  pager.append(prev, next);
  body.append(pager);

  overlay.append(body);
}

function goTo(delta: number): void {
  if (!cache) return;
  const next = pageIndex + delta;
  if (next < 0 || next >= cache.pages.length) return;
  pageIndex = next;
  // replaceState：页间切换不新增 history 条目，返回键始终回章节列表
  history.replaceState(
    { echo: 'guide-script-page', page: next },
    '',
    `#/guide-script/${cache.pages[next].id}`,
  );
  renderPage();
}

/** 章节列表视图（进入模块后的首屏）。 */
function showList(): void {
  if (!overlay || !cache) return;
  stopAudio();
  overlay.innerHTML = '';
  overlay.scrollTop = 0;

  const head = el('header', 'gs-head');
  const back = el('button', 'gs-close', '←');
  back.setAttribute('aria-label', 'Close');
  back.addEventListener('click', closeGuideScript);
  const headTitle = el('div', 'gs-head-title');
  headTitle.append(
    el('p', 'gs-head-name', 'Guide Script'),
    el('p', 'gs-head-sub', '导游词 · 背诵'),
  );
  head.append(back, headTitle);
  overlay.append(head);

  const body = el('div', 'gs-body');
  body.append(el('p', 'gs-list-hint', '选择章节开始背诵'));

  const list = el('div', 'gs-list');
  cache.pages.forEach((page, i) => {
    const item = el('button', 'gs-list-item rise');
    const label = el('div', 'gs-list-label');
    label.append(
      el('p', 'gs-list-en', page.chapter),
      el('p', 'gs-list-zh', page.chapterZh),
    );
    const count = el('span', 'gs-list-count', `${page.segments.length} seg`);
    item.append(label, count);
    item.addEventListener('click', () => openPage(i));
    list.append(item);
  });
  body.append(list);
  overlay.append(body);
}

/** 从列表点击条目进入对应章节页（pushState，返回键回列表）。 */
function openPage(i: number): void {
  if (!cache) return;
  if (i < 0 || i >= cache.pages.length) return;
  pageIndex = i;
  history.pushState(
    { echo: 'guide-script-page', page: i },
    '',
    `#/guide-script/${cache.pages[i].id}`,
  );
  renderPage();
}

/** Opens the Guide Script overlay (landing-screen entry). Fetches guide-script.json once. */
export async function openGuideScript(): Promise<void> {
  if (overlay) return;
  const data = await loadData();
  if (!data || data.pages.length === 0) {
    return; // 静默失败：数据缺失时入口无效
  }
  overlay = el('div', 'gs-overlay');
  document.body.appendChild(overlay);
  window.addEventListener('popstate', onPopState);
  history.pushState({ echo: 'guide-script' }, '', '#/guide-script');
  showList();
}

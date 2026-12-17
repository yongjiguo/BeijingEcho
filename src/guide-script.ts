/** Guide Script — 故宫讲解词背诵模块：章节分页 + 段落音频（播放/暂停/停止/重播 + 进度条）
 * + 章节音频离线缓存（IndexedDB Blob，断网可背诵）与删除管理。 */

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

// ---------- 播放模式状态机 ----------
let loopOne = false; // 段落循环：当前段播完自动重播（优先级高于连播推进）
let seqActive = false; // 章节连播激活中
let seqLoop = false; // 连播循环：播到末尾回第1段
let queue: Segment[] = []; // 连播队列（当前页全部段落）
let qIndex = 0; // 连播队列当前位置
/** 当前页各段卡片控件引用：连播推进/高亮/滚动用。 */
const cardRefs = new Map<
  string,
  { toggle: HTMLButtonElement; fill: HTMLElement; card: HTMLElement; loopBtn: HTMLButtonElement }
>();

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

/** ← 按钮固定回主页：跳过章节列表，按当前层级一次性退出（列表=1级，章节页=2级）。 */
function exitToLanding(): void {
  if (!overlay) return;
  const st = window.history.state as GsState | null;
  history.go(st?.echo === 'guide-script-page' ? -2 : -1);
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
      const endedAudio = audio;
      if (!endedAudio) return;
      if (loopOne && activeSegmentId) {
        // 段落循环优先：当前段自动重播（UI 保持播放态）
        endedAudio.currentTime = 0;
        void endedAudio.play().catch(() => {
          if (activeToggle) activeToggle.textContent = '▶ Play';
        });
        return;
      }
      if (seqActive) {
        const next = qIndex + 1;
        if (next < queue.length) {
          qIndex = next;
          void advanceQueue();
          return;
        }
        if (seqLoop) {
          qIndex = 0;
          void advanceQueue();
          return;
        }
        // 连播自然结束
        seqActive = false;
        updateSeqBar();
      }
      // 普通结束：复位当前段按钮与进度条
      if (activeToggle) activeToggle.textContent = '▶ Play';
      if (activeFill) activeFill.style.width = '0%';
      activeToggle = null;
      activeSegmentId = null;
    });
  }
  return audio;
}

// ---------- 离线缓存：IndexedDB Blob（无 SW 也能断网播放：播放前显式取本地 Blob） ----------

const IDB_NAME = 'guide-script';
const IDB_STORE = 'audio';
/** 会话内 Blob 快速命中，避免重复读 IndexedDB。 */
const blobMemo = new Map<string, Blob>();
/** 已创建的 objectURL，删除缓存时 revoke。 */
const objectUrls = new Map<string, string>();

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(IDB_NAME, 1);
    req.onupgradeneeded = () => {
      if (!req.result.objectStoreNames.contains(IDB_STORE)) {
        req.result.createObjectStore(IDB_STORE);
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error ?? new Error('idb open failed'));
  });
}

async function idbGet(key: string): Promise<Blob | null> {
  const memo = blobMemo.get(key);
  if (memo) return memo;
  try {
    const db = await openDb();
    const value = await new Promise<unknown>((resolve, reject) => {
      const tx = db.transaction(IDB_STORE, 'readonly');
      const req = tx.objectStore(IDB_STORE).get(key);
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error ?? new Error('idb get failed'));
    });
    if (value instanceof Blob) {
      blobMemo.set(key, value);
      return value;
    }
    return null;
  } catch {
    return null;
  }
}

async function idbPut(key: string, blob: Blob): Promise<void> {
  const db = await openDb();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(IDB_STORE, 'readwrite');
    tx.objectStore(IDB_STORE).put(blob, key);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error ?? new Error('idb put failed'));
  });
  blobMemo.set(key, blob);
}

async function idbDelete(key: string): Promise<void> {
  const db = await openDb();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(IDB_STORE, 'readwrite');
    tx.objectStore(IDB_STORE).delete(key);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error ?? new Error('idb delete failed'));
  });
  const url = objectUrls.get(key);
  if (url) {
    URL.revokeObjectURL(url);
    objectUrls.delete(key);
  }
  blobMemo.delete(key);
}

/** 播放地址：本地已缓存 → Blob objectURL（离线可用）；否则网络地址。 */
async function resolveSrc(seg: Segment): Promise<string> {
  const blob = await idbGet(seg.audio);
  if (blob) {
    let url = objectUrls.get(seg.audio);
    if (!url) {
      url = URL.createObjectURL(blob);
      objectUrls.set(seg.audio, url);
    }
    return url;
  }
  return asset(seg.audio);
}

interface CacheStatus {
  state: 'none' | 'partial' | 'full';
  cached: number;
  total: number;
}

async function readCacheStatus(page: Page): Promise<CacheStatus> {
  let cached = 0;
  for (const seg of page.segments) {
    if ((await idbGet(seg.audio)) != null) cached += 1;
  }
  const state = cached === 0 ? 'none' : cached === page.segments.length ? 'full' : 'partial';
  return { state, cached, total: page.segments.length };
}

/** 条目缓存行控制：状态展示 + 下载（含续传）+ 删除（行内二次确认防误删）。 */
function mountCacheControls(page: Page, statusEl: HTMLElement, actionBtn: HTMLButtonElement): void {
  let status: CacheStatus = { state: 'none', cached: 0, total: page.segments.length };
  let ready = false;
  let armed = false; // 删除二次确认标记
  let busy = false;
  let timer: ReturnType<typeof setTimeout> | null = null;

  const disarm = (): void => {
    armed = false;
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
    actionBtn.classList.remove('gs-btn-danger');
    paint(); // 超时解除武装时恢复按钮文字为"🗑 删除"
  };

  const paint = (): void => {
    if (!ready || busy) return;
    actionBtn.hidden = false;
    actionBtn.disabled = false;
    if (status.state === 'none') {
      statusEl.textContent = `未缓存 0/${status.total}`;
      actionBtn.textContent = '⬇ 缓存章节';
      actionBtn.classList.remove('gs-btn-danger');
    } else if (status.state === 'partial') {
      statusEl.textContent = `部分缓存 ${status.cached}/${status.total}`;
      actionBtn.textContent = '⬇ 继续缓存';
      actionBtn.classList.remove('gs-btn-danger');
    } else {
      statusEl.textContent = `✓ 已缓存 ${status.total}/${status.total}`;
      actionBtn.textContent = armed ? '确认删除?' : '🗑 删除';
      actionBtn.classList.toggle('gs-btn-danger', armed);
    }
  };

  actionBtn.addEventListener('click', () => {
    if (busy || !ready) return;
    if (status.state === 'full') {
      // 删除流：第一次点武装确认，3秒内再点执行
      if (!armed) {
        armed = true;
        actionBtn.textContent = '确认删除?';
        actionBtn.classList.add('gs-btn-danger');
        timer = setTimeout(disarm, 3000);
        return;
      }
      disarm();
      busy = true;
      stopAudio(); // 停止该章节可能正在播放的音频
      statusEl.textContent = '删除中…';
      actionBtn.hidden = true;
      void (async () => {
        try {
          for (const seg of page.segments) {
            await idbDelete(seg.audio);
          }
          status = { state: 'none', cached: 0, total: status.total };
        } catch {
          // 删除失败保持原状态
        }
        busy = false;
        paint();
      })();
      return;
    }
    // 下载/续传流：fetch 每段存 Blob 到 IndexedDB，已缓存的段跳过
    busy = true;
    disarm();
    actionBtn.hidden = true;
    statusEl.textContent = `⏬ 缓存中 ${status.cached}/${status.total}`;
    void (async () => {
      let done = status.cached;
      try {
        for (const seg of page.segments) {
          if ((await idbGet(seg.audio)) != null) {
            done += 1;
          } else {
            const res = await fetch(asset(seg.audio));
            if (!res.ok) throw new Error(`fetch ${seg.audio} ${res.status}`);
            await idbPut(seg.audio, await res.blob());
            done += 1;
          }
          statusEl.textContent = `⏬ 缓存中 ${done}/${status.total}`;
        }
        status = { state: 'full', cached: status.total, total: status.total };
      } catch {
        // 断网等失败：以实际缓存量刷新状态，支持下次续传
        status = await readCacheStatus(page);
      }
      busy = false;
      paint();
    })();
  });

  void (async () => {
    status = await readCacheStatus(page);
    ready = true;
    paint();
  })();
}

// ---------- 段落卡片与播放 ----------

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
  const loopBtn = el('button', 'gs-btn gs-btn-loop', '🔁 循环');
  if (loopOne) loopBtn.classList.add('gs-btn-active');
  const progress = el('div', 'gs-progress');
  const fill = el('div', 'gs-progress-fill');
  progress.append(fill);
  controls.append(toggle, stop, replay, loopBtn, progress);
  card.append(controls);

  loopBtn.addEventListener('click', () => {
    loopOne = !loopOne;
    // 同步本页所有段卡的循环按钮激活态
    cardRefs.forEach((refs) => {
      refs.loopBtn.classList.toggle('gs-btn-active', loopOne);
    });
    if (seqActive) updateSeqBar(); // 同步连播信息条中的循环状态
  });

  toggle.addEventListener('click', () => {
    // 同段：直接切换播放/暂停
    if (activeSegmentId === seg.id) {
      const a = ensureAudio();
      if (!a.paused) {
        a.pause();
        toggle.textContent = '▶ Play';
        // 连播中手动暂停 = 暂停连播
        if (seqActive) updateSeqBar();
      } else {
        void a.play().catch(() => {
          toggle.textContent = '▶ Play';
        });
        toggle.textContent = '⏸ Pause';
        if (seqActive) updateSeqBar();
      }
      return;
    }
    // 跨段：先解析本地缓存（毫秒级），再播放；连播中 = 队列跳到该段继续连播
    void (async () => {
      if (seqActive) {
        const idx = queue.findIndex((s) => s.id === seg.id);
        if (idx >= 0) qIndex = idx;
      }
      const url = await resolveSrc(seg);
      const a = ensureAudio();
      a.src = url;
      a.currentTime = 0;
      if (activeToggle) activeToggle.textContent = '▶ Play';
      if (activeFill) activeFill.style.width = '0%';
      activeSegmentId = seg.id;
      activeToggle = toggle;
      activeFill = fill;
      void a.play().catch(() => {
        toggle.textContent = '▶ Play';
      });
      toggle.textContent = '⏸ Pause';
      if (seqActive) updateSeqBar();
    })();
  });

  stop.addEventListener('click', () => {
    if (activeSegmentId !== seg.id) return; // 未在播本段，Stop 不动作
    const a = ensureAudio();
    a.pause();
    a.currentTime = 0;
    fill.style.width = '0%';
    toggle.textContent = '▶ Play';
    if (seqActive) {
      seqActive = false; // 手动停止 = 结束连播
      updateSeqBar();
    }
  });

  replay.addEventListener('click', () => {
    void (async () => {
      const url = await resolveSrc(seg);
      const a = ensureAudio();
      a.src = url;
      a.currentTime = 0;
      if (activeToggle) activeToggle.textContent = '▶ Play';
      if (activeFill) activeFill.style.width = '0%';
      activeSegmentId = seg.id;
      activeToggle = toggle;
      activeFill = fill;
      void a.play().catch(() => {
        toggle.textContent = '▶ Play';
      });
      toggle.textContent = '⏸ Pause';
      if (seqActive) updateSeqBar();
    })();
  });

  cardRefs.set(seg.id, { toggle, fill, card, loopBtn });
  return card;
}

// ---------- 视图 ----------

function renderPage(): void {
  if (!overlay || !cache) return;
  stopAudio();
  // 新章节是独立背诵单元：重置播放模式与卡片引用
  seqActive = false;
  loopOne = false;
  cardRefs.clear();
  const page = cache.pages[pageIndex];
  if (!page) return;
  overlay.innerHTML = '';
  overlay.scrollTop = 0;

  const head = el('header', 'gs-head');
  const back = el('button', 'gs-close', '←');
  back.setAttribute('aria-label', 'Back to home');
  back.addEventListener('click', exitToLanding);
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

  // 章节连播条（置于 Prev/Next 上方）
  const seqbar = el('div', 'gs-seqbar rise');
  const seqMain = el('button', 'gs-btn gs-btn-play', '▶ 连播本章');
  const seqInfo = el('span', 'gs-seq-info', '');
  const seqLoopBtn = el('button', 'gs-btn', '🔁 循环');
  seqMain.addEventListener('click', () => {
    const a = ensureAudio();
    if (seqActive) {
      // 连播中：暂停 / 继续
      if (!a.paused) {
        a.pause();
      } else {
        void a.play().catch(() => {
          seqMain.textContent = '▶ 连播本章';
        });
      }
      updateSeqBar();
      return;
    }
    // 开始连播：从第1段顺序播放
    queue = page.segments;
    qIndex = 0;
    seqActive = true;
    updateSeqBar();
    void advanceQueue();
  });
  seqLoopBtn.addEventListener('click', () => {
    seqLoop = !seqLoop;
    seqLoopBtn.classList.toggle('gs-btn-active', seqLoop);
    updateSeqBar(); // 同步信息条"· 循环"显示
  });
  seqbar.append(seqMain, seqInfo, seqLoopBtn);
  body.append(seqbar);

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

// ---------- 章节连播 ----------

/** 连播推进：播放队列当前位置的段落，更新控件/高亮/滚动。 */
async function advanceQueue(): Promise<void> {
  const seg = queue[qIndex];
  if (!seg) {
    seqActive = false;
    updateSeqBar();
    return;
  }
  const url = await resolveSrc(seg);
  const refs = cardRefs.get(seg.id);
  const a = ensureAudio();
  a.src = url;
  a.currentTime = 0;
  if (refs) {
    if (activeToggle) activeToggle.textContent = '▶ Play';
    if (activeFill) activeFill.style.width = '0%';
    activeSegmentId = seg.id;
    activeToggle = refs.toggle;
    activeFill = refs.fill;
    refs.toggle.textContent = '⏸ Pause';
    // 高亮当前段卡片并滚动到视口中央（跟读定位）
    cardRefs.forEach((r, id) => {
      r.card.classList.toggle('gs-card-active', id === seg.id);
    });
    refs.card.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }
  updateSeqBar();
  void a.play()
    .then(() => updateSeqBar()) // play 生效后刷新连播条为"⏸ 暂停"
    .catch(() => {
      if (activeToggle) activeToggle.textContent = '▶ Play';
    });
}

/** 连播条状态渲染。 */
function updateSeqBar(): void {
  const seqMain = overlay?.querySelector('.gs-seqbar .gs-btn-play');
  const seqInfo = overlay?.querySelector('.gs-seq-info');
  if (!(seqMain instanceof HTMLButtonElement) || !(seqInfo instanceof HTMLElement)) return;
  if (seqActive) {
    seqMain.textContent = audio && !audio.paused ? '⏸ 暂停' : '▶ 继续';
    seqInfo.textContent = `连播中 ${Math.min(qIndex + 1, queue.length)} / ${queue.length}${seqLoop ? ' · 循环' : ''}${loopOne ? ' · 单段循环' : ''}`;
  } else {
    seqMain.textContent = '▶ 连播本章';
    seqInfo.textContent = seqLoop ? '循环开' : '';
  }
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
  seqActive = false;
  cardRefs.clear();
  overlay.innerHTML = '';
  overlay.scrollTop = 0;

  const head = el('header', 'gs-head');
  const back = el('button', 'gs-close', '←');
  back.setAttribute('aria-label', 'Back to home');
  back.addEventListener('click', exitToLanding);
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
    const entry = el('div', 'gs-list-entry rise');
    const item = el('button', 'gs-list-item');
    const label = el('div', 'gs-list-label');
    label.append(
      el('p', 'gs-list-en', page.chapter),
      el('p', 'gs-list-zh', page.chapterZh),
    );
    const count = el('span', 'gs-list-count', `${page.segments.length} seg`);
    item.append(label, count);
    item.addEventListener('click', () => openPage(i));
    // 缓存管理行：状态 + 下载/删除按钮（点击不触发进入章节）
    const cacheRow = el('div', 'gs-cache-row');
    const status = el('span', 'gs-cache-status', '检查中…');
    const action = el('button', 'gs-btn gs-cache-btn');
    action.hidden = true;
    cacheRow.append(status, action);
    entry.append(item, cacheRow);
    list.append(entry);
    mountCacheControls(page, status, action);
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

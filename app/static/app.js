/* YT Music player: global audio element, queue, shuffle/repeat/sleep,
   favorites, save-to-playlist — survives htmx page swaps. */
(() => {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const $$ = (s) => Array.from(document.querySelectorAll(s));

  const audio = new Audio();
  audio.preload = 'auto';

  const LS = 'ytmusic.';
  const S = {
    q: [],          // queue of track objects
    i: -1,          // index of current track in q
    repeat: Number(localStorage.getItem(LS + 'repeat') || 0), // 0 off, 1 all, 2 one
    sleepMin: 0,
    sleepTimer: null,
    extending: false, // radio/autoplay queue extension in flight
    fails: 0,
  };
  let order = [];   // playback order (indices into S.q)

  const el = {
    img: $('#p-img'), title: $('#p-title'), artist: $('#p-artist'), fav: $('#p-fav'),
    play: $('#b-play'), playI: $('#b-play-i'), pauseI: $('#b-pause-i'),
    prev: $('#b-prev'), next: $('#b-next'), shuffle: $('#b-shuffle'),
    repeat: $('#b-repeat'), repeatOne: $('#repeat-one'),
    seek: $('#seek'), fill: $('#seek-fill'), tCur: $('#t-cur'), tDur: $('#t-dur'),
    volume: $('#volume'), queueBtn: $('#b-queue'), queuePanel: $('#queue-panel'),
    info: $('#p-info'),
    np: $('#np'), npClose: $('#np-close'), npQueueBtn: $('#np-queue'), npRadio: $('#np-radio'), npImg: $('#np-img'),
    npNoImg: $('#np-noimg'), npTitle: $('#np-title'), npArtist: $('#np-artist'), npFav: $('#np-fav'),
    npPlay: $('#np-play'), npPlayI: $('#np-play-i'), npPauseI: $('#np-pause-i'),
    npPrev: $('#np-prev'), npNext: $('#np-next'), npShuffle: $('#np-shuffle'),
    npRepeat: $('#np-repeat'), npRepeatOne: $('#np-repeat-one'),
    npSeek: $('#np-seek'), npFill: $('#np-seek-fill'), npTCur: $('#np-tcur'), npTDur: $('#np-tdur'),
    queueList: $('#queue-list'),
    sleep: $('#b-sleep'), sleepLabel: $('#sleep-label'),
    modal: $('#modal'), modalList: $('#modal-list'),
    toast: $('#toast'), search: $('#search-input'),
  };

  /* ------------------------------------------------------------ helpers */
  const fmt = (s) => {
    s = Math.max(0, Math.round(s || 0));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
    return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(x).padStart(2, '0');
  };

  let toastTimer = null;
  function toast(msg, ms = 3000) {
    el.toast.textContent = msg;
    el.toast.classList.remove('hidden');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.toast.classList.add('hidden'), ms);
  }

  async function api(path, opts = {}) {
    if (opts.json !== undefined) {
      opts.method = opts.method || 'POST';
      opts.headers = { 'Content-Type': 'application/json' };
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }
    const res = await fetch(path, opts);
    if (res.status === 401) { window.location.assign('/login'); throw new Error('login required'); }
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    return res.status === 204 ? null : res.json();
  }

  function trackFromEl(elm) {
    const d = elm.dataset;
    return {
      videoId: d.vid,
      title: d.title || 'Unknown title',
      artist: d.artist || '',
      album: d.album || '',
      image: d.img || null,
      duration: d.dur ? Number(d.dur) : null,
      artistId: d.artistid || null,
    };
  }

  function queueFrom(elm) {
    // context container = closest .tracks (row list) or .cards (grid), else the element alone
    const ctx = elm.closest('.tracks') || elm.closest('.cards');
    let items = [elm];
    if (ctx) {
      const sel = ctx.classList.contains('tracks') ? '.trow[data-vid]' : '.playable[data-vid]';
      items = Array.from(ctx.querySelectorAll(sel));
    }
    const row = elm.closest('.trow') || elm;
    const idx = Math.max(0, items.indexOf(row));
    return { tracks: items.map(trackFromEl), idx: idx };
  }

  /* -------------------------------------------------------------- queue */
  function buildOrder() {
    order = S.q.map((_, i) => i);
    if (S.shuffle) {
      for (let a = order.length - 1; a > 0; a--) {
        const b = Math.floor(Math.random() * (a + 1));
        [order[a], order[b]] = [order[b], order[a]];
      }
      const p = order.indexOf(S.i);   // keep current at front of the order
      if (p > 0) { order.splice(p, 1); order.unshift(S.i); }
    }
  }

  function setQueue(tracks, idx) {
    if (!tracks.length) return;
    S.q = tracks;
    S.i = Math.min(Math.max(0, idx), tracks.length - 1);
    S.fails = 0;
    buildOrder();
    loadCurrent();
  }

  /* ------------------------------------------------------------ radio */
  async function startRadio(seed) {
    if (!seed) return;
    toast('Starting radio\u2026', 1200);
    try {
      const more = await api(`/api/radio/${seed.videoId}`);
      setQueue([seed, ...more], 0);
      toast('Radio started');
    } catch { toast('Could not start radio'); }
  }

  async function playCardContext(btn) {
    // album / playlist / artist / own-playlist card: fetch its tracks, play from the top
    const kind = btn.dataset.kind, id = btn.dataset.id;
    const label = kind === 'local' ? 'playlist' : kind;
    const title = btn.dataset.title || label;
    toast(`Loading \u201c${title}\u201d\u2026`, 1500);
    try {
      const tracks = await api(`/api/tracks/${kind}/${encodeURIComponent(id)}`);
      if (!tracks.length) throw new Error('no tracks');
      setQueue(tracks, 0);
      toast(`Playing ${label} \u201c${title}\u201d`);
    } catch (e) { toast(`Could not play \u201c${title}\u201d`); }
  }

  async function extendQueue() {
    // Spotify-style autoplay: when the queue runs out, queue similar tracks
    const t = S.q[S.i];
    if (!t || S.extending) return 0;
    S.extending = true;
    try {
      const more = await api(`/api/radio/${t.videoId}`);
      const have = new Set(S.q.map((x) => x.videoId));
      const fresh = more.filter((x) => !have.has(x.videoId));
      if (!fresh.length) return 0;
      const first = S.q.length;
      S.q.push(...fresh);
      buildOrder();
      renderQueue();
      return first;
    } catch { return 0; } finally { S.extending = false; }
  }

  function loadCurrent() {
    const t = S.q[S.i];
    if (!t) return;
    audio.src = `/api/stream/${t.videoId}`;
    audio.play().catch(() => {});
    paintCurrent();
    renderQueue();
    api('/api/history', { json: t }).catch(() => {});
  }

  function nextTrack(userInitiated = true) {
    if (!S.q.length) return;
    if (S.repeat === 2 && !userInitiated) { audio.currentTime = 0; audio.play().catch(() => {}); return; }
    const pos = order.indexOf(S.i);
    let nxt = pos + 1 < order.length ? order[pos + 1] : null;
    if (nxt === null && S.repeat === 1) nxt = order[0];
    if (nxt === null) {
      // queue ran out — keep the music going with similar tracks
      extendQueue().then((first) => {
        if (!first) { audio.pause(); audio.currentTime = 0; paintSeek(); return; }
        const fresh = [];
        for (let k = first; k < S.q.length; k++) fresh.push(k);
        S.i = S.shuffle ? (order.find((x) => fresh.includes(x)) ?? fresh[0]) : fresh[0];
        loadCurrent();
      });
      return;
    }
    S.i = nxt;
    loadCurrent();
  }

  function prevTrack() {
    if (!S.q.length) return;
    if (audio.currentTime > 3) { audio.currentTime = 0; return; }
    const pos = order.indexOf(S.i);
    S.i = pos > 0 ? order[pos - 1] : order[order.length - 1];
    loadCurrent();
  }

  function skip(sec) {
    if (audio.duration) audio.currentTime = Math.min(Math.max(0, audio.currentTime + sec), audio.duration);
  }

  /* ------------------------------------------------------------ UI sync */
  function paintCurrent() {
    const t = S.q[S.i];
    if (!t) return;
    el.img.src = t.image || '';
    el.img.classList.toggle('hidden', !t.image);
    el.title.textContent = t.title;
    el.artist.textContent = t.artist;
    el.fav.dataset.vid = t.videoId;
    el.fav.classList.remove('hidden');
    el.fav.classList.toggle('on', FAV_IDS.has(t.videoId));
    el.tDur.textContent = t.duration ? fmt(t.duration) : '0:00';
    el.npImg.src = t.image || '';
    el.npImg.classList.toggle('hidden', !t.image);
    el.npNoImg.classList.toggle('hidden', !!t.image);
    el.npTitle.textContent = t.title;
    el.npArtist.textContent = t.artist;
    el.npArtist.href = t.artistId ? `/artist/${t.artistId}`
      : `/search?q=${encodeURIComponent(t.artist)}`;
    el.npFav.dataset.vid = t.videoId;
    el.npFav.classList.toggle('on', FAV_IDS.has(t.videoId));
    el.npTDur.textContent = el.tDur.textContent;
    paintRowStates();
    if ('mediaSession' in navigator) {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: t.title, artist: t.artist, album: t.album || 'YouTube Music',
        artwork: t.image ? [{ src: t.image, sizes: '512x512' }] : [],
      });
    }
    document.title = `${t.title} — ${t.artist} · YT Music`;
  }

  function paintPlayBtn() {
    const playing = !audio.paused;
    el.playI.classList.toggle('hidden', playing);
    el.pauseI.classList.toggle('hidden', !playing);
    el.npPlayI.classList.toggle('hidden', playing);
    el.npPauseI.classList.toggle('hidden', !playing);
    paintRowStates();
    if ('mediaSession' in navigator) {
      navigator.mediaSession.playbackState = playing ? 'playing' : 'paused';
    }
  }

  function paintRowStates() {
    const t = S.q[S.i];
    $$('.trow').forEach((r) => {
      r.classList.remove('is-playing', 'is-paused');
      if (t && r.dataset.vid === t.videoId) r.classList.add(audio.paused ? 'is-paused' : 'is-playing');
    });
  }

  function paintSeek() {
    const d = audio.duration || S.q[S.i]?.duration || 0;
    const pct = d ? `${(audio.currentTime / d) * 100}%` : '0%';
    el.fill.style.width = pct;
    el.npFill.style.width = pct;
    el.tCur.textContent = el.npTCur.textContent = fmt(audio.currentTime);
    if (audio.duration) el.tDur.textContent = el.npTDur.textContent = fmt(audio.duration);
  }

  function paintShuffle() {
    el.shuffle.classList.toggle('state-active', S.shuffle);
    el.npShuffle.classList.toggle('state-active', S.shuffle);
  }

  function syncFavButtons() {
    $$('.favbtn').forEach((b) => b.classList.toggle('on', FAV_IDS.has(b.dataset.vid)));
  }

  function renderQueue() {
    if (!S.q.length) { el.queueList.innerHTML = '<p class="text-sm text-neutral-500 px-2">Nothing queued.</p>'; return; }
    const rows = [S.i, ...order.filter((i) => i !== S.i)];
    el.queueList.innerHTML = rows.map((i, n) => {
      const t = S.q[i];
      const cur = i === S.i;
      return `<div class="qrow flex items-center gap-3 rounded-md px-2 py-2 text-sm ${cur ? 'bg-white/10' : 'hover:bg-white/5'}"
                data-i="${i}">
        <img src="${esc(t.image || '')}" class="w-10 h-10 rounded bg-neutral-800 object-cover shrink-0 ${t.image ? '' : 'invisible'}" alt="">
        <div class="min-w-0 flex-1">
          <div class="truncate ${cur ? 'text-spot font-medium' : 'text-white'}">${esc(t.title)}</div>
          <div class="truncate text-xs text-neutral-400">${esc(t.artist)}</div>
        </div>
        <button class="q-x text-neutral-500 hover:text-white shrink-0" title="Remove">✕</button>
      </div>`;
    }).join('')
      + (S.repeat === 0
        ? '<p class="mt-3 px-2 text-xs text-neutral-500">When this runs out, similar tracks keep playing automatically.</p>'
        : '');
  }

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  /* ------------------------------------------------------------- controls */
  function togglePlay() {
    if (!audio.src) {
      if (S.q.length) { loadCurrent(); return; }
      const first = document.querySelector('.trow[data-vid], .playable[data-vid]');
      if (first) { const q = queueFrom(first); setQueue(q.tracks, q.idx); }
      return;
    }
    audio.paused ? audio.play() : audio.pause();
  }

  function toggleShuffle() {
    S.shuffle = !S.shuffle;
    localStorage.setItem(LS + 'shuffle', S.shuffle ? '1' : '0');
    paintShuffle();
    if (S.q.length) buildOrder();
    toast(S.shuffle ? 'Shuffle on' : 'Shuffle off', 1500);
  }

  function cycleRepeat() {
    S.repeat = (S.repeat + 1) % 3;
    localStorage.setItem(LS + 'repeat', String(S.repeat));
    paintRepeat();
    toast(['Repeat off', 'Repeat queue', 'Repeat one'][S.repeat], 1500);
  }

  function paintRepeat() {
    el.repeat.classList.toggle('state-active', S.repeat > 0);
    el.repeatOne.classList.toggle('hidden', S.repeat !== 2);
    el.npRepeat.classList.toggle('state-active', S.repeat > 0);
    el.npRepeatOne.classList.toggle('hidden', S.repeat !== 2);
  }

  function cycleSleep() {
    const steps = [0, 15, 30, 45, 60, 120];
    S.sleepMin = steps[(steps.indexOf(S.sleepMin) + 1) % steps.length];
    clearTimeout(S.sleepTimer);
    if (S.sleepMin) {
      S.sleepTimer = setTimeout(() => {
        audio.pause();
        S.sleepMin = 0;
        el.sleep.classList.remove('state-active');
        el.sleepLabel.textContent = '';
        toast('Sleep timer: playback stopped');
      }, S.sleepMin * 60000);
      el.sleep.classList.add('state-active');
      el.sleepLabel.textContent = `${S.sleepMin}m`;
      toast(`Sleeping in ${S.sleepMin} minutes`);
    } else {
      el.sleep.classList.remove('state-active');
      el.sleepLabel.textContent = '';
      toast('Sleep timer off');
    }
  }

  function toggleQueue() {
    const on = el.queuePanel.classList.toggle('hidden');
    el.queuePanel.classList.toggle('flex', !on);
    el.queueBtn.classList.toggle('state-active', !on);
    if (!on) renderQueue();
  }

  /* ------------------------------------------------------------ favorites */
  async function toggleFav(btn) {
    // the player-bar and now-playing hearts only carry data-vid: take the
    // full track from the queue, otherwise we'd store "Unknown title"
    const fromPlayer = btn === el.fav || btn === el.npFav;
    const t = fromPlayer
      ? S.q[S.i] || { videoId: btn.dataset.vid }
      : trackFromEl(btn.closest('.trow') || btn);
    try {
      const r = await api('/api/favorite', { json: t });
      if (r.favorited) FAV_IDS.add(t.videoId); else FAV_IDS.delete(t.videoId);
      syncFavButtons();
      toast(r.favorited ? 'Added to Liked Songs' : 'Removed from Liked Songs', 1600);
    } catch (e) { toast('Could not update Liked Songs'); }
  }

  /* ---------------------------------------------------- save-to-playlist */
  let modalTrack = null;

  function openModal(track) {
    modalTrack = track;
    el.modal.classList.remove('hidden');
    el.modal.classList.add('flex');
    loadModalList();
  }

  function closeModal() {
    el.modal.classList.add('hidden');
    el.modal.classList.remove('flex');
    modalTrack = null;
  }

  async function loadModalList() {
    try {
      const pls = await api('/api/playlists');
      el.modalList.innerHTML = pls.length
        ? pls.map((p) => `<button class="pl-item flex items-center justify-between gap-2 rounded-md px-3 py-2.5 text-sm hover:bg-white/10 text-left" data-id="${p.id}">
            <span class="truncate">${esc(p.name)}</span>
            <span class="text-xs text-neutral-500 shrink-0">${p.items}</span></button>`).join('')
        : '<p class="text-sm text-neutral-500">No playlists yet — create one above.</p>';
    } catch (e) { el.modalList.innerHTML = '<p class="text-sm text-red-400">Could not load playlists.</p>'; }
  }

  async function saveToPlaylist(id) {
    if (!modalTrack) return;
    try {
      await api(`/api/playlists/${id}/items`, { json: modalTrack });
      const name = el.modalList.querySelector(`[data-id="${id}"] span`)?.textContent || 'playlist';
      toast(`Saved to “${name}”`);
    } catch (e) { toast('Could not save to playlist'); }
  }

  /* -------------------------------------------------------- global clicks */
  // card play buttons must beat hx-boost to the click, so handle them in the
  // capture phase and stop propagation (ctrl/cmd-click still opens the page)
  document.addEventListener('click', (e) => {
    const fab = e.target.closest?.('.js-card-play');
    if (!fab || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    playCardContext(fab);
  }, true);

  document.addEventListener('click', (e) => {
    const hit = (sel) => e.target.closest(sel);

    let x = hit('.js-play');
    if (x) { const q = queueFrom(x.closest('.trow') || x); setQueue(q.tracks, q.idx); return; }

    x = hit('.js-play-all');
    if (x) { const rows = $$('.tracks .trow[data-vid]');
      if (rows.length) setQueue(rows.map(trackFromEl), 0); return; }

    x = hit('.js-shuffle-all');
    if (x) {
      if (!S.shuffle) toggleShuffle();
      const rows = $$('.tracks .trow[data-vid]');
      if (rows.length) setQueue(rows.map(trackFromEl), Math.floor(Math.random() * rows.length));
      return;
    }

    x = hit('.js-radio');
    if (x) { startRadio(trackFromEl(x.closest('.trow') || x)); return; }

    x = hit('.js-fav');
    if (x) { toggleFav(x); return; }

    x = hit('.js-add');
    if (x) { openModal(trackFromEl(x.closest('.trow') || x)); return; }

    x = hit('.js-move-up, .js-move-down');
    if (x) { moveRow(x, x.classList.contains('js-move-up') ? -1 : 1); return; }

    x = hit('.js-remove');
    if (x) {
      const row = x.closest('.trow');
      api(`/api/playlists/${x.dataset.pid}/items/${row.dataset.vid}`, { method: 'DELETE' })
        .then(() => { row.remove(); toast('Removed from playlist', 1600); })
        .catch(() => toast('Could not remove track'));
      return;
    }

    x = hit('.js-del-pl');
    if (x && confirm(`Delete playlist “${x.dataset.name}”?`)) {
      api(`/api/playlists/${x.dataset.pid}`, { method: 'DELETE' })
        .then(() => { window.location.href = '/library'; })
        .catch(() => toast('Could not delete playlist'));
      return;
    }

    x = hit('.pl-item');
    if (x) { saveToPlaylist(x.dataset.id); return; }

    if (hit('#modal-close') || (e.target === el.modal)) { closeModal(); return; }

    x = hit('.qrow');
    if (x && !hit('.q-x')) { S.i = Number(x.dataset.i); loadCurrent(); return; }
  });

  $('#modal').querySelector('#new-pl-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const name = $('#new-pl-name').value.trim();
    if (!name) return;
    try {
      const pl = await api('/api/playlists', { json: { name } });
      $('#new-pl-name').value = '';
      await loadModalList();
      await saveToPlaylist(pl.id);
    } catch (err) { toast('Could not create playlist'); }
  });

  /* ------------------------------------------- touch-friendly row moving */
  // keep numbers + ↑↓ disabled-states in sync with the current DOM order
  const renumberRows = (rows) => {
    rows.forEach((rw, n) => {
      const num = rw.querySelector('.num');
      if (num) num.textContent = n + 1;
      rw.querySelector('.js-move-up')?.classList.toggle('invisible', n === 0);
      rw.querySelector('.js-move-down')?.classList.toggle('invisible', n === rows.length - 1);
    });
  };

  async function moveRow(btn, dir) {
    const row = btn.closest('.trow');
    const ctx = row?.closest('.tracks');
    if (!row || !ctx) return;
    const rows = Array.from(ctx.querySelectorAll('.trow[data-vid]'));
    const i = rows.indexOf(row);
    const j = i + dir;
    if (j < 0 || j >= rows.length) return;
    if (dir < 0) row.parentElement.insertBefore(row, rows[j]);
    else row.parentElement.insertBefore(rows[j], row);
    const after = Array.from(ctx.querySelectorAll('.trow[data-vid]'));
    renumberRows(after);
    try {
      await api(`/api/playlists/${ctx.dataset.local}/reorder`,
                { json: { order: after.map((rw) => rw.dataset.vid) } });
      toast('Order saved');
    } catch { toast('Could not save the new order'); }
  }

  /* ------------------------------------------- playlist drag reordering */
  let dragRow = null;
  const clearDropMarks = () =>
    $$('.trow.drop-before, .trow.drop-after').forEach((r) => r.classList.remove('drop-before', 'drop-after'));
  const endDrag = () => {
    clearDropMarks();
    if (dragRow) { dragRow.classList.remove('dragging'); dragRow = null; }
  };

  document.addEventListener('dragstart', (e) => {
    const row = e.target.closest?.('.trow[draggable="true"]');
    if (!row) return;
    dragRow = row;
    row.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', row.dataset.vid);
  });
  document.addEventListener('dragover', (e) => {
    if (!dragRow) return;
    const row = e.target.closest?.('.trow[draggable="true"]');
    if (!row || row === dragRow || row.parentElement !== dragRow.parentElement) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    const r = row.getBoundingClientRect();
    const before = e.clientY < r.top + r.height / 2;
    row.classList.toggle('drop-before', before);
    row.classList.toggle('drop-after', !before);
  });
  document.addEventListener('drop', async (e) => {
    if (!dragRow) return;
    e.preventDefault();
    const row = e.target.closest?.('.trow[draggable="true"]');
    const ctx = dragRow.closest('.tracks');
    if (row && row !== dragRow && row.parentElement === dragRow.parentElement && ctx) {
      const r = row.getBoundingClientRect();
      const before = e.clientY < r.top + r.height / 2;
      row.parentElement.insertBefore(dragRow, before ? row : row.nextSibling);
      const rows = Array.from(ctx.querySelectorAll('.trow[data-vid]'));
      renumberRows(rows);
      try {
        await api(`/api/playlists/${ctx.dataset.local}/reorder`,
                  { json: { order: rows.map((rw) => rw.dataset.vid) } });
        toast('Order saved');
      } catch { toast('Could not save the new order'); }
    }
    endDrag();
  });
  document.addEventListener('dragend', endDrag);

  el.queueList.addEventListener('click', (e) => {
    const x = e.target.closest('.q-x');
    if (!x) return;
    const row = x.closest('.qrow');
    const i = Number(row.dataset.i);
    S.q.splice(i, 1);
    if (i < S.i) S.i--; else if (i === S.i) {
      S.i = Math.min(S.i, S.q.length - 1);
      if (S.i < 0) { audio.pause(); audio.removeAttribute('src'); }
      else loadCurrent();
    }
    buildOrder(); renderQueue();
  });

  /* ------------------------------------------------------------- seekbar */
  let dragging = false;
  function seekTo(e, bar) {
    const r = bar.getBoundingClientRect();
    const frac = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
    const d = audio.duration || S.q[S.i]?.duration || 0;
    if (d) { audio.currentTime = frac * d; paintSeek(); }
  }
  for (const bar of [el.seek, el.npSeek]) {
    bar.addEventListener('pointerdown', (e) => { dragging = true; bar.setPointerCapture(e.pointerId); seekTo(e, bar); });
    bar.addEventListener('pointermove', (e) => { if (dragging) seekTo(e, bar); });
    bar.addEventListener('pointerup', () => { dragging = false; });
  }

  /* --------------------------------------------------------- now playing */
  const openNp = () => { if (S.q[S.i]) el.np.classList.remove('hidden'); };
  const closeNp = () => el.np.classList.add('hidden');
  el.info.addEventListener('click', openNp);
  el.npClose.addEventListener('click', closeNp);
  el.npQueueBtn.addEventListener('click', () => { closeNp(); toggleQueue(); });

  /* ---------------------------------------------------------- audio events */
  audio.addEventListener('play', paintPlayBtn);
  audio.addEventListener('pause', paintPlayBtn);
  audio.addEventListener('timeupdate', paintSeek);
  audio.addEventListener('loadedmetadata', paintSeek);
  audio.addEventListener('ended', () => nextTrack(false));
  audio.addEventListener('loadedmetadata', () => { S.fails = 0; }); // a good track resets the failure streak
  audio.addEventListener('error', () => {
    if (!audio.src || !S.q.length) return;
    S.fails++;
    if (S.fails > Math.min(S.q.length, 5)) { toast('Multiple tracks failed — is YouTube reachable?'); return; }
    const t = S.q[S.i];
    toast(`“${t?.title || t?.videoId}” unavailable — skipping`, 2500);
    setTimeout(() => nextTrack(true), 400);
  });

  /* ------------------------------------------------------------- buttons */
  el.play.addEventListener('click', togglePlay);
  el.next.addEventListener('click', () => nextTrack(true));
  el.prev.addEventListener('click', prevTrack);
  el.shuffle.addEventListener('click', toggleShuffle);
  el.repeat.addEventListener('click', cycleRepeat);
  el.sleep.addEventListener('click', cycleSleep);
  el.queueBtn.addEventListener('click', toggleQueue);
  el.npPlay.addEventListener('click', togglePlay);
  el.npNext.addEventListener('click', () => nextTrack(true));
  el.npPrev.addEventListener('click', prevTrack);
  el.npShuffle.addEventListener('click', toggleShuffle);
  el.npRepeat.addEventListener('click', cycleRepeat);
  el.npRadio.addEventListener('click', () => startRadio(S.q[S.i]));

  const volumeInputs = document.querySelectorAll('.js-volume');
  const setVolume = (v) => {
    v = Math.max(0, Math.min(100, Math.round(Number(v)) || 0));
    audio.volume = v / 100;
    localStorage.setItem(LS + 'volume', v);
    volumeInputs.forEach((i) => (i.value = v));
  };
  volumeInputs.forEach((i) => i.addEventListener('input', () => setVolume(i.value)));
  setVolume(localStorage.getItem(LS + 'volume') ?? 80);

  /* ---------------------------------------------------------- media keys */
  if ('mediaSession' in navigator) {
    navigator.mediaSession.setActionHandler('play', () => audio.play());
    navigator.mediaSession.setActionHandler('pause', () => audio.pause());
    navigator.mediaSession.setActionHandler('previoustrack', prevTrack);
    navigator.mediaSession.setActionHandler('nexttrack', () => nextTrack(true));
  }

  /* --------------------------------------------------------- keyboard */
  document.addEventListener('keydown', (e) => {
    if (e.target.matches('input, textarea, select, [contenteditable]')) {
      if (e.key === 'Escape') e.target.blur();
      return;
    }
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    switch (e.key) {
      case ' ': e.preventDefault(); togglePlay(); break;
      case 'ArrowRight': skip(5); break;
      case 'ArrowLeft': skip(-5); break;
      case 'ArrowUp': e.preventDefault(); el.volume.value = Math.min(100, Number(el.volume.value) + 5); el.volume.dispatchEvent(new Event('input')); break;
      case 'ArrowDown': e.preventDefault(); el.volume.value = Math.max(0, Number(el.volume.value) - 5); el.volume.dispatchEvent(new Event('input')); break;
      case 'n': case 'j': nextTrack(true); break;
      case 'p': case 'b': prevTrack(); break;
      case 's': toggleShuffle(); break;
      case 'r': cycleRepeat(); break;
      case 'q': toggleQueue(); break;
      case 'f': {
        const t = S.q[S.i];
        if (t) document.querySelectorAll(`.trow[data-vid="${t.videoId}"]`)[0]?.scrollIntoView({ block: 'center', behavior: 'smooth' });
        break;
      }
      case '/': e.preventDefault(); el.search?.focus(); el.search?.select(); break;
      case 'Escape':
        if (!el.np.classList.contains('hidden')) { closeNp(); break; }
        if (!el.modal.classList.contains('hidden')) closeModal();
        break;
    }
  });

  /* ----------------------------------------------- htmx lifecycle hooks */
  document.addEventListener('htmx:afterSwap', () => {
    syncFavButtons();
    paintRowStates();
    if (S.q[S.i]) document.title = `${S.q[S.i].title} — ${S.q[S.i].artist} · YT Music`;
  });

  /* --------------------------------------------------------------- init */
  S.shuffle = localStorage.getItem(LS + 'shuffle') === '1';
  paintShuffle();
  paintRepeat();

  /* ------------------------------------------------- PWA service worker */
  if ('serviceWorker' in navigator && location.protocol !== 'file:') {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }
})();

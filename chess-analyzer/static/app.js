/* Chess Analyzer - browser client. No external dependencies. */
(() => {
'use strict';

// ------------------------------------------------------------------ helpers
const $ = (s, r = document) => r.querySelector(s);
const START_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';
const GLYPH = { k: '\u265A', q: '\u265B', r: '\u265C', b: '\u265D', n: '\u265E', p: '\u265F' };
const TEXT_VS = '\uFE0E'; // force text (not emoji) presentation
const isWhite = p => p === p.toUpperCase();
const sqName = i => 'abcdefgh'[i & 7] + (8 - (i >> 3));
const sqIdx = n => (8 - parseInt(n[1], 10)) * 8 + (n.charCodeAt(0) - 97);
const esc = s => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const clone = o => JSON.parse(JSON.stringify(o));
const rndId = () => Array.from({ length: 20 }, () => Math.floor(Math.random() * 36).toString(36)).join('');
const fmtNum = n => n == null ? '–' : n >= 1e9 ? (n / 1e9).toFixed(2) + 'G' : n >= 1e6 ? (n / 1e6).toFixed(2) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(1) + 'k' : String(n);

function parseFen(fen) {
  const [b, t = 'w', c = '-', ep = '-', h = '0', f = '1'] = fen.trim().split(/\s+/);
  const pieces = Array(64).fill(null);
  let i = 0;
  for (const ch of b) {
    if (ch === '/') continue;
    if (/\d/.test(ch)) i += +ch; else pieces[i++] = ch;
  }
  return { pieces, turn: t, castling: c, ep, half: +h || 0, full: +f || 1 };
}
function toFen(p) {
  const rows = [];
  for (let r = 0; r < 8; r++) {
    let s = '', e = 0;
    for (let f = 0; f < 8; f++) {
      const pc = p.pieces[r * 8 + f];
      if (!pc) e++; else { if (e) { s += e; e = 0; } s += pc; }
    }
    if (e) s += e;
    rows.push(s);
  }
  return `${rows.join('/')} ${p.turn} ${p.castling || '-'} ${p.ep || '-'} ${p.half} ${p.full}`;
}
// Apply a UCI move to a position locally, so a player's own move can be drawn
// the instant the piece is dropped — before the server round-trip returns. The
// server response stays authoritative and overwrites this once it arrives.
function applyUci(pos, uci) {
  const p = clone(pos);
  const from = sqIdx(uci.slice(0, 2));
  const to = sqIdx(uci.slice(2, 4));
  const promo = uci.length >= 5 ? uci[4] : null;
  const piece = p.pieces[from];
  const white = isWhite(piece);
  const isPawn = piece.toUpperCase() === 'P';
  const dst = pos.pieces[to];                                  // occupant before moving
  const enPassant = isPawn && (from & 7) !== (to & 7) && !dst;  // diagonal onto empty square

  if (enPassant) p.pieces[(from & ~7) + (to & 7)] = null;       // remove captured pawn
  p.pieces[to] = promo ? (white ? promo.toUpperCase() : promo.toLowerCase()) : piece;
  p.pieces[from] = null;

  if (piece.toUpperCase() === 'K' && Math.abs((from & 7) - (to & 7)) === 2) { // castling
    const rank = from & ~7;
    if ((to & 7) === 6) { p.pieces[rank + 5] = p.pieces[rank + 7]; p.pieces[rank + 7] = null; }
    else { p.pieces[rank + 3] = p.pieces[rank + 0]; p.pieces[rank + 0] = null; }
  }

  let cr = (p.castling || '-').split('').filter(c => c !== '-'); // update castling rights
  const dropRight = sq => {
    if (sq === 0) cr = cr.filter(c => c !== 'Q');
    if (sq === 7) cr = cr.filter(c => c !== 'K');
    if (sq === 56) cr = cr.filter(c => c !== 'q');
    if (sq === 63) cr = cr.filter(c => c !== 'k');
  };
  if (piece.toUpperCase() === 'K') cr = cr.filter(c => c !== 'K' && c !== 'k');
  if (piece.toUpperCase() === 'R') dropRight(from);
  dropRight(to);                                                // a rook taken on its home square
  p.castling = cr.length ? cr.join('') : '-';

  p.ep = (isPawn && Math.abs((from >> 3) - (to >> 3)) === 2) ? sqName((from + to) >> 1) : '-';
  p.half = (!!dst || enPassant || isPawn) ? 0 : p.half + 1;
  if (!white) p.full += 1;
  p.turn = white ? 'b' : 'w';
  return p;
}

// ------------------------------------------------------------------ state
const PREF_KEY = 'chess-analyzer-prefs-v1';
const prefs = (() => { try { return JSON.parse(localStorage.getItem(PREF_KEY)) || {}; } catch { return {}; } })();
const savePrefs = () => { try { localStorage.setItem(PREF_KEY, JSON.stringify({
  engine: S.engineId, mode: S.mode, turnMode: S.turnMode, arrowFilter: S.arrowFilter, limit: S.limit,
  multipv: S.multipv, flipped: S.flipped, analysisOn: S.analysisOn, fen: S.pos ? toFen(S.pos) : null,
})); } catch { /* storage may be unavailable */ } };

const S = {
  client: rndId(),
  engines: [], defaultEngine: null, engineId: prefs.engine || null,
  optionsData: null, optionsRev: -1,
  mode: prefs.mode === 'free' ? 'free' : 'play',
  turnMode: prefs.turnMode || 'auto',
  arrowFilter: prefs.arrowFilter || 'both',
  flipped: !!prefs.flipped,
  limit: prefs.limit || { mode: 'infinite', value: 5 },
  multipv: prefs.multipv || 3,
  analysisOn: prefs.analysisOn !== false,
  pos: parseFen(START_FEN), info: { in_check: false, terminal: null }, legal: [],
  moves: [], moveBase: { turn: 'w', full: 1, fen: START_FEN }, lastMove: null,
  committed: null, undo: [],
  selected: null, busy: false, editGen: 0,
  editor: false, draft: null, tool: null,
  seq: 0, analysis: null, anTimer: 0, thinking: false,
  booted: false, prevStatus: {}, lastMsg: Date.now(), renderQueued: false,
};

const curPos = () => (S.editor ? S.draft : S.pos);
const selectedEngine = () => S.engines.find(e => e.id === S.engineId) || null;

// ------------------------------------------------------------------ toasts
const toastBox = $('#toasts');
const recentToasts = new Map();
function toast(msg, level = 'info', ms) {
  const now = Date.now();
  if (recentToasts.get(msg) > now - 1800) return;
  recentToasts.set(msg, now);
  const el = document.createElement('div');
  el.className = 'toast ' + level;
  el.textContent = msg;
  el.onclick = () => el.remove();
  toastBox.appendChild(el);
  while (toastBox.children.length > 4) toastBox.firstChild.remove();
  setTimeout(() => el.remove(), ms || (level === 'error' ? 7000 : 3500));
}

// ------------------------------------------------------------------ API
async function api(path, body) {
  let res;
  try {
    res = await fetch(path, body === undefined ? { cache: 'no-store' } : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), cache: 'no-store',
    });
  } catch (e) {
    toast('Cannot reach the server. Is it still running?', 'error');
    return { ok: false, error: 'Cannot reach the server.', network: true };
  }
  try { return await res.json(); } catch { return { ok: false, error: `Server error (${res.status}).` }; }
}

// ------------------------------------------------------------------ connection (SSE)
let es = null;
function setConn(state) {
  const el = $('#conn'), txt = $('#connText');
  el.className = 'badge ' + (state === 'online' ? 'ok' : state === 'offline' ? 'bad' : 'warn');
  txt.textContent = state === 'online' ? 'Connected' : state === 'offline' ? 'Disconnected' : 'Reconnecting…';
}
function connect() {
  if (es) { try { es.close(); } catch { /* ignore */ } }
  setConn('reconnecting');
  es = new EventSource('/api/stream?client=' + encodeURIComponent(S.client));
  es.onopen = () => { S.lastMsg = Date.now(); setConn('online'); };
  es.onmessage = ev => {
    S.lastMsg = Date.now();
    setConn('online');
    try { onMessage(JSON.parse(ev.data)); } catch (e) { console.error(e); }
  };
  es.onerror = () => {
    setConn(es.readyState === 2 ? 'offline' : 'reconnecting');
    if (S.thinking) setThinking(false);
    if (es.readyState === 2) setTimeout(connect, 2000);
  };
}
setInterval(() => { // watchdog: server sends a keep-alive every ~12 s
  if (Date.now() - S.lastMsg > 35000) { S.lastMsg = Date.now(); connect(); }
}, 5000);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && es && es.readyState !== 1) connect();
});

function onMessage(m) {
  switch (m.type) {
    case 'hello':
      S.engines = m.engines; S.defaultEngine = m.default; S.config = m.config;
      onEngines();
      if (S.booted) scheduleAnalysis(0); // (re)connected: resume analysis
      break;
    case 'engines':
      S.engines = m.engines; S.defaultEngine = m.default; S.config = m.config;
      onEngines();
      break;
    case 'analysis':
      if (m.seq !== S.seq || m.engine !== S.engineId) return; // stale
      S.analysis = m;
      setThinking(m.state === 'thinking');
      queueRender();
      break;
    case 'error':
      toast(m.message, 'error');
      if (m.fatal && m.seq === S.seq) { setThinking(false); S.analysisError = m.message; queueRender(); }
      break;
    case 'preempted':
      toast(m.message, 'warn');
      setThinking(false);
      break;
    case 'toast':
      toast(m.message, m.level || 'info');
      break;
    case 'options':
      if (m.engine === S.engineId) loadOptions();
      break;
  }
}

// ------------------------------------------------------------------ thinking indicator
function setThinking(on) {
  S.thinking = on;
  $('#thinking').classList.toggle('hidden', !on);
  queueRender();
}

// ------------------------------------------------------------------ board rendering
const boardEl = $('#board');
const wrapEl = $('#boardWrap');
let squares = [];

function buildBoard() {
  boardEl.innerHTML = '';
  squares = [];
  for (let d = 0; d < 64; d++) {
    const idx = S.flipped ? 63 - d : d;
    const el = document.createElement('div');
    el.className = 'sq' + (((idx >> 3) + (idx & 7)) % 2 ? ' dark' : '');
    el.dataset.idx = idx;
    const col = d & 7, row = d >> 3;
    if (col === 0) el.insertAdjacentHTML('beforeend', `<i class="coord r">${8 - (idx >> 3)}</i>`);
    if (row === 7) el.insertAdjacentHTML('beforeend', `<i class="coord f">${'abcdefgh'[idx & 7]}</i>`);
    boardEl.appendChild(el);
    squares.push(el);
  }
  $('#evalbar').classList.toggle('flipped', S.flipped);
  renderBoard();
}

function kingSquare(pos, color) {
  const k = color === 'w' ? 'K' : 'k';
  return pos.pieces.indexOf(k);
}

function renderBoard() {
  const pos = curPos();
  const dests = new Map();
  if (S.selected !== null && S.mode === 'play' && !S.editor) {
    const from = sqName(S.selected);
    for (const u of S.legal) if (u.startsWith(from)) dests.set(sqIdx(u.slice(2, 4)), true);
  }
  const checkSq = (!S.editor && S.info.in_check) ? kingSquare(pos, pos.turn) : -1;
  const dragFrom = drag && drag.moving ? drag.from : -1;
  for (const el of squares) {
    const idx = +el.dataset.idx;
    const pc = pos.pieces[idx];
    let node = el.querySelector('.pc');
    if (pc) {
      if (!node) { node = document.createElement('span'); el.appendChild(node); }
      node.className = 'pc ' + (isWhite(pc) ? 'w' : 'b') + (idx === dragFrom ? ' drag-src' : '');
      node.textContent = GLYPH[pc.toLowerCase()] + TEXT_VS;
    } else if (node) node.remove();
    el.classList.toggle('sel', idx === S.selected && !S.editor);
    el.classList.toggle('last', !!S.lastMove && !S.editor && (idx === S.lastMove[0] || idx === S.lastMove[1]));
    el.classList.toggle('check', idx === checkSq);
    el.classList.toggle('dest', dests.has(idx));
    el.classList.toggle('cap', dests.has(idx) && !!pc);
  }
  renderStatus();
}

function renderStatus() {
  const pos = curPos();
  const el = $('#statusLine');
  el.classList.remove('err');
  if (S.editor) { el.textContent = 'Editing position – analysis paused.'; return; }
  const side = pos.turn === 'w' ? 'White' : 'Black';
  const other = pos.turn === 'w' ? 'Black' : 'White';
  let t;
  if (S.info.terminal === 'checkmate') t = `Checkmate – ${other} wins.`;
  else if (S.info.terminal === 'stalemate') t = 'Stalemate – draw.';
  else t = `${side} to move${S.info.in_check ? ' (in check)' : ''}` + (S.info.insufficient ? ' – insufficient material' : '');
  el.textContent = t + (S.mode === 'free' ? ' · free-move mode' : '');
}

// ------------------------------------------------------------------ drag & drop / click
let drag = null;
let ghost = null;

function sqFromPoint(x, y) {
  const r = boardEl.getBoundingClientRect();
  if (x < r.left || x >= r.right || y < r.top || y >= r.bottom) return -1;
  const col = Math.floor((x - r.left) / r.width * 8), row = Math.floor((y - r.top) / r.height * 8);
  return (S.flipped ? 7 - row : row) * 8 + (S.flipped ? 7 - col : col);
}
function canMove(piece) {
  if (!piece) return false;
  if (S.editor || S.mode === 'free') return true;
  return isWhite(piece) === (S.pos.turn === 'w');
}
function makeGhost(piece) {
  const r = boardEl.getBoundingClientRect();
  const sz = r.width / 8;
  ghost = document.createElement('div');
  ghost.className = 'ghost';
  ghost.style.width = ghost.style.height = sz + 'px';
  ghost.style.fontSize = sz * 0.84 + 'px';
  ghost.innerHTML = `<span class="pc ${isWhite(piece) ? 'w' : 'b'}" style="font-size:${sz * 0.84}px">${GLYPH[piece.toLowerCase()]}${TEXT_VS}</span>`;
  document.body.appendChild(ghost);
}
function moveGhost(x, y, touch) {
  if (!ghost) return;
  const sz = boardEl.getBoundingClientRect().width / 8;
  ghost.style.left = x + 'px';
  ghost.style.top = (y - (touch ? sz * 0.7 : 0)) + 'px';
}
let overEl = null;
function setOver(idx) {
  if (overEl) overEl.classList.remove('over');
  overEl = idx >= 0 ? squares.find(s => +s.dataset.idx === idx) : null;
  if (overEl) overEl.classList.add('over');
}

boardEl.addEventListener('pointerdown', e => {
  if (e.pointerType === 'mouse' && e.button !== 0) return;
  if (!$('#promo').classList.contains('hidden')) return;
  const idx = sqFromPoint(e.clientX, e.clientY);
  if (idx < 0) return;
  e.preventDefault();
  const piece = curPos().pieces[idx];
  drag = { id: e.pointerId, from: idx, piece, tray: null, x0: e.clientX, y0: e.clientY, moving: false,
           touch: e.pointerType !== 'mouse', movable: canMove(piece) };
});

$('#tray').addEventListener('pointerdown', e => {
  const b = e.target.closest('button[data-piece]');
  if (!b || e.pointerType === 'mouse' && e.button !== 0) return;
  e.preventDefault();
  drag = { id: e.pointerId, from: -1, piece: b.dataset.piece, tray: b.dataset.piece, x0: e.clientX, y0: e.clientY,
           moving: false, touch: e.pointerType !== 'mouse', movable: b.dataset.piece !== 'erase' };
});

window.addEventListener('pointermove', e => {
  if (!drag || e.pointerId !== drag.id) return;
  if (!drag.moving) {
    if (!drag.movable || Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) < 6) return;
    drag.moving = true;
    S.selected = null;
    makeGhost(drag.piece);
    renderBoard();
  }
  moveGhost(e.clientX, e.clientY, drag.touch);
  setOver(sqFromPoint(e.clientX, e.clientY));
});

function endDrag(e, cancelled) {
  if (!drag || e.pointerId !== drag.id) return;
  const d = drag;
  drag = null;
  if (ghost) { ghost.remove(); ghost = null; }
  setOver(-1);
  if (cancelled) { renderBoard(); return; }
  if (d.moving) handleDrop(d, sqFromPoint(e.clientX, e.clientY));
  else handleClick(d);
}
window.addEventListener('pointerup', e => endDrag(e, false));
window.addEventListener('pointercancel', e => endDrag(e, true));

function editorPlace(idx, piece) {
  S.draft.pieces[idx] = piece;
  renderBoard();
}

function handleDrop(d, to) {
  if (S.editor) {
    if (d.tray) { if (to >= 0) S.draft.pieces[to] = d.tray; }
    else if (to < 0) S.draft.pieces[d.from] = null;            // dragged off the board = delete
    else if (to !== d.from) { S.draft.pieces[to] = S.draft.pieces[d.from]; S.draft.pieces[d.from] = null; }
    renderBoard();
    return;
  }
  if (d.tray || to < 0 || to === d.from) { renderBoard(); return; } // snap back
  attemptMove(d.from, to, false);
}

function handleClick(d) {
  const idx = d.from;
  if (idx < 0) { // tray click: choose a tool
    S.tool = S.tool === d.tray ? null : d.tray;
    renderTray();
    return;
  }
  if (S.editor) {
    if (S.tool) editorPlace(idx, S.tool === 'erase' ? null : S.tool);
    else renderBoard();
    return;
  }
  if (S.selected !== null && S.selected !== idx) {
    const target = S.pos.pieces[idx];
    const sel = S.pos.pieces[S.selected];
    const sameColor = target && sel && isWhite(target) === isWhite(sel);
    if (!(S.mode === 'free' && sameColor) && attemptMove(S.selected, idx, true)) return;
  }
  S.selected = (d.piece && canMove(d.piece) && S.selected !== idx) ? idx : null;
  renderBoard();
}

function flashSquare(idx) {
  const el = squares.find(s => +s.dataset.idx === idx);
  if (!el) return;
  el.classList.remove('shake'); void el.offsetWidth; el.classList.add('shake');
}

// returns true when the move was accepted / started
function attemptMove(from, to, fromClick) {
  if (S.busy) { renderBoard(); return false; }
  if (S.mode === 'play') {
    const prefix = sqName(from) + sqName(to);
    const cands = S.legal.filter(u => u.startsWith(prefix));
    if (!cands.length) {
      if (!fromClick) { toast('Illegal move – switch to “Free move” to place pieces anywhere.', 'warn', 2200); flashSquare(from); }
      S.selected = null;
      renderBoard();
      return false;
    }
    if (cands[0].length === 5) { S.selected = null; showPromo(from, to, cands); return true; }
    doPlayMove(cands[0]);
    return true;
  }
  freeMove(from, to);
  return true;
}

// ------------------------------------------------------------------ promotion picker
const promoEl = $('#promo');
function showPromo(from, to, cands) {
  const white = isWhite(S.pos.pieces[from]);
  promoEl.innerHTML = '';
  for (const u of cands) {
    const p = u[4];
    const b = document.createElement('button');
    b.setAttribute('aria-label', 'Promote to ' + p);
    b.innerHTML = `<span class="pc ${white ? 'w' : 'b'}">${GLYPH[p]}${TEXT_VS}</span>`;
    b.onclick = ev => { ev.stopPropagation(); hidePromo(); doPlayMove(u); };
    promoEl.appendChild(b);
  }
  promoEl.classList.remove('hidden');
  promoEl.onclick = () => { hidePromo(); renderBoard(); };
  renderBoard();
}
function hidePromo() { promoEl.classList.add('hidden'); promoEl.innerHTML = ''; }

// ------------------------------------------------------------------ position changes
function snapshot() {
  return { fen: toFen(S.pos), moves: S.moves.slice(), base: { ...S.moveBase }, last: S.lastMove };
}
function commit() { S.committed = snapshot(); }
function pushUndo() {
  if (S.committed) S.undo.push(S.committed);
  if (S.undo.length > 300) S.undo.shift();
}
function applyInfo(r) {
  S.pos = parseFen(r.fen);
  S.info = { in_check: r.in_check, terminal: r.terminal, insufficient: r.insufficient };
  S.legal = r.legal || [];
}

// Validate a FEN on the server, then make it the current position.
async function setPosition(fen, o = {}) {
  const r = await api('/api/position', { fen });
  if (!r.ok) { if (!r.network) toast(r.error || 'Invalid position.', 'error', 5000); return false; }
  S.editGen++;
  if (o.push !== false) pushUndo();
  applyInfo(r);
  S.moves = o.moves || [];
  S.moveBase = o.base || { turn: r.turn, full: r.fullmove, fen: r.fen };
  S.lastMove = o.last || null;
  commit();
  afterPositionChange();
  return true;
}

function afterPositionChange() {
  S.selected = null;
  hidePromo();
  renderBoard();
  renderHistory();
  $('#fenInput').value = toFen(S.pos);
  savePrefs();
  scheduleAnalysis();
}

async function doPlayMove(uci) {
  if (S.busy) return;
  S.busy = true;
  const pre = clone(S.pos);                                  // to revert if the server rejects
  const from = sqIdx(uci.slice(0, 2)), to = sqIdx(uci.slice(2, 4));
  // Draw the move right now so the dragged piece lands the instant it is
  // released — no waiting on the round-trip, even while the engine streams.
  S.pos = applyUci(S.pos, uci);
  S.selected = null;
  S.lastMove = [from, to];
  renderBoard();
  try {
    const r = await api('/api/move', { fen: toFen(pre), uci });
    if (!r.ok) {
      if (!r.network) toast(r.error || 'Illegal move.', 'warn');
      S.pos = pre; S.lastMove = null; renderBoard(); return;  // snap back
    }
    S.editGen++;
    pushUndo();
    applyInfo(r);
    S.moves.push({ san: r.san, uci: r.uci, fen: r.fen });
    S.lastMove = [from, to];
    commit();
    afterPositionChange();
  } finally {
    S.busy = false;
    renderBoard();
  }
}

// Free move: any piece to any square. The new position is validated by the
// server; if it is impossible the piece snaps back with an explanation.
async function freeMove(from, to) {
  const pos = clone(S.pos);
  const piece = pos.pieces[from];
  if (!piece) { renderBoard(); return; }
  pos.pieces[to] = piece;
  pos.pieces[from] = null;
  pos.turn = S.turnMode === 'auto' ? (isWhite(piece) ? 'b' : 'w') : S.turnMode;
  pos.ep = '-';
  pos.half = 0;
  if (S.turnMode === 'auto' && !isWhite(piece)) pos.full += 1;

  const gen = ++S.editGen;
  S.pos = pos;                         // optimistic
  S.lastMove = [from, to];
  S.selected = null;
  invalidateAnalysis();                // never show results for the in-between position
  renderBoard();

  const r = await api('/api/position', { fen: toFen(pos) });
  if (gen !== S.editGen) return;       // a newer edit already replaced this one
  if (!r.ok) {
    if (!r.network) toast(r.error || 'Impossible position.', 'error', 4500);
    const c = S.committed;
    S.pos = parseFen(c.fen);
    S.lastMove = c.last;
    flashSquare(from);
    renderBoard();
    scheduleAnalysis(0);
    return;
  }
  pushUndo();
  applyInfo(r);
  S.moves = [];                        // free editing clears the move list
  S.moveBase = { turn: r.turn, full: r.fullmove, fen: r.fen };
  S.lastMove = [from, to];
  commit();
  afterPositionChange();
}

async function undo() {
  const snap = S.undo.pop();
  if (!snap) { toast('Nothing to undo.', 'info', 1500); return; }
  const ok = await setPosition(snap.fen, { push: false, moves: snap.moves, base: snap.base, last: snap.last });
  if (!ok) S.undo.push(snap);
}

// ------------------------------------------------------------------ analysis scheduling
function invalidateAnalysis() {
  S.seq++;
  S.analysis = null;
  S.analysisError = null;
  Arrows.clear();
  queueRender();
}

function scheduleAnalysis(delay = 120) {
  clearTimeout(S.anTimer);
  invalidateAnalysis();
  if (!S.analysisOn || S.editor) { setThinking(false); return; }
  setThinking(true);
  S.anTimer = setTimeout(sendAnalysis, delay);
}

async function sendAnalysis() {
  const seq = S.seq;
  const eng = selectedEngine();
  if (!eng) { setThinking(false); S.analysisError = 'No engine selected.'; queueRender(); return; }
  if (eng.status === 'failed' || eng.status === 'missing') {
    setThinking(false);
    S.analysisError = `${eng.name} is unavailable: ${eng.error || eng.status}`;
    queueRender();
    return;
  }
  const r = await api('/api/analyze', {
    client: S.client, seq, engine: eng.id, fen: toFen(S.pos), multipv: effectiveMpv(), limit: S.limit,
  });
  if (seq !== S.seq) return;
  if (!r.ok) {
    setThinking(false);
    if (!r.network) { toast(r.error || 'Analysis failed.', 'error'); S.analysisError = r.error; queueRender(); }
  }
}

function effectiveMpv() {
  const eng = selectedEngine();
  const max = eng ? eng.multipv_max : 1;
  return Math.max(1, Math.min(S.multipv, max));
}

// ------------------------------------------------------------------ analysis rendering
function queueRender() {
  if (S.renderQueued) return;
  S.renderQueued = true;
  requestAnimationFrame(() => { S.renderQueued = false; renderAnalysis(); });
}

function evalText(l) {
  if (l.mate != null) return (l.mate > 0 ? '' : '-') + 'M' + Math.abs(l.mate);
  if (l.cp == null) return '?';
  const v = l.cp / 100;
  return (v > 0 ? '+' : '') + v.toFixed(2);
}
function evalPct(l) {
  if (l.mate != null) return l.mate > 0 ? 100 : 0;
  if (l.cp == null) return 50;
  return 50 + 50 * (2 / (1 + Math.exp(-l.cp / 400)) - 1);
}

function renderAnalysis() {
  const a = S.analysis;
  const evEl = $('#sumEval'), bestEl = $('#sumBest'), stEl = $('#sumState');
  const linesEl = $('#lines'), statsEl = $('#stats');
  const eng = selectedEngine();
  const term = S.info.terminal;

  if (S.editor) {
    evEl.textContent = '–'; evEl.className = 'sum-eval';
    bestEl.textContent = 'Best: –'; stEl.textContent = 'Editing…';
    linesEl.innerHTML = ''; statsEl.textContent = 'Analysis paused while editing.';
    $('#evalFill').style.height = '50%';
    Arrows.set(new Map());
    return;
  }

  if (term) {
    evEl.textContent = term === 'checkmate' ? '#' : '½'; evEl.className = 'sum-eval';
    bestEl.textContent = term === 'checkmate' ? 'Checkmate' : 'Stalemate';
    stEl.textContent = 'Game over';
    $('#evalFill').style.height = term === 'stalemate' ? '50%' : (S.pos.turn === 'w' ? '0%' : '100%');
    linesEl.innerHTML = '<div class="muted">No legal moves in this position.</div>';
    statsEl.textContent = '–';
    Arrows.set(new Map());
    return;
  }

  const lines = a ? a.lines : [];
  if (lines.length) {
    const top = lines[0];
    evEl.textContent = evalText(top);
    evEl.className = 'sum-eval ' + ((top.mate != null ? top.mate > 0 : (top.cp || 0) >= 0) ? 'pos' : 'neg');
    bestEl.textContent = 'Best: ' + (top.san[0] || '–');
    $('#evalFill').style.height = evalPct(top).toFixed(1) + '%';
  } else {
    evEl.textContent = '…'; evEl.className = 'sum-eval';
    bestEl.textContent = 'Best: –';
    if (!S.thinking) $('#evalFill').style.height = '50%';
  }

  // state line + stats
  if (S.analysisError && !a) stEl.textContent = 'Engine error';
  else if (!S.analysisOn) stEl.textContent = 'Analysis off';
  else if (!eng) stEl.textContent = 'No engine';
  else if (a && a.state === 'done') stEl.textContent = `${eng.name} · finished (depth ${a.stats.depth || '–'})`;
  else if (a) stEl.textContent = `${eng.name} · depth ${a.stats.depth || '–'}${a.stats.seldepth ? '/' + a.stats.seldepth : ''}`;
  else stEl.textContent = eng.status === 'ready' ? `${eng.name} · searching…` : `${eng.name} · ${eng.status}`;
  $('#thinkingText').textContent = a && a.stats.depth ? `Thinking · depth ${a.stats.depth}` : 'Thinking…';

  if (a) {
    const s = a.stats;
    const bits = [];
    if (s.depth) bits.push(`depth ${s.depth}${s.seldepth ? '/' + s.seldepth : ''}`);
    if (s.nodes != null) bits.push(fmtNum(s.nodes) + ' nodes');
    if (s.nps != null) bits.push(fmtNum(s.nps) + ' n/s');
    if (s.time != null) bits.push(s.time.toFixed(1) + ' s');
    if (s.hashfull != null) bits.push(`hash ${(s.hashfull / 10).toFixed(0)}%`);
    if (s.tbhits) bits.push(`tb ${fmtNum(s.tbhits)}`);
    statsEl.textContent = bits.join(' · ') || (a.state === 'thinking' ? 'Waiting for the engine…' : '–');
  } else {
    statsEl.textContent = S.analysisError || (S.analysisOn ? 'Waiting for the engine…' : 'Analysis is off.');
  }

  linesEl.innerHTML = lines.map((l, i) => {
    const pos = l.mate != null ? l.mate > 0 : (l.cp || 0) >= 0;
    const wdl = l.wdl ? `<span class="wdl" title="Win / Draw / Loss (White)">${Math.round(l.wdl[0] / 10)}/${Math.round(l.wdl[1] / 10)}/${Math.round(l.wdl[2] / 10)}</span>` : '';
    return `<div class="line${i === 0 ? ' best' : ''}"><span class="ev ${pos ? 'pos' : 'neg'}${l.bound ? ' bound' : ''}">${esc(evalText(l))}</span>` +
      `<span class="dp">d${l.depth ?? '?'}</span><span class="pv">${esc(l.text)}</span>${wdl}</div>`;
  }).join('') || (S.thinking ? '<div class="muted">Waiting for the first result…</div>' : '');

  // arrows follow the engine's current opinion
  const targets = new Map();
  if (a && lines.length && (a.state === 'thinking' || a.state === 'done') && (S.arrowFilter === 'both' || S.arrowFilter === S.pos.turn)) {
    lines.forEach((l, i) => {
      const u = l.pv[0];
      if (u) targets.set(l.multipv, { from: sqIdx(u.slice(0, 2)), to: sqIdx(u.slice(2, 4)), rank: i });
    });
  }
  Arrows.set(targets);
}

// ------------------------------------------------------------------ arrows (instant — no tween / no slide)
// The arrow is snapped straight to the engine's current best move on every
// update. We deliberately do NOT animate between positions: when the engine
// changes its mind many times per second the arrow should just appear at the
// latest target, never slide from the old one. (Live updates are preserved —
// set() still runs on every analysis frame — only the motion is gone.)
const Arrows = (() => {
  const svg = $('#arrows');
  const NS = 'http://www.w3.org/2000/svg';
  const items = new Map();
  const STYLE = [
    { c: '#22c55e', o: 0.88, w: 0.2 }, { c: '#3b82f6', o: 0.75, w: 0.16 },
    { c: '#f59e0b', o: 0.68, w: 0.14 }, { c: '#a78bfa', o: 0.58, w: 0.12 },
  ];
  const center = idx => { let c = idx & 7, r = idx >> 3; if (S.flipped) { c = 7 - c; r = 7 - r; } return [c + 0.5, r + 0.5]; };
  const KEYS = ['x1', 'y1', 'x2', 'y2', 'op', 'w'];
  const same = (a, b) => KEYS.every(k => Math.abs(a[k] - b[k]) < 1e-6);

  function poly(c) {
    const dx = c.x2 - c.x1, dy = c.y2 - c.y1, len = Math.hypot(dx, dy) || 1e-6;
    const ux = dx / len, uy = dy / len, nx = -uy, ny = ux;
    const head = Math.min(0.4, len * 0.55), hw = c.w * 2.2;
    const sx = c.x1 + ux * 0.16, sy = c.y1 + uy * 0.16;
    const bx = c.x2 - ux * head, by = c.y2 - uy * head;
    const p = [
      [sx + nx * c.w / 2, sy + ny * c.w / 2], [bx + nx * c.w / 2, by + ny * c.w / 2], [bx + nx * hw / 2, by + ny * hw / 2],
      [c.x2 - ux * 0.04, c.y2 - uy * 0.04],
      [bx - nx * hw / 2, by - ny * hw / 2], [bx - nx * c.w / 2, by - ny * c.w / 2], [sx - nx * c.w / 2, sy - ny * c.w / 2],
    ];
    return p.map(q => q[0].toFixed(3) + ',' + q[1].toFixed(3)).join(' ');
  }
  function draw(it) {
    it.el.setAttribute('points', poly(it.cur));
    it.el.setAttribute('fill-opacity', Math.max(0, it.cur.op).toFixed(3));
  }

  return {
    // Snap every arrow straight to its target, instantly. Called on each
    // analysis update, so the arrow tracks the engine live without tweening.
    set(targets) {
      for (const [k, it] of items) {
        if (!targets.has(k)) { it.el.remove(); items.delete(k); }
      }
      for (const [k, t] of targets) {
        const [x1, y1] = center(t.from), [x2, y2] = center(t.to);
        const st = STYLE[Math.min(t.rank, STYLE.length - 1)];
        const goal = { x1, y1, x2, y2, op: st.o, w: st.w };
        let it = items.get(k);
        if (!it) {
          const el = document.createElementNS(NS, 'polygon');
          svg.appendChild(el);
          it = { el, cur: { ...goal } };
          items.set(k, it);
        } else if (same(it.cur, goal)) {
          continue; // already at this exact target — nothing to redraw
        } else {
          it.cur = { ...goal };
        }
        it.el.setAttribute('fill', st.c);
        draw(it);
      }
    },
    clear() {
      for (const it of items.values()) it.el.remove();
      items.clear();
    },
  };
})();

// ------------------------------------------------------------------ engines
const STATUS_TEXT = {
  ready: 'ready', starting: 'starting…', idle: 'waiting', failed: 'failed to start',
  crashed: 'crashed – restarts on next analysis', missing: 'not found',
};

function onEngines() {
  if (!S.engineId || !S.engines.find(e => e.id === S.engineId)) {
    const pref = prefs.engine && S.engines.find(e => e.id === prefs.engine && e.status !== 'missing');
    S.engineId = pref ? pref.id : S.defaultEngine;
  }
  renderEngines();
  const cur = selectedEngine();
  if (cur) {
    const was = S.prevStatus[cur.id];
    if (cur.options_rev !== S.optionsRev || (cur.status === 'ready' && !S.optionsData)) loadOptions();
    if (S.booted && was && was !== 'ready' && cur.status === 'ready') scheduleAnalysis(0);
    if (S.booted && was === 'ready' && (cur.status === 'crashed' || cur.status === 'failed')) {
      setThinking(false);
      S.analysisError = cur.error;
      queueRender();
    }
  }
  S.prevStatus = Object.fromEntries(S.engines.map(e => [e.id, e.status]));
  renderMpv();
}

function renderEngines() {
  const sel = $('#engineSelect');
  sel.innerHTML = S.engines.map(e => {
    const bad = e.status === 'failed' || e.status === 'missing';
    return `<option value="${esc(e.id)}"${bad ? ' disabled' : ''}${e.id === S.engineId ? ' selected' : ''}>${esc(e.name)}${bad ? ' (unavailable)' : e.status !== 'ready' ? ' (' + (STATUS_TEXT[e.status] || e.status) + ')' : ''}</option>`;
  }).join('') || '<option>No engines found</option>';
  const list = $('#engineList');
  list.innerHTML = S.engines.map(e => {
    const sub = [STATUS_TEXT[e.status] || e.status, e.engine_name && e.engine_name !== e.name ? e.engine_name : '', e.author ? 'by ' + e.author : ''].filter(Boolean).join(' · ');
    return `<li class="eng${e.id === S.engineId ? ' active' : ''}" data-id="${esc(e.id)}">` +
      `<span class="st ${esc(e.status)}"></span><div class="main"><div class="nm">${esc(e.name)}</div>` +
      `<div class="sub">${esc(sub)}</div><div class="sub" title="${esc(e.path)}">${esc(e.path)}</div>` +
      (e.error ? `<div class="err">${esc(e.error)}</div>` : '') + `</div>` +
      (e.status !== 'missing' ? `<button class="btn mini" data-restart="${esc(e.id)}">Restart</button>` : '') + `</li>`;
  }).join('');
  const hint = $('#engineHint');
  const cfg = S.config || {};
  if (!S.engines.length) {
    hint.textContent = 'No engines found. Put a UCI engine .exe into the engines folder (' + ((cfg.engine_dirs || [])[0] || 'engines') + ') and press “Reload engines”.';
  } else {
    hint.textContent = 'Drop more .exe files into the engines folder and press “Reload engines” – no restart needed.' + (cfg.config_error ? ' ⚠ ' + cfg.config_error : '');
  }
}

$('#engineList').addEventListener('click', async e => {
  const rb = e.target.closest('[data-restart]');
  if (rb) {
    e.stopPropagation();
    await api(`/api/engines/${encodeURIComponent(rb.dataset.restart)}/restart`, {});
    toast('Restarting engine…', 'info', 1500);
    return;
  }
  const li = e.target.closest('.eng');
  if (li) selectEngine(li.dataset.id);
});
$('#engineSelect').addEventListener('change', e => selectEngine(e.target.value));

function selectEngine(id) {
  const eng = S.engines.find(x => x.id === id);
  if (!eng) return;
  if (eng.status === 'failed' || eng.status === 'missing') {
    toast(`${eng.name} is unavailable: ${eng.error || eng.status}`, 'error', 6000);
    renderEngines();
    return;
  }
  S.engineId = id;
  S.optionsData = null;
  S.optionsRev = -1;
  savePrefs();
  renderEngines();
  renderOptions();
  renderMpv();
  loadOptions();
  scheduleAnalysis(0);
}

$('#btnReload').addEventListener('click', async () => {
  const btn = $('#btnReload');
  btn.disabled = true;
  const r = await api('/api/engines/reload', {});
  btn.disabled = false;
  if (!r.ok) return;
  S.engines = r.engines; S.defaultEngine = r.default; S.config = r.config;
  onEngines();
  const parts = [];
  if (r.added.length) parts.push('added ' + r.added.join(', '));
  if (r.removed.length) parts.push('removed ' + r.removed.join(', '));
  if (r.retried.length) parts.push('retrying ' + r.retried.join(', '));
  toast(parts.length ? 'Engines reloaded: ' + parts.join('; ') : 'Engines reloaded – nothing changed.', 'ok');
});

// ------------------------------------------------------------------ MultiPV control
function renderMpv() {
  const eng = selectedEngine();
  const max = eng ? eng.multipv_max : 1;
  const supported = max > 1;
  $('#mpvField').classList.toggle('hidden', !supported);
  $('#mpvNone').classList.toggle('hidden', supported || !eng);
  if (!supported) return;
  const vals = [];
  for (let i = 1; i <= Math.min(max, 8); i++) vals.push(i);
  for (const v of [10, 12, 16, 20, 24, 32]) if (v <= max) vals.push(v);
  const cur = Math.min(S.multipv, max);
  const sel = $('#mpv');
  sel.innerHTML = vals.map(v => `<option value="${v}"${v === cur ? ' selected' : ''}>${v} ${v === 1 ? 'line' : 'lines'}${v === max ? ' (max)' : ''}</option>`).join('');
}
$('#mpv').addEventListener('change', e => { S.multipv = +e.target.value; savePrefs(); scheduleAnalysis(150); });

// ------------------------------------------------------------------ engine options (built from what the engine reports)
async function loadOptions() {
  const eng = selectedEngine();
  if (!eng) return;
  const id = eng.id;
  const r = await api(`/api/engines/${encodeURIComponent(id)}/options`);
  if (id !== S.engineId) return;
  if (!r.ok) { return; }
  S.optionsData = r;
  S.optionsRev = r.options_rev;
  renderOptions();
}

const PRIORITY = /thread|hash|skill|elo|strength|contempt|overhead|style|personality|syzygy/i;

function optHint(o) {
  const bits = [`type: ${o.type}`];
  if (o.type === 'spin') bits.push(`range ${o.min}…${o.max}`);
  if (o.default !== undefined && o.default !== null && o.type !== 'button') bits.push(`default: ${o.default === '' ? '(empty)' : o.default}`);
  return bits.join(' · ');
}

async function sendOption(o, value) {
  const r = await api(`/api/engines/${encodeURIComponent(S.engineId)}/options`, { name: o.name, value });
  if (!r.ok) {
    if (!r.network) toast(r.error || `Could not set ${o.name}.`, 'error', 5000);
    o._set(o.value);
    return;
  }
  o.value = r.value;
  o._set(r.value);
  if (r.clamped) toast(`${o.name} adjusted to ${r.value} (the engine's limit).`, 'warn');
  scheduleAnalysis(250);
}

function buildOption(o) {
  const row = document.createElement('div');
  row.className = 'opt';
  const label = document.createElement('label');
  label.className = 'opt-label';
  label.textContent = o.name;
  label.title = optHint(o);
  row.appendChild(label);
  let ctl;

  if (o.type === 'spin' && Number.isFinite(o.min) && Number.isFinite(o.max)) {
    const wrap = document.createElement('div');
    wrap.className = 'opt-spin';
    const num = document.createElement('input');
    num.type = 'number'; num.min = o.min; num.max = o.max; num.step = 1; num.inputMode = 'numeric'; num.value = o.value;
    let range = null;
    if (o.max - o.min <= 1000 && o.max > o.min) {
      range = document.createElement('input');
      range.type = 'range'; range.min = o.min; range.max = o.max; range.step = 1; range.value = o.value;
      range.oninput = () => { num.value = range.value; };
      range.onchange = () => sendOption(o, range.value);
      wrap.appendChild(range);
    } else wrap.classList.add('numonly');
    num.onchange = () => {
      let n = Number(num.value);
      if (num.value.trim() === '' || !Number.isFinite(n)) { toast(`${o.name} needs a number.`, 'warn'); num.value = o.value; return; }
      n = Math.min(o.max, Math.max(o.min, Math.round(n)));
      num.value = n; if (range) range.value = n;
      sendOption(o, n);
    };
    wrap.appendChild(num);
    o._set = v => { num.value = v; if (range) range.value = v; };
    ctl = wrap;
  } else if (o.type === 'spin') {
    const num = document.createElement('input');
    num.type = 'number'; num.step = 1; num.value = o.value;
    num.onchange = () => sendOption(o, num.value);
    o._set = v => { num.value = v; };
    ctl = num;
  } else if (o.type === 'check') {
    const cb = document.createElement('input');
    cb.type = 'checkbox'; cb.checked = !!o.value;
    cb.onchange = () => sendOption(o, cb.checked);
    o._set = v => { cb.checked = !!v; };
    ctl = cb;
  } else if (o.type === 'combo') {
    const sel = document.createElement('select');
    sel.innerHTML = (o.var || []).map(v => `<option${v === o.value ? ' selected' : ''}>${esc(v)}</option>`).join('');
    sel.onchange = () => sendOption(o, sel.value);
    o._set = v => { sel.value = v; };
    ctl = sel;
  } else if (o.type === 'string' || o.type === 'file' || o.type === 'path') {
    const t = document.createElement('input');
    t.type = 'text'; t.value = o.value ?? ''; t.spellcheck = false; t.autocomplete = 'off';
    t.onchange = () => sendOption(o, t.value);
    o._set = v => { t.value = v ?? ''; };
    ctl = t;
  } else if (o.type === 'button') {
    row.classList.add('btnrow');
    row.innerHTML = '';
    const b = document.createElement('button');
    b.className = 'btn'; b.textContent = o.name; b.title = 'Engine action';
    b.onclick = async () => {
      const r = await api(`/api/engines/${encodeURIComponent(S.engineId)}/button`, { name: o.name });
      if (!r.ok) { if (!r.network) toast(r.error, 'error'); return; }
      toast(S.analysisOn ? `“${o.name}” sent.` : `“${o.name}” will be sent when analysis runs.`, 'info', 1800);
      scheduleAnalysis(0);
    };
    row.appendChild(b);
    return row;
  } else {
    return null; // unknown option type: never show a broken control
  }
  row.appendChild(ctl);
  return row;
}

function renderOptions() {
  const body = $('#optionsBody');
  const eng = selectedEngine();
  const d = S.optionsData;
  if (!eng) { body.innerHTML = '<span class="muted">No engine selected.</span>'; return; }
  if (!d || !d.options.length) {
    body.innerHTML = '<span class="muted">' + (eng.status === 'ready'
      ? 'This engine reports no configurable options.'
      : (eng.error ? esc(eng.error) : 'Waiting for the engine to start…')) + '</span>';
    return;
  }
  body.innerHTML = '';
  const common = d.options.filter(o => PRIORITY.test(o.name));
  const rest = d.options.filter(o => !PRIORITY.test(o.name));
  const addAll = (arr, parent) => arr.forEach(o => { const r = buildOption(o); if (r) parent.appendChild(r); });
  addAll(common, body);
  if (rest.length) {
    const det = document.createElement('details');
    det.className = 'more';
    if (!common.length) det.open = true;
    det.innerHTML = `<summary>${common.length ? 'More options' : 'Options'} (${rest.length})</summary>`;
    addAll(rest, det);
    body.appendChild(det);
  }
}

$('#btnResetOpts').addEventListener('click', async () => {
  const eng = selectedEngine();
  if (!eng) return;
  const r = await api(`/api/engines/${encodeURIComponent(eng.id)}/options/reset`, {});
  if (!r.ok) return;
  S.optionsData = r;
  renderOptions();
  toast('Options reset to the engine defaults.', 'ok');
  scheduleAnalysis(0);
});

// ------------------------------------------------------------------ controls
function setMode(mode) {
  S.mode = mode;
  document.querySelectorAll('#modeSeg button').forEach(b => b.classList.toggle('active', b.dataset.mode === mode));
  $('#turnField').classList.toggle('hidden', mode !== 'free');
  S.selected = null;
  savePrefs();
  renderBoard();
}
$('#modeSeg').addEventListener('click', e => { const b = e.target.closest('button[data-mode]'); if (b) setMode(b.dataset.mode); });

$('#turnMode').addEventListener('change', async e => {
  S.turnMode = e.target.value;
  savePrefs();
  if (S.turnMode === 'auto' || S.editor) return;
  if (S.pos.turn !== S.turnMode) { // apply immediately to the current position
    const pos = clone(S.pos);
    pos.turn = S.turnMode; pos.ep = '-';
    const ok = await setPosition(toFen(pos), { moves: [], base: null, last: S.lastMove });
    if (!ok) { S.turnMode = 'auto'; $('#turnMode').value = 'auto'; }
  }
});
$('#arrowFilter').addEventListener('change', e => { S.arrowFilter = e.target.value; savePrefs(); queueRender(); });

function syncLimitUi() {
  $('#limitMode').value = S.limit.mode;
  const inp = $('#limitValue');
  inp.classList.toggle('hidden', S.limit.mode === 'infinite');
  inp.step = S.limit.mode === 'time' ? '0.5' : '1';
  inp.min = S.limit.mode === 'time' ? '0.05' : '1';
  inp.value = S.limit.value ?? 5;
}
$('#limitMode').addEventListener('change', e => {
  const m = e.target.value;
  const defaults = { time: 5, depth: 20, nodes: 1000000, infinite: null };
  S.limit = { mode: m, value: defaults[m] };
  syncLimitUi(); savePrefs(); scheduleAnalysis(100);
});
$('#limitValue').addEventListener('change', e => {
  const v = Number(e.target.value);
  if (!Number.isFinite(v) || v <= 0) { toast('Enter a positive number.', 'warn'); syncLimitUi(); return; }
  S.limit.value = v; savePrefs(); scheduleAnalysis(100);
});

function syncAnalysisBtn() {
  const b = $('#btnAnalysis');
  b.textContent = 'Analysis: ' + (S.analysisOn ? 'on' : 'off');
  b.classList.toggle('on', S.analysisOn);
}
$('#btnAnalysis').addEventListener('click', async () => {
  S.analysisOn = !S.analysisOn;
  syncAnalysisBtn(); savePrefs();
  if (S.analysisOn) scheduleAnalysis(0);
  else { clearTimeout(S.anTimer); invalidateAnalysis(); setThinking(false); await api('/api/stop', { client: S.client }); }
});

// toolbar
$('#btnUndo').addEventListener('click', undo);
$('#btnFlip').addEventListener('click', () => { S.flipped = !S.flipped; savePrefs(); buildBoard(); queueRender(); });
$('#btnReset').addEventListener('click', () => { if (S.editor) closeEditor(); setPosition(START_FEN); });
$('#btnBest').addEventListener('click', () => {
  const l = S.analysis && S.analysis.lines[0];
  if (!l || !l.pv[0] || S.editor) { toast('No engine move yet.', 'info', 1500); return; }
  const u = l.pv[0];
  if (S.mode === 'play') doPlayMove(u); else freeMove(sqIdx(u.slice(0, 2)), sqIdx(u.slice(2, 4)));
});

// FEN
$('#btnLoadFen').addEventListener('click', async () => {
  const fen = $('#fenInput').value.trim();
  if (S.editor) closeEditor();
  const ok = await setPosition(fen);
  if (!ok) $('#fenInput').select();
});
$('#fenInput').addEventListener('keydown', e => { if (e.key === 'Enter') $('#btnLoadFen').click(); });
$('#btnCopyFen').addEventListener('click', async () => {
  const fen = toFen(curPos());
  try { await navigator.clipboard.writeText(fen); toast('FEN copied.', 'ok', 1500); return; } catch { /* fall through (http on a phone) */ }
  const inp = $('#fenInput');
  inp.value = fen; inp.focus(); inp.select();
  try { document.execCommand('copy'); toast('FEN copied.', 'ok', 1500); } catch { toast('Press Ctrl+C to copy the selected FEN.', 'info'); }
});

// ------------------------------------------------------------------ move history
function renderHistory() {
  const el = $('#moveList');
  if (!S.moves.length) { el.innerHTML = '<span class="muted">No moves yet.</span>'; return; }
  const b = S.moveBase;
  let html = '<button class="mv" data-i="-1" title="Back to the start of this list">⏮</button>';
  S.moves.forEach((m, i) => {
    const whiteMove = (b.turn === 'w') === (i % 2 === 0);
    const num = b.full + Math.floor((i + (b.turn === 'b' ? 1 : 0)) / 2);
    if (whiteMove) html += `<span class="mn">${num}.</span>`;
    else if (i === 0) html += `<span class="mn">${num}…</span>`;
    html += `<button class="mv${i === S.moves.length - 1 ? ' cur' : ''}" data-i="${i}">${esc(m.san)}</button>`;
  });
  el.innerHTML = html;
  el.scrollTop = el.scrollHeight;
}
$('#moveList').addEventListener('click', e => {
  const b = e.target.closest('button[data-i]');
  if (!b) return;
  const i = +b.dataset.i;
  if (i === S.moves.length - 1) return;
  if (i < 0) { setPosition(S.moveBase.fen, { moves: [], base: S.moveBase }); return; }
  const m = S.moves[i];
  setPosition(m.fen, { moves: S.moves.slice(0, i + 1), base: S.moveBase, last: [sqIdx(m.uci.slice(0, 2)), sqIdx(m.uci.slice(2, 4))] });
});

// ------------------------------------------------------------------ board editor
function renderTray() {
  const tray = $('#tray');
  if (!tray.children.length) {
    const order = ['K', 'Q', 'R', 'B', 'N', 'P'];
    let html = '';
    for (const p of order) html += `<button data-piece="${p}" aria-label="White ${p}"><span class="pc w">${GLYPH[p.toLowerCase()]}${TEXT_VS}</span></button>`;
    html += `<button class="erase" data-piece="erase" aria-label="Eraser">Erase</button>`;
    for (const p of order) html += `<button data-piece="${p.toLowerCase()}" aria-label="Black ${p}"><span class="pc b">${GLYPH[p.toLowerCase()]}${TEXT_VS}</span></button>`;
    tray.innerHTML = html;
  }
  tray.querySelectorAll('button').forEach(b => b.classList.toggle('active', b.dataset.piece === S.tool));
}

function openEditor() {
  S.editor = true;
  S.draft = clone(S.pos);
  S.tool = null;
  S.selected = null;
  clearTimeout(S.anTimer);
  invalidateAnalysis();
  setThinking(false);
  api('/api/stop', { client: S.client });
  $('#editorPanel').classList.remove('hidden');
  document.querySelector(`input[name=edTurn][value=${S.draft.turn}]`).checked = true;
  for (const c of 'KQkq') $('#ed' + c).checked = S.draft.castling.includes(c);
  renderTray();
  renderBoard();
  queueRender();
  $('#editorPanel').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}
function closeEditor() {
  S.editor = false;
  S.draft = null;
  S.tool = null;
  $('#editorPanel').classList.add('hidden');
  renderBoard();
  scheduleAnalysis(0);
}
$('#btnEditor').addEventListener('click', () => (S.editor ? closeEditor() : openEditor()));
$('#edCancel').addEventListener('click', closeEditor);
$('#edClear').addEventListener('click', () => { S.draft.pieces.fill(null); renderBoard(); });
$('#edStart').addEventListener('click', () => { S.draft = parseFen(START_FEN); syncEditorFields(); renderBoard(); });
function syncEditorFields() {
  document.querySelector(`input[name=edTurn][value=${S.draft.turn}]`).checked = true;
  for (const c of 'KQkq') $('#ed' + c).checked = S.draft.castling.includes(c);
}
$('#edApply').addEventListener('click', async () => {
  const d = S.draft;
  d.turn = document.querySelector('input[name=edTurn]:checked').value;
  d.castling = ['K', 'Q', 'k', 'q'].filter(c => $('#ed' + c).checked).join('') || '-';
  d.ep = '-'; d.half = 0;
  const fen = toFen(d);
  const check = await api('/api/position', { fen });
  if (!check.ok) { if (!check.network) toast(check.error, 'error', 6000); return; } // stay in the editor
  S.editor = false; S.draft = null; S.tool = null;
  $('#editorPanel').classList.add('hidden');
  await setPosition(fen);
});

// ------------------------------------------------------------------ init
function applyPrefsToUi() {
  $('#turnMode').value = S.turnMode;
  $('#arrowFilter').value = S.arrowFilter;
  syncLimitUi();
  syncAnalysisBtn();
  setMode(S.mode);
}

async function init() {
  applyPrefsToUi();
  buildBoard();
  renderHistory();
  connect();
  const r = await api('/api/engines');
  if (r.ok) { S.engines = r.engines; S.defaultEngine = r.default; S.config = r.config; onEngines(); }
  let fen = prefs.fen || START_FEN;
  let ok = await setPosition(fen, { push: false });
  if (!ok && fen !== START_FEN) ok = await setPosition(START_FEN, { push: false });
  S.booted = true;
  if (!r.ok) setTimeout(async () => { const x = await api('/api/engines'); if (x.ok) { S.engines = x.engines; onEngines(); } }, 2000);
}
init();
})();

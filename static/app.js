// Reader interface. Every interaction is one of the tool calls that the models
// use too; the viewport image comes rendered from the server.

const $ = id => document.getElementById(id);
const img = $('vp-img');

let config, cases = [], session = null, study = null, view = null, marks = [], mode = 'scroll';

// Who is reading, from the address: /?reader=NAME. It goes into the logs and the results.
const reader = new URLSearchParams(location.search).get('reader') || '';
const casesUrl = `/api/cases?reader=${encodeURIComponent(reader)}`;

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
  });
  const data = await r.json();
  if (!r.ok) {
    // Sessions live in the server's memory, so a restart ends them.
    throw new Error(data.detail === 'unknown session'
      ? 'The server was restarted. Please reload the page.' : data.detail || r.statusText);
  }
  return data;
}

async function tool(name, args = {}, show = true) {
  const result = await api(`/api/sessions/${session.session_id}/${name}`, args);
  if (result.image && show) img.src = result.image;
  if (result.marks) marks = result.marks;
  if (result.slice) view = result;       // the result describes the open series
  if (result.marks || result.slice) renderView();
  return result;
}

// For the log only: something the reader did on the page that is not a tool call.
function note(event, args) {
  if (!session || session.submitted) return;
  const id = session.session_id;
  serial(() => api(`/api/sessions/${id}/event/${event}`, args));
}

// All calls run one after the other, in the order the reader made them.
let chain = Promise.resolve();
function serial(fn) {
  chain = chain.then(fn).then(() => { $('error').textContent = ''; },
                              e => { $('error').textContent = e.message; });
  return chain;
}

// Mouse input arrives faster than the server answers: add it up and send one call per round trip.
// For zoom, b is the point that should stay in place, as [x, y] fractions of the viewport.
const pending = {scroll: 0, zoom: 1, at: [0.5, 0.5], pan: [0, 0]};
function queue(kind, a, b = 0) {
  if (!session || session.submitted || !view) return;
  if (kind === 'scroll') pending.scroll += a;
  else if (kind === 'zoom') { pending.zoom *= a; pending.at = b; }
  else { pending.pan[0] += a; pending.pan[1] += b; }
  serial(async () => {
    if (pending.scroll) {
      const delta = pending.scroll; pending.scroll = 0;
      await tool('scroll', {delta});
    }
    if (pending.zoom !== 1) {
      const factor = pending.zoom, at = pending.at, before = view.zoom;
      pending.zoom = 1;
      // The zoom tool zooms around the viewport centre. A pan right after it
      // puts the point under the mouse back in place; only that image is shown.
      const r = await tool('zoom', {factor}, false);
      const grown = r.zoom / before - 1;
      pending.pan[0] += (at[0] - 0.5) * grown;
      pending.pan[1] += (at[1] - 0.5) * grown;
      if (!pending.pan[0] && !pending.pan[1]) img.src = r.image;
    }
    if (pending.pan[0] || pending.pan[1]) {
      const [dx, dy] = pending.pan; pending.pan = [0, 0];
      await tool('pan', {dx, dy});
    }
  });
}

// ----------------------------------------------------------- viewport size

// The viewport fills the centre of the window. The server renders at exactly
// its size in screen pixels (at most 2048 on the long side), so nothing is
// rescaled in the browser.
let sentSize = '';
async function fitViewport() {
  const el = $('viewport');
  const k = Math.min(window.devicePixelRatio || 1, 2048 / Math.max(el.clientWidth, el.clientHeight, 1));
  const width = Math.round(el.clientWidth * k), height = Math.round(el.clientHeight * k);
  if (width < 64 || height < 64 || `${width}x${height}` === sentSize) return;
  sentSize = `${width}x${height}`;
  await tool('resize_viewport', {width, height});
}

let resizeTimer;
new ResizeObserver(() => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    if (session && !session.submitted) serial(fitViewport);
  }, 150);
}).observe($('viewport'));

// ---------------------------------------------------------------- case list

function card(top, mid, low, onClick) {
  const b = document.createElement('button');
  b.className = 'card';
  for (const [cls, text] of [['top', top], ['mid', mid], ['low', low]]) {
    const s = document.createElement('span');
    s.className = cls;
    s.textContent = text;
    b.append(s);
  }
  b.onclick = onClick;
  return b;
}

async function showList() {
  cases = await api(casesUrl);
  $('reader').textContent = reader ? `Reader: ${reader}` : '';
  $('case-count').textContent = `(${cases.length})`;
  $('case-list').replaceChildren(...cases.map(c => {
    const el = card(c.case_id, c.modality || '', c.submitted ? 'Submitted' : `${c.series} series`,
                    () => serial(() => openCase(c.case_id)));
    el.classList.toggle('done', c.submitted);
    return el;
  }));
  if (!cases.length) $('case-list').textContent = 'No cases found in the cases folder.';
  $('list-view').hidden = false;
  $('case-view').hidden = true;
  $('infobar').classList.add('idle');
  $('tab-list').classList.add('active');
  $('tab-case').classList.remove('active');
}

function showCase() {
  $('list-view').hidden = true;
  $('case-view').hidden = false;
  $('infobar').classList.remove('idle');
  $('tab-list').classList.remove('active');
  $('tab-case').classList.add('active');
}

// --------------------------------------------------------------------- case

// edit: start a new reading from the one this reader submitted. at: the series and image to open at.
async function openCase(caseId, {edit = false, at = null} = {}) {
  session = await api('/api/sessions', {case_id: caseId, reader, edit});
  // A case this reader has submitted comes back with that reading: session.review.
  // It can be looked at, with its arrows and bookmarks, but not changed.
  const review = session.review;
  document.querySelector('button.mode[data-mode=mark]').disabled = !!review;
  if (review && mode === 'mark') setMode('scroll');
  await api(`/api/sessions/${session.session_id}/event/select_tool`, {tool: mode});   // the tool that is active from the start
  view = null;
  const draft = session.draft;                     // editing: the reading to start from
  marks = (review || draft || {marks: []}).marks;
  sentSize = '';
  img.removeAttribute('src');
  study = await tool('get_study_info');

  $('tab-case').textContent = session.case_id;
  $('tab-case').hidden = false;
  $('info-case').textContent = session.case_id;
  $('info-age').textContent = session.age ?? '';
  $('info-sex').textContent = session.sex ?? '';
  $('info-modality').textContent = session.modality ?? '';

  const info = Object.entries(session.info || {});
  $('info').replaceChildren(...info.map(([title, text]) => {
    const p = document.createElement('p');
    p.append(`${title}:`, document.createElement('br'), text);
    return p;
  }));
  if (!info.length) $('info').textContent = 'No further information.';

  $('diagnosis-text').value = draft ? draft.diagnosis : '';
  $('btn-submit').disabled = !$('diagnosis-text').value.trim();
  $('diagnosis').hidden = !!review;
  $('submitted').hidden = !review;
  if (review) showSubmitted(review);

  renderView();
  showCase();
  await fitViewport();
  await tool('open_series', {series: at ? at.series : 1});
  if (at && at.slice !== view.slice) await tool('scroll', {delta: at.slice - view.slice});
}

const WINDOW_NAMES = {default: 'Default', soft: 'Soft tissue', lung: 'Lung', bone: 'Bone'};
const windowName = w => WINDOW_NAMES[w] || w;

// Series list, and the text on and under the image. This is page text, not part of the image.
function renderView() {
  const count = study.series.length;
  $('series-count').textContent = `(${count})`;
  $('series-list').replaceChildren(...study.series.map(s => {
    const el = card(`Series ${s.series}`, s.description, `${s.slices} image${s.slices === 1 ? '' : 's'}`,
                    () => openSeries(s.series));
    const selected = !!view && view.series === s.series;
    el.classList.toggle('selected', selected);
    el.setAttribute('aria-current', selected);
    return el;
  }));
  const zoom = view ? `Zoom ${Math.round(view.zoom * 100)}%` : '';
  $('position').textContent = view ? `${view.slice} / ${view.slices}` : '';
  const windows = view ? view.windows : [];        // more than one for a series that comes in several windows
  $('overlay-left').textContent = view
    ? `${view.description}\nSeries ${view.series}/${count}\nImage ${view.slice}/${view.slices}`
      + (windows.length > 1 ? `\nWindow: ${windowName(view.window)}` : '') : '';
  $('windows').hidden = windows.length < 2;
  $('windows').replaceChildren(...(windows.length < 2 ? [] : ['Window:', ...windows.map(w => {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = windowName(w);
    b.classList.toggle('active', w === view.window);
    b.setAttribute('aria-pressed', w === view.window);
    b.onclick = () => session && !session.submitted && serial(() => tool('set_window', {window: w}));
    return b;
  })]));
  $('overlay-right').textContent = zoom;
  img.alt = view ? `${view.description}, image ${view.slice} of ${view.slices}, ${zoom}` : 'Viewport';

  // A remove button behind the tail of each arrow on this image, past its number.
  const box = $('viewport').getBoundingClientRect();
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
  const arrows = view && !session.submitted && !session.review ? view.arrows : [];
  $('arrow-buttons').replaceChildren(...arrows.map(a => {
    const dx = (a.tail_x - a.x) * box.width, dy = (a.tail_y - a.y) * box.height;
    const length = Math.hypot(dx, dy) || 1;
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'arrow-remove';
    b.textContent = '\u00d7';
    b.title = `Remove arrow ${a.mark}`;
    b.setAttribute('aria-label', `Remove arrow ${a.mark}`);
    b.style.left = `${a.tail_x * box.width + dx / length * 2.6 * rem}px`;
    b.style.top = `${a.tail_y * box.height + dy / length * 2.6 * rem}px`;
    b.onmousedown = e => e.stopPropagation();       // not the start of a new arrow
    b.onclick = () => serial(() => tool('remove_mark', {mark: a.mark}));
    return b;
  }));
  renderMarks();
}

// Bookmarks: one pin for each arrow, as in the PACS. A click goes to its series and image.
// The arrows themselves are drawn into the image by the server.
const PIN = '<svg viewBox="0 0 16 16" aria-hidden="true"><path fill-rule="evenodd" d="M8 .8a5.2 5.2 0 0 0-5.2 5.2c0 '
  + '3.7 5.2 9.2 5.2 9.2s5.2-5.5 5.2-9.2A5.2 5.2 0 0 0 8 .8zm0 7.4a2.2 2.2 0 1 1 0-4.4 2.2 2.2 0 0 1 0 4.4z"/></svg>';

function goToMark(m) {
  return serial(async () => {
    if (view.series !== m.series) await tool('open_series', {series: m.series});
    if (view.slice !== m.slice) await tool('scroll', {delta: m.slice - view.slice});
  });
}

function renderMarks() {
  const done = !!session && !!session.submitted;
  $('marks').replaceChildren(...marks.map(m => {
    const li = document.createElement('li');
    const here = !!view && view.series === m.series && view.slice === m.slice;
    const where = `Arrow ${m.mark}: series ${m.series}, image ${m.slice}`;
    const pin = document.createElement('button');
    pin.type = 'button';
    pin.className = 'pin';
    pin.innerHTML = PIN;
    pin.append(String(m.mark));
    pin.classList.toggle('here', here);
    pin.setAttribute('aria-current', here);
    pin.setAttribute('aria-label', `${where}. Go to this image`);
    pin.title = `${where}. Click to go to this image`;
    pin.disabled = done;
    pin.onclick = () => goToMark(m);
    li.append(pin);
    if (!done && !session.review) {
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'pin-remove';
      remove.textContent = '\u00d7';
      remove.title = `Remove arrow ${m.mark}`;
      remove.setAttribute('aria-label', `Remove arrow ${m.mark}`);
      remove.onclick = () => serial(() => tool('remove_mark', {mark: m.mark}));
      li.append(remove);
    }
    return li;
  }));
  if (!marks.length) {
    const li = document.createElement('li');
    li.className = 'none';
    li.textContent = 'None. Mark a finding with the arrow tool; it appears here.';
    $('marks').append(li);
  }
}

function openSeries(n) {
  if (!session || session.submitted || n < 1 || n > study.series.length) return;
  serial(() => tool('open_series', {series: n}));
}

// ----------------------------------------------------------------- controls

$('tab-list').onclick = () => serial(showList);
$('tab-case').onclick = showCase;
$('btn-prev').onclick = () => view && openSeries(view.series - 1);
$('btn-next').onclick = () => view && openSeries(view.series + 1);
$('btn-reset').onclick = () => session && !session.submitted && serial(() => tool('reset_view'));

function setMode(name) {
  mode = name;
  $('viewport').dataset.mode = mode;               // sets the mouse cursor
  document.querySelectorAll('button.mode').forEach(x => {
    x.classList.toggle('active', x.dataset.mode === mode);
    x.setAttribute('aria-pressed', x.dataset.mode === mode);
  });
}
for (const b of document.querySelectorAll('button.mode')) {
  b.onclick = () => {
    setMode(b.dataset.mode);
    note('select_tool', {tool: mode});
  };
}

// Mouse position as [x, y] fractions of the viewport.
function pointer(e) {
  const box = img.getBoundingClientRect();
  const clamp = v => Math.min(Math.max(v, 0), 1);
  return [clamp((e.clientX - box.left) / box.width), clamp((e.clientY - box.top) / box.height)];
}

// Wheel scrolls the slices. With the zoom tool, or with Ctrl held (also a
// touchpad pinch), it zooms at the mouse position instead.
$('viewport').addEventListener('wheel', e => {
  e.preventDefault();
  if (e.ctrlKey || mode === 'zoom') {
    const delta = e.deltaMode === 0 ? Math.max(-100, Math.min(100, e.deltaY)) : 100 * Math.sign(e.deltaY);
    queue('zoom', Math.exp(-delta / 400), pointer(e));
  } else {
    queue('scroll', Math.sign(e.deltaY));
  }
}, {passive: false});

let drag = null;
$('viewport').addEventListener('mousedown', e => {
  if (e.button !== 0) return;
  drag = {x: e.clientX, y: e.clientY, rest: 0, at: pointer(e), moved: 0};
  e.preventDefault();
});
window.addEventListener('mouseup', e => {
  // A click without dragging, with the zoom tool: one step in.
  if (drag && mode === 'zoom' && drag.moved < 4) queue('zoom', 1.5, drag.at);
  // Arrow tool: the tip is where the mouse is released. A drag gives the tail,
  // a click gives a standard arrow.
  if (drag && mode === 'mark' && session && !session.submitted && !session.review && view) {
    const [x, y] = pointer(e), [tail_x, tail_y] = drag.at;
    const args = drag.moved < 4 ? {x, y} : {x, y, tail_x, tail_y};
    serial(() => tool('mark_finding', args));
  }
  $('arrow-preview').hidden = true;
  drag = null;
});
window.addEventListener('mousemove', e => {
  if (!drag) return;
  const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
  drag.x = e.clientX; drag.y = e.clientY;
  drag.moved += Math.abs(dx) + Math.abs(dy);
  if (mode === 'scroll') {
    drag.rest += dy;
    const steps = Math.trunc(drag.rest / 10);      // one slice per 10 px
    if (steps) { drag.rest -= steps * 10; queue('scroll', steps); }
  } else if (mode === 'zoom') {
    queue('zoom', Math.exp(dy / 150), drag.at);    // drag down zooms in, at the point where the drag began
  } else if (mode === 'mark') {
    const box = img.getBoundingClientRect(), [x, y] = pointer(e);     // dashed line while dragging
    const line = $('arrow-line');
    line.setAttribute('x1', drag.at[0] * box.width); line.setAttribute('y1', drag.at[1] * box.height);
    line.setAttribute('x2', x * box.width); line.setAttribute('y2', y * box.height);
    $('arrow-preview').hidden = false;
  } else {
    const box = img.getBoundingClientRect();       // the image follows the mouse
    queue('pan', -dx / box.width, -dy / box.height);
  }
});

window.addEventListener('keydown', e => {
  if (e.target.tagName === 'TEXTAREA' || (e.target.tagName === 'INPUT' && e.target.type === 'text')) return;
  if (e.key === 'ArrowDown') { e.preventDefault(); queue('scroll', 1); }
  if (e.key === 'ArrowUp') { e.preventDefault(); queue('scroll', -1); }
});

// ---------------------------------------------------------------- diagnosis

// The diagnosis is free text. It can be submitted as soon as there is some.
$('diagnosis-text').addEventListener('input', () => {
  $('btn-submit').disabled = !$('diagnosis-text').value.trim();
});

$('diagnosis').addEventListener('submit', e => {
  e.preventDefault();
  const diagnosis = $('diagnosis-text').value.trim();
  if (!diagnosis || !confirm('Submit the diagnosis? This ends the case.')) return;
  serial(async () => {
    const r = await tool('submit_diagnosis', {diagnosis});
    session.submitted = true;
    renderView();
    showSubmitted(r);
    $('diagnosis').hidden = true;
    $('submitted').hidden = false;
  });
});

// The submitted reading: just made (r.submitted is true), or from an earlier visit (the time it was submitted).
function showSubmitted(r) {
  const when = typeof r.submitted === 'string' ? new Date(r.submitted) : null;
  $('submitted-time').textContent = when
    ? when.toLocaleString([], {dateStyle: 'medium', timeStyle: 'short'}) : '';
  $('submitted-diagnosis').textContent = r.diagnosis;
  $('submitted-marks').textContent = `${r.marks.length} marked finding${r.marks.length === 1 ? '' : 's'}`;
}

// A submitted diagnosis is changed only on request: this starts a new reading of the
// case from the submitted one, at the image that is open.
$('btn-edit').onclick = () => serial(() =>
  openCase(session.case_id, {edit: true, at: view && {series: view.series, slice: view.slice}}));

$('btn-next-case').onclick = () => serial(async () => {
  cases = await api(casesUrl);
  const next = cases.find(c => !c.submitted);
  if (next) await openCase(next.case_id);
  else await showList();
});

// -------------------------------------------------------------------- start

serial(async () => {
  config = await api('/api/config');
  await showList();
});

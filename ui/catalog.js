'use strict';
/* Bootable utilities (Rufus-style): FreeDOS, Memtest86+, GParted Live, SystemRescue, ...
   Each is downloaded from its publisher and checked against the publisher's own checksum
   (dw_catalog.py). Several can be queued at once (Download selected / all, Update all):
   downloads to this computer run up to three at a time, downloads onto a Ventoy drive one
   at a time. A newer version replaces the old one once it has been checked. */

const CAT = { list: null, purpose: 'write', onReady: null, timer: null, looking: {}, drive: null, onDone: null, sel: new Set(), seenDone: new Set() };

/* purpose: 'write' | 'ventoy'; onReady(path) is called with a checked file already downloaded.
   opts.drive: a mounted Ventoy data partition to download straight onto;
   opts.onDone(): called when a download onto it has finished. */
async function openCatalog(purpose, onReady, opts = {}) {
  CAT.purpose = purpose; CAT.onReady = onReady;
  CAT.drive = opts.drive || null; CAT.onDone = opts.onDone || null; CAT.sel = new Set();
  $('#catTitle').textContent = CAT.drive ? 'Bootable utilities on the Ventoy drive' : 'Download bootable utilities';
  $('#catBody').innerHTML = '<p class="hint">Loading…</p>';
  openDlg('#dlgCatalog');
  await catLoad();
  CAT.seenDone = new Set((CAT.list?.state?.jobs || []).filter(j => j.phase === 'done').map(j => j.key + j.queued));
  catRender();
  // look up every entry's newest version (in parallel; each from its own publisher)
  catEntries().filter(e => !e.latest).forEach(async e => {
    CAT.looking[e.id] = true;
    const r = await api('/api/catalog/lookup', { id: e.id });
    CAT.looking[e.id] = false;
    e.latest = r;
    if ($('#dlgCatalog').open) catRender();
  });
  if (CAT.list?.state?.running) catWatch();
}

async function catLoad() {
  const r = await api('/api/catalog' + (CAT.drive ? '?drive=' + encodeURIComponent(CAT.drive) : ''));
  if (r.error) { $('#catBody').innerHTML = `<div class="error">${esc(r.error)}</div>`; return; }
  const keep = Object.fromEntries((CAT.list?.entries || []).map(e => [e.id, e.latest]));
  CAT.list = r;
  r.entries.forEach(e => { if (!e.latest && keep[e.id]) e.latest = keep[e.id]; });
}

const catEntries = () => (CAT.list?.entries || []).filter(e => e.use.includes(CAT.drive ? 'ventoy' : CAT.purpose));
const catJob = e => (CAT.list?.state?.jobs || []).find(j => j.key === e.id + (CAT.drive ? '@drive' : ''));
const catActive = j => j && !['done', 'error'].includes(j.phase);

/* the copy that matters here (on the drive, or on this computer) and whether it is the newest */
function catHave(e) { return CAT.drive ? e.onDrive : e.have; }
function catCurrent(e) {
  const h = catHave(e), lt = e.latest;
  if (!h || !lt?.version) return !!h && !lt?.version;
  if (h.unknown) return false;                    // e.g. netboot.xyz.iso: same name in every release
  if (h.version) return h.version === lt.version;
  return String(h.file || '').toLowerCase() === String(lt.name || '').toLowerCase();
}
/* what one click would do for an entry: 'get' | 'update' | null */
function catNeed(e) {
  if (!e.latest?.version || catActive(catJob(e))) return null;
  if (!catHave(e)) return 'get';
  return catCurrent(e) ? null : 'update';
}

function catProgress(j) {
  if (j.phase === 'queued') return `<span class="hint">Waiting${CAT.drive ? ' (one at a time onto the drive)' : ''}…</span>`;
  const pct = j.size ? Math.round(100 * j.done / j.size) : null;
  const msg = { checksum: 'Fetching the checksum…', download: `${j.drive ? 'To the drive · ' : ''}${fmtBytes(j.done)}${j.size ? ' of ' + fmtBytes(j.size) : ''}`,
    flush: 'Finishing writing to the drive…', unpack: j.drive ? 'Unpacking onto the drive…' : 'Unpacking…' }[j.phase] || esc(j.phase);
  return `<div class="progress" style="min-width:220px"><div class="bar" style="width:${pct ?? 20}%"></div><span class="msg">${msg}</span></div>`;
}

function catRender() {
  const L = CAT.list; if (!L) return;
  const ents = catEntries();
  const need = ents.map(e => [e, catNeed(e)]);
  const nUpd = need.filter(([, n]) => n === 'update').length;
  const nAll = need.filter(([, n]) => n).length;
  for (const id of [...CAT.sel]) if (!need.some(([e, n]) => e.id === id && n)) CAT.sel.delete(id);
  const jobs = (L.state?.jobs || []).filter(j => !!j.drive === !!CAT.drive);
  const running = jobs.filter(catActive).length;

  const rows = need.map(([e, n]) => {
    const lt = e.latest, have = catHave(e), j = catJob(e);
    let ver = CAT.looking[e.id] ? '<span class="soft">looking up…</span>' : lt?.error ? `<span class="warn-text">${esc(lt.error)}</span>` : lt?.version ? `newest <b>${esc(lt.version)}</b>` : '';
    if (have) ver += ` · ${CAT.drive ? 'on the drive' : 'on this computer'}: ${have.version ? esc(have.version) : '<span class="soft">version not known</span>'}` +
      (catCurrent(e) ? ' <span class="good-text">✓ up to date</span>' : have.unknown && lt?.version ? ' · <span class="soft">can be replaced with the newest</span>' : lt?.version ? ' <span class="warn-text">· update available</span>' : '');
    if (CAT.drive && !have && e.have) ver += ` · on this computer: ${esc(e.have.version)}`;
    let action = '';
    if (catActive(j)) action = catProgress(j) + `<button class="btn small" data-catcancel="${esc(j.key)}">Cancel</button>`;
    else {
      if (n) action += `<button class="btn small primary" data-catone="${esc(e.id)}" title="${CAT.drive ? 'Downloads from the publisher straight onto the Ventoy drive and checks it there' : 'Downloads from the publisher and checks it'}">${n === 'update' ? (have?.unknown ? 'Replace with' : 'Update to') : 'Download'} ${esc(lt.version)}${CAT.drive ? (n === 'update' ? ' on the drive' : ' to the drive') : ''}</button>`;
      if (!CAT.drive && e.have) action += `<button class="btn small ${n ? '' : 'primary'}" data-catuse="${esc(e.id)}">Use ${esc(e.have.version)}</button>`;
      if (CAT.drive && !have && e.have) action += `<button class="btn small" data-catuse="${esc(e.id)}" title="Copies the copy already downloaded to this computer">Copy ${esc(e.have.version)} from this computer</button>`;
    }
    let msg = '';
    if (j?.phase === 'done' && !catActive(j)) msg = `<div class="note" style="margin-top:6px">${j.replaces || j.oldVersion ? `Updated${j.oldVersion ? ' from ' + esc(j.oldVersion) : ''} to ${esc(j.version)}` : `${esc(j.version)} downloaded`}${j.drive ? ' onto the drive' : ''} and checked (${esc((j.algo || '').toUpperCase())}): <code>${esc(baseName(j.path))}</code></div>`;
    if (j?.phase === 'error') msg = `<div class="error" style="margin-top:6px">${esc(j.error)}</div>`;
    return `<div class="cat-row"><label class="cat-chk"><input type="checkbox" data-catsel="${esc(e.id)}" ${n ? '' : 'disabled'} ${CAT.sel.has(e.id) ? 'checked' : ''}></label>
      <div class="cat-main"><b>${esc(e.name)}</b> <span class="soft">· ${esc(e.licence)} · <a href="${esc(e.home)}" target="_blank" rel="noopener">${esc(e.home.replace(/^https?:\/\//, '').replace(/\/$/, ''))}</a></span>
        <div class="hint">${esc(e.blurb)}</div><div class="hint">${ver}</div>${msg}</div>
      <div class="cat-act">${action}</div></div>`;
  }).join('');

  const bar = `<div class="cat-bar">
      <button class="btn small primary" id="catSel" ${CAT.sel.size ? '' : 'disabled'}>Download selected${CAT.sel.size ? ` (${CAT.sel.size})` : ''}</button>
      <button class="btn small" id="catAll" ${nAll ? '' : 'disabled'}>Download all${nAll ? ` (${nAll})` : ''}</button>
      <button class="btn small" id="catUpd" ${nUpd ? '' : 'disabled'}>Update all${nUpd ? ` (${nUpd})` : ''}</button>
      <span class="grow"></span>
      ${running ? `<span class="hint">${running} in the queue</span><button class="btn small" id="catCancelAll">Cancel all</button>` : ''}
    </div>`;
  $('#catBody').innerHTML = `<p class="hint">Downloaded from each publisher's own site and checked against the checksum the publisher publishes; a download that cannot be checked is not used. ` +
    (CAT.drive ? `Downloads go straight onto the Ventoy drive (<code>${esc(CAT.drive)}</code>), one at a time so each file stays in one piece; a utility shows up in Ventoy's menu once it has been checked, and an update replaces the old version only then.`
               : `Files go to <code>${esc(L.dir)}</code>, up to three at a time; an update replaces the version downloaded before.`) + `</p>${bar}${rows}`;
  $('#catNote').textContent = '';

  const go = async ids => {
    if (!ids.length) return;
    const r = await api('/api/catalog/fetch', CAT.drive ? { ids, drive: CAT.drive } : { ids });
    if (r.error) { toast(r.error, 6000); return; }
    const refused = Object.entries(r.refused || {});
    if (refused.length) toast(refused.map(([id, m]) => m).join(' · '), 7000);
    CAT.sel.clear();
    CAT.list.state = r; catRender(); catWatch();
  };
  $$('[data-catsel]').forEach(c => c.addEventListener('change', () => { c.checked ? CAT.sel.add(c.dataset.catsel) : CAT.sel.delete(c.dataset.catsel); catRender(); }));
  $$('[data-catone]').forEach(b => b.addEventListener('click', () => go([b.dataset.catone])));
  $('#catSel')?.addEventListener('click', () => go([...CAT.sel]));
  $('#catAll')?.addEventListener('click', () => go(need.filter(([, n]) => n).map(([e]) => e.id)));
  $('#catUpd')?.addEventListener('click', () => go(need.filter(([, n]) => n === 'update').map(([e]) => e.id)));
  $$('[data-catcancel]').forEach(b => b.addEventListener('click', async () => { CAT.list.state = await api('/api/catalog/cancel', { key: b.dataset.catcancel }); catRender(); }));
  $('#catCancelAll')?.addEventListener('click', async () => { CAT.list.state = await api('/api/catalog/cancel', {}); catRender(); });
  $$('[data-catuse]').forEach(b => b.addEventListener('click', () => {
    const e = CAT.list.entries.find(x => x.id === b.dataset.catuse);
    closeDlg('#dlgCatalog');
    CAT.onReady && CAT.onReady(e.have.path, e);
  }));
}

function catWatch() {
  clearInterval(CAT.timer);
  CAT.timer = setInterval(async () => {
    const s = await api('/api/catalog/state'); if (s.error) return;
    CAT.list.state = s;
    // a download finished: re-read what is on this computer / the drive
    const fresh = (s.jobs || []).filter(j => j.phase === 'done' && !CAT.seenDone.has(j.key + j.queued));
    if (fresh.length) {
      fresh.forEach(j => CAT.seenDone.add(j.key + j.queued));
      const st = CAT.list.state; await catLoad(); CAT.list.state = st;
      if (fresh.some(j => j.drive) && CAT.onDone) CAT.onDone();
    }
    if (!s.running) clearInterval(CAT.timer);
    if ($('#dlgCatalog').open) catRender();
  }, 500);
}

function baseName(p) { return String(p || '').split(/[\\/]/).pop(); }

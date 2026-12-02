'use strict';
/* Bootable utilities (Rufus-style): FreeDOS, Memtest86+, GParted Live, SystemRescue, ...
   Each is downloaded from its publisher and checked against the publisher's own checksum
   (dw_catalog.py). Several can be queued at once (Download selected / all, Update all):
   downloads to this computer run up to three at a time, downloads onto a Ventoy drive one
   at a time. A newer version replaces the old one once it has been checked. */

const CAT = { filter: { group: 'all', state: 'all', q: '' }, list: null, purpose: 'write', onReady: null, timer: null, looking: {}, drive: null, onDone: null, sel: new Set(), seenDone: new Set() };

/* purpose: 'write' | 'ventoy'; onReady(path) is called with a checked file already downloaded.
   opts.drive: a mounted Ventoy data partition to download straight onto;
   opts.onDone(): called when a download onto it has finished. */
async function openCatalog(purpose, onReady, opts = {}) {
  CAT.purpose = purpose; CAT.onReady = onReady;
  CAT.drive = opts.drive || null; CAT.onDone = opts.onDone || null; CAT.sel = new Set();
  $('#catTitle').textContent = CAT.drive ? 'Utilities and operating systems on the Ventoy drive' : 'Download utilities and operating systems';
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
  if (e.vendor || e.manual || !e.latest?.version || catActive(catJob(e))) return null;
  if (!catHave(e)) return 'get';
  return catCurrent(e) ? null : 'update';
}

function catProgress(j) {
  if (j.phase === 'queued') return `<span class="hint">Waiting${CAT.drive ? ' (one at a time onto the drive)' : ''}…</span>`;
  const pct = j.size ? Math.round(100 * j.done / j.size) : null;
  const msg = { checksum: 'Fetching the checksum…', download: `${j.drive ? 'To the drive · ' : ''}${fmtBytes(j.done)}${j.size ? ' of ' + fmtBytes(j.size) : ''}`,
    flush: 'Finishing writing to the drive…', unpack: j.drive ? 'Unpacking onto the drive…' : 'Unpacking…',
    hash: `Checking against the publisher's SHA-256 · ${fmtBytes(j.done)}${j.size ? ' of ' + fmtBytes(j.size) : ''}` }[j.phase] || esc(j.phase);
  return `<div class="progress" style="min-width:220px"><div class="bar" style="width:${pct ?? 20}%"></div><span class="msg">${msg}</span></div>`;
}

function catRender() {
  const L = CAT.list; if (!L) return;
  const ents = catEntries();
  const need = ents.map(e => [e, catNeed(e)]);
  const F = CAT.filter, q = F.q.trim().toLowerCase();
  const collapsed = new Set(S.settings?.catCollapsed || []);
  // filters: type (section), status, text; Download all / Update all act on what is shown
  const vis = need.filter(([e, n]) => (F.group === 'all' || catGroupOf(e) === F.group)
    && (F.state === 'all' || (F.state === 'updates' ? n === 'update' : !catHave(e)))
    && (!q || `${e.name} ${e.blurb} ${e.id}`.toLowerCase().includes(q)));
  const nUpd = vis.filter(([, n]) => n === 'update').length;
  const nAll = vis.filter(([, n]) => n).length;
  // a tick box selects an item to download, or (on a drive) one that is there, to delete it
  const selectable = (e, n) => !!n || (CAT.drive && !!catHave(e) && !catActive(catJob(e)));
  for (const id of [...CAT.sel]) if (!vis.some(([e, n]) => e.id === id && selectable(e, n))) CAT.sel.delete(id);
  const selDl = vis.filter(([e, n]) => CAT.sel.has(e.id) && n).map(([e]) => e.id);
  const selDel = CAT.drive ? vis.filter(([e]) => CAT.sel.has(e.id) && catHave(e)).map(([e]) => e) : [];
  const jobs = (L.state?.jobs || []).filter(j => !!j.drive === !!CAT.drive);
  const running = jobs.filter(catActive).length;

  const groupOf = catGroupOf;
  vis.sort((a, b) => CAT_ORDER.indexOf(groupOf(a[0])) - CAT_ORDER.indexOf(groupOf(b[0])));
  let lastGroup = null;
  const rows = vis.map(([e, n]) => {
    const g = groupOf(e);
    let head = '';
    if (g !== lastGroup) {
      const inG = vis.filter(([x]) => groupOf(x) === g), upd = inG.filter(([, m]) => m === 'update').length;
      head = `<h4 class="cat-group ${collapsed.has(g) ? 'shut' : ''}" data-catfold="${g}" title="Click to ${collapsed.has(g) ? 'expand' : 'collapse'}">` +
        `<span class="fold">${collapsed.has(g) ? '▸' : '▾'}</span>${CAT_GROUPS[g]} <span class="soft">(${inG.length}${upd ? ` · ${upd} update${upd > 1 ? 's' : ''}` : ''})</span></h4>`;
    }
    lastGroup = g;
    if (collapsed.has(g)) return head;
    const lt = e.latest, have = catHave(e), j = catJob(e);
    let ver = CAT.looking[e.id] ? '<span class="soft">looking up…</span>' : lt?.error ? `<span class="warn-text">${esc(lt.error)}</span>` : lt?.version ? `newest <b>${esc(lt.version)}</b>` : '';
    if (e.vendor) ver = have ? (CAT.drive ? 'on the drive' : 'added') : '';
    else if (have) ver += ` · ${CAT.drive ? 'on the drive' : 'on this computer'}: ${have.version ? esc(have.version) : '<span class="soft">version not known</span>'}` +
      (catCurrent(e) ? ' <span class="good-text">✓ up to date</span>' : have.unknown && lt?.version ? ' · <span class="soft">can be replaced with the newest</span>' : lt?.version ? ' <span class="warn-text">· update available</span>' : '');
    if (CAT.drive && !have && e.have) ver += ` · on this computer: ${esc(e.have.version)}`;
    const lock = have && !e.vendor ? ` <button type="button" class="lockbtn ${have.keep ? 'on' : 'off'}" data-catkeep="${esc(e.id)}" aria-pressed="${!!have.keep}" title="${have.keep ? `Locked: this ${CAT.drive ? 'file on the drive' : 'download'} is kept when its update is downloaded. Click to unlock.` : `Unlocked: an update replaces this ${CAT.drive ? 'file on the drive' : 'download'}. Click to lock (keep) it.`}">${lockIcon(have.keep ? 'closed' : 'open')}</button>` : '';
    let action = '';
    if (catActive(j)) action = catProgress(j) + `<button class="btn small" data-catcancel="${esc(j.key)}">Cancel</button>`;
    else if (e.vendor) {
      action += `<a class="btn small" href="${esc(e.home)}" target="_blank" rel="noopener">Vendor's site ↗</a>`;
      action += `<button class="btn small primary" data-catmade="${esc(e.id)}" title="Pick the rescue ISO you made with the vendor's app">${CAT.drive ? 'Add the ISO you made…' : 'Use the ISO you made…'}</button>`;
    } else if (e.manual) {
      action += `<a class="btn small" href="${esc(lt?.page || e.home)}" target="_blank" rel="noopener" title="Download the ISO there, then check it here">Microsoft's download page ↗</a>`;
      action += `<button class="btn small primary" data-catcheck="${esc(e.id)}" title="Pick the ISO you downloaded: DiskWorks checks it against the SHA-256 values on Microsoft's page${CAT.drive ? ' and copies it onto the drive' : ''}">Check a downloaded ISO…</button>`;
    } else {
      // version and size beside the button; the buttons themselves all read Download / Update
      if (n) action += `<span class="cat-meta" title="${lt.size ? 'Download size' : 'The publisher does not say the size before the download'}">${esc(lt.version)} · ${lt.size ? fmtBytes(lt.size) : '<span class="soft">size ?</span>'}</span>` +
        `<button class="btn small primary catbtn" data-catone="${esc(e.id)}" title="${n === 'update' ? (have?.unknown ? 'Replace' : 'Update') + ` with ${esc(lt.version)}` : `Download ${esc(lt.version)}`}${CAT.drive ? ' straight onto the Ventoy drive (checked there)' : ' (checked against the publisher\'s checksum)'}">${n === 'update' ? 'Update' : 'Download'}</button>`;
      if (!CAT.drive && e.have) action += `<button class="btn small ${n ? '' : 'primary'}" data-catuse="${esc(e.id)}">Use ${esc(e.have.version)}</button>`;
      if (CAT.drive && !have && e.have) action += `<button class="btn small" data-catuse="${esc(e.id)}" title="Copies the copy already downloaded to this computer">Copy ${esc(e.have.version)} from this computer</button>`;
    }
    let msg = '';
    if (j?.phase === 'done' && !catActive(j) && j.matched) msg = `<div class="note" style="margin-top:6px">✓ Matches the SHA-256 the publisher lists for “${esc(j.matched)}”${j.drive ? `; copied onto the drive: <code>${esc(baseName(j.path))}</code>` : ''}.</div>`;
    else if (j?.phase === 'done' && !catActive(j)) msg = `<div class="note" style="margin-top:6px">${j.replaces || j.oldVersion ? `Updated${j.oldVersion ? ' from ' + esc(j.oldVersion) : ''} to ${esc(j.version)}` : `${esc(j.version)} downloaded`}${j.drive ? ' onto the drive' : ''} and checked (${esc((j.algo || '').toUpperCase())}): <code>${esc(baseName(j.path))}</code></div>`;
    if (j?.phase === 'error') msg = `<div class="error" style="margin-top:6px">${esc(j.error)}</div>`;
    if (j?.note) msg += `<div class="warn" style="margin-top:6px">${esc(j.note)}</div>`;
    if (e.manual && have && !catCurrent(e) && lt?.version && !catActive(j)) msg += `<div class="hint">A newer ${esc(e.name)} (${esc(lt.version)}) is out: download it from Microsoft's page and check it here; it then replaces the old one, unless that one is locked.</div>`;
    return head + `<div class="cat-row"><label class="cat-chk"><input type="checkbox" data-catsel="${esc(e.id)}" ${selectable(e, n) ? '' : 'disabled'} ${CAT.sel.has(e.id) ? 'checked' : ''}
        title="${n && CAT.drive && have ? 'Select to update it, or to delete it from the drive' : n ? 'Select to download it with Download selected' : CAT.drive && have ? 'Select to delete it from the drive' : 'Nothing to download'}"></label>
      <div class="cat-main"><b>${esc(e.name)}</b>${lock} <span class="soft">· ${esc(e.licence)} · <a href="${esc(e.home)}" target="_blank" rel="noopener">${esc(e.home.replace(/^https?:\/\//, '').replace(/\/$/, ''))}</a></span>
        <div class="hint">${esc(e.blurb)}</div><div class="hint">${ver}</div>${msg}</div>
      <div class="cat-act">${action}</div></div>`;
  }).join('');

  const chip = (kind, val, label, count) => `<button class="chip ${F[kind] === val ? 'on' : ''}" data-catf="${kind}:${val}">${label}${count != null ? ` <span>${count}</span>` : ''}</button>`;
  const present = CAT_ORDER.filter(g => need.some(([e]) => groupOf(e) === g));
  const filters = `<div class="cat-filters">
      ${chip('group', 'all', 'All', need.length)}${present.map(g => chip('group', g, CAT_GROUPS[g], need.filter(([e]) => groupOf(e) === g).length)).join('')}
      <span class="sep"></span>
      ${chip('state', 'all', 'Any')}${chip('state', 'updates', 'Updates available', need.filter(([, n]) => n === 'update').length)}${chip('state', 'missing', CAT.drive ? 'Not on the drive' : 'Not downloaded')}
      <input type="search" id="catQ" placeholder="Search…" value="${esc(F.q)}" spellcheck="false">
      ${collapsed.size ? `<a href="#" id="catExpand">expand all</a>` : `<a href="#" id="catCollapse">collapse all</a>`}
    </div>`;
  const bar = `<div class="cat-bar">${filters}
      <button class="btn small primary" id="catSel" ${selDl.length ? '' : 'disabled'}>Download selected${selDl.length ? ` (${selDl.length})` : ''}</button>
      ${CAT.drive ? `<button class="btn small danger" id="catDel" ${selDel.length ? '' : 'disabled'} title="Delete the ticked items' files from the Ventoy drive">Delete from drive${selDel.length ? ` (${selDel.length})` : ''}</button>` : ''}
      <button class="btn small" id="catAll" ${nAll ? '' : 'disabled'}>Download all${nAll ? ` (${nAll})` : ''}</button>
      <button class="btn small" id="catUpd" ${nUpd ? '' : 'disabled'}>Update all${nUpd ? ` (${nUpd})` : ''}</button>
      <span class="grow"></span>
      ${running ? `<span class="hint">${running} in the queue</span><button class="btn small" id="catCancelAll">Cancel all</button>` : ''}
    </div>`;
  const empty = vis.length ? '' : `<p class="hint" style="margin-top:14px">Nothing matches these filters.</p>`;
  $('#catBody').innerHTML = catSpace(L.space) + `<p class="hint">Downloaded from each publisher's own site and checked against the checksum the publisher publishes; a download that cannot be checked is not used. ` +
    (CAT.drive ? `Downloads go straight onto the Ventoy drive (<code>${esc(CAT.drive)}</code>), one at a time so each file stays in one piece; a file shows up in Ventoy's menu once it has been checked, and an update replaces the old version only then — unless you lock it (the lock beside its name).`
               : `Files go to <code>${esc(L.dir)}</code>, up to three at a time; an update replaces the version downloaded before, unless you lock it (the lock beside its name).`) + `</p>${bar}${rows}${empty}`;
  $('#catNote').textContent = '';

  const go = async ids => {
    if (!ids.length) return;
    const r = await api('/api/catalog/fetch', Object.assign({ ids }, CAT.drive ? { drive: CAT.drive } : {}));
    if (r.error) { toast(r.error, 6000); return; }
    const refused = Object.entries(r.refused || {});
    if (refused.length) toast(refused.map(([id, m]) => m).join(' · '), 7000);
    CAT.sel.clear();
    CAT.list.state = r; catRender(); catWatch();
  };
  $$('[data-catf]').forEach(b => b.addEventListener('click', () => { const [k, v] = b.dataset.catf.split(':'); CAT.filter[k] = v; catRender(); }));
  $('#catQ')?.addEventListener('input', ev => {
    CAT.filter.q = ev.target.value; const pos = ev.target.selectionStart;
    catRender(); const qn = $('#catQ'); if (qn) { qn.focus(); qn.setSelectionRange(pos, pos); }
  });
  const saveFold = set => { S.settings.catCollapsed = [...set]; api('/api/settings', { patch: { catCollapsed: [...set] } }); catRender(); };
  $$('[data-catfold]').forEach(h => h.addEventListener('click', () => { const c = new Set(S.settings?.catCollapsed || []); c.has(h.dataset.catfold) ? c.delete(h.dataset.catfold) : c.add(h.dataset.catfold); saveFold(c); }));
  $('#catCollapse')?.addEventListener('click', ev => { ev.preventDefault(); saveFold(new Set(CAT_ORDER)); });
  $('#catExpand')?.addEventListener('click', ev => { ev.preventDefault(); saveFold(new Set()); });
  $$('[data-catsel]').forEach(c => c.addEventListener('change', () => { c.checked ? CAT.sel.add(c.dataset.catsel) : CAT.sel.delete(c.dataset.catsel); catRender(); }));
  $$('[data-catone]').forEach(b => b.addEventListener('click', () => go([b.dataset.catone])));
  $$('[data-catkeep]').forEach(c => c.addEventListener('click', async () => {
    const e = CAT.list.entries.find(x => x.id === c.dataset.catkeep), h = catHave(e), keep = !h.keep;
    const r = await api('/api/catalog/keep', CAT.drive ? { drive: CAT.drive, rel: h.rel, keep } : { id: e.id, keep });
    if (r.error) { toast(r.error, 5000); return; }
    h.keep = keep; catRender();
  }));
  $$('[data-catmade]').forEach(b => b.addEventListener('click', async () => {
    const pk = await api('/api/image/pick', { kind: 'open' });
    if (pk.error) { toast(pk.error, 4000); return; }
    const path = pk.manual ? prompt('Full path of the ISO you made:') : pk.path;
    if (!path) return;
    closeDlg('#dlgCatalog');
    CAT.onReady && CAT.onReady(path, CAT.list.entries.find(x => x.id === b.dataset.catmade));
  }));
  $$('[data-catcheck]').forEach(b => b.addEventListener('click', async () => {
    const pk = await api('/api/image/pick', { kind: 'open' });
    if (pk.error) { toast(pk.error, 4000); return; }
    const path = pk.manual ? prompt('Full path of the ISO you downloaded:') : pk.path;
    if (!path) return;
    const r = await api('/api/catalog/check', Object.assign({ id: b.dataset.catcheck, path }, CAT.drive ? { drive: CAT.drive } : {}));
    if (r.error) { toast(r.error, 6000); return; }
    CAT.list.state = r; catRender(); catWatch();
  }));
  $('#catSel')?.addEventListener('click', () => go(selDl));
  $('#catDel')?.addEventListener('click', async () => {
    const files = selDel.map(e => catHave(e).rel);
    if (!confirm(`Delete ${files.length === 1 ? 'this file' : `these ${files.length} files`} from the Ventoy drive?\n\n${files.join('\n')}\n\nThis cannot be undone (a lock does not protect against deleting).`)) return;
    const r = await api('/api/ventoy/isos/remove', { mount: CAT.drive, rels: files });
    if (r.error) { toast(r.error, 6000); return; }
    const failed = Object.entries(r.failed || {});
    toast(failed.length ? `Not deleted: ${failed.map(([f, m]) => `${f} (${m})`).join('; ')}` : `Deleted ${r.removed.length} file${r.removed.length === 1 ? '' : 's'} from the drive`, failed.length ? 7000 : 3000);
    selDel.forEach(e => { if (r.removed.includes(catHave(e).rel)) CAT.sel.delete(e.id); });   // what is left ticked stays ticked
    await catLoad(); catRender();
    CAT.onDone && CAT.onDone();
  });
  $('#catAll')?.addEventListener('click', () => go(vis.filter(([, n]) => n).map(([e]) => e.id)));
  $('#catUpd')?.addEventListener('click', () => go(vis.filter(([, n]) => n === 'update').map(([e]) => e.id)));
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
    if (s.space) { CAT.list.space = s.space; const box = $('#catSpace'); if (box) box.outerHTML = catSpace(s.space); }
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

const CAT_GROUPS = { tools: 'Bootable utilities', os: 'Operating systems', gaming: 'Gaming' };
const CAT_ORDER = Object.keys(CAT_GROUPS);
function catGroupOf(e) { return CAT_GROUPS[e.group] ? e.group : 'tools'; }

/* used / free / total of the drive the list is for, with a bar (amber from 85 %, red from 95 %) */
function catSpace(sp) {
  if (!sp || !sp.total) return '';
  const pct = 100 * sp.used / sp.total;
  const cls = pct >= 95 ? 'bad' : pct >= 85 ? 'warn' : '';
  return `<div class="cat-space" id="catSpace">
    <div class="row"><b>${sp.drive ? 'Ventoy drive' : 'This computer'}</b> <span class="soft">${esc(sp.path)}</span><span class="grow"></span>
      <span><b>${fmtBytes(sp.used)}</b> used · <b>${fmtBytes(sp.free)}</b> free · ${fmtBytes(sp.total)} total</span></div>
    <div class="spacebar ${cls}"><div style="width:${pct.toFixed(1)}%"></div></div></div>`;
}

function baseName(p) { return String(p || '').split(/[\\/]/).pop(); }

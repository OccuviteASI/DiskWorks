'use strict';
/* Bootable utilities (Rufus-style): FreeDOS, Memtest86+, GParted Live, SystemRescue, ...
   Each is downloaded from its publisher and checked against the publisher's own checksum
   (dw_catalog.py), then handed back: written to a drive (Write mode) or copied onto a
   Ventoy drive. */

const CAT = { list: null, purpose: 'write', onReady: null, timer: null, looking: {}, drive: null, onDrive: [], onDone: null };

/* purpose: 'write' | 'ventoy'; onReady(path) is called with a checked file already downloaded.
   opts.drive: a mounted Ventoy data partition to download straight onto; opts.onDrive: the
   file names already on it; opts.onDone(): called when a download onto it has finished. */
async function openCatalog(purpose, onReady, opts = {}) {
  CAT.purpose = purpose; CAT.onReady = onReady;
  CAT.drive = opts.drive || null; CAT.onDrive = (opts.onDrive || []).map(n => n.toLowerCase()); CAT.onDone = opts.onDone || null;
  $('#catTitle').textContent = purpose === 'ventoy' ? 'Add a bootable utility to the Ventoy drive' : 'Download a bootable utility';
  $('#catBody').innerHTML = '<p class="hint">Loading…</p>';
  openDlg('#dlgCatalog');
  await catLoad();
  catRender();
  // look up every entry's newest version (in parallel; each from its own publisher)
  CAT.list.entries.filter(e => e.use.includes(purpose) && !e.latest).forEach(async e => {
    CAT.looking[e.id] = true;
    const r = await api('/api/catalog/lookup', { id: e.id });
    CAT.looking[e.id] = false;
    e.latest = r;
    if ($('#dlgCatalog').open) catRender();
  });
  if (CAT.list.state?.running) catWatch();
}

async function catLoad() {
  const r = await api('/api/catalog');
  if (r.error) { $('#catBody').innerHTML = `<div class="error">${esc(r.error)}</div>`; return; }
  const keep = Object.fromEntries((CAT.list?.entries || []).map(e => [e.id, e.latest]));
  CAT.list = r;
  r.entries.forEach(e => { if (!e.latest && keep[e.id]) e.latest = keep[e.id]; });
}

function catRender() {
  const L = CAT.list; if (!L) return;
  const st = L.state || {};
  const rows = L.entries.filter(e => e.use.includes(CAT.purpose)).map(e => {
    const lt = e.latest, have = e.have;
    const busy = st.running && st.id === e.id;
    let ver = CAT.looking[e.id] ? '<span class="soft">looking up…</span>' : lt?.error ? `<span class="warn-text">${esc(lt.error)}</span>` : lt?.version ? `newest <b>${esc(lt.version)}</b>` : '';
    let action = '';
    const current = have && (!lt?.version || have.version === lt.version);
    const onStick = CAT.drive && lt?.name && CAT.onDrive.includes(stickName(lt.name));
    if (busy) {
      const pct = st.size ? Math.round(100 * st.done / st.size) : null;
      action = `<div class="progress" style="min-width:220px"><div class="bar" style="width:${pct ?? 20}%"></div><span class="msg">${{ checksum: 'Fetching the checksum…', download: `${st.drive ? 'To the drive · ' : ''}${fmtBytes(st.done)}${st.size ? ' of ' + fmtBytes(st.size) : ''}`, flush: 'Finishing writing to the drive…', unpack: st.drive ? 'Unpacking onto the drive…' : 'Unpacking…' }[st.phase] || esc(st.phase)}</span></div>
        <button class="btn small" id="catCancel">Cancel</button>`;
    } else if (CAT.drive) {
      if (onStick) action = '<span class="hint">✓ on the drive</span>';
      else {
        if (lt?.version) action += `<button class="btn small primary" data-catdrive="${esc(e.id)}" ${st.running ? 'disabled' : ''} title="Downloads from the publisher straight onto the Ventoy drive and checks it there">Download ${esc(lt.version)} to the drive</button> `;
        if (have) action += `<button class="btn small" data-catuse="${esc(e.id)}" title="Copies the copy already downloaded to this computer">Copy ${esc(have.version)} from this computer</button>`;
      }
    } else {
      if (have) action += `<button class="btn small primary" data-catuse="${esc(e.id)}">${CAT.purpose === 'ventoy' ? 'Copy to drive' : 'Use'} ${esc(have.version)}</button> `;
      if (!current && lt?.version) action += `<button class="btn small ${have ? '' : 'primary'}" data-catget="${esc(e.id)}" ${st.running ? 'disabled' : ''}>Download ${esc(lt.version)}</button>`;
    }
    const ok = st.id === e.id && st.phase === 'done' && st.drive ? `<div class="note" style="margin-top:6px">On the drive and checked (${esc((st.algo || '').toUpperCase())}): <code>${esc(baseName(st.path))}</code></div>` : '';
    const err = st.id === e.id && st.phase === 'error' ? `<div class="error" style="margin-top:6px">${esc(st.error)}</div>` : '';
    return `<div class="cat-row"><div class="cat-main"><b>${esc(e.name)}</b> <span class="soft">· ${esc(e.licence)} · <a href="${esc(e.home)}" target="_blank" rel="noopener">${esc(e.home.replace(/^https?:\/\//, '').replace(/\/$/, ''))}</a></span>
        <div class="hint">${esc(e.blurb)}</div><div class="hint">${ver}${have ? ` · downloaded ${esc(have.version)}, ${esc(have.algo.toUpperCase())} checked` : ''}</div>${ok}${err}</div>
      <div class="cat-act">${action}</div></div>`;
  }).join('');
  $('#catBody').innerHTML = `<p class="hint">Downloaded from each publisher's own site and checked against the checksum the publisher publishes; a download that cannot be checked is not used. ${CAT.drive ? `<b>Download to the drive</b> writes it straight onto the Ventoy drive (<code>${esc(CAT.drive)}</code>); it shows up in Ventoy's menu once it has been checked.` : `Files go to <code>${esc(L.dir)}</code>.`}</p>${rows}`;
  $('#catNote').textContent = '';
  $$('[data-catget]').forEach(b => b.addEventListener('click', async () => {
    const r = await api('/api/catalog/fetch', { id: b.dataset.catget });
    if (r.error) { toast(r.error, 6000); return; }
    CAT.list.state = r; catRender(); catWatch();
  }));
  $$('[data-catdrive]').forEach(b => b.addEventListener('click', async () => {
    const r = await api('/api/catalog/fetch', { id: b.dataset.catdrive, drive: CAT.drive });
    if (r.error) { toast(r.error, 6000); return; }
    CAT.list.state = r; catRender(); catWatch();
  }));
  $$('[data-catuse]').forEach(b => b.addEventListener('click', () => {
    const e = CAT.list.entries.find(x => x.id === b.dataset.catuse);
    closeDlg('#dlgCatalog');
    CAT.onReady && CAT.onReady(e.have.path, e);
  }));
  $('#catCancel')?.addEventListener('click', () => api('/api/catalog/cancel', {}));
}

function catWatch() {
  clearInterval(CAT.timer);
  CAT.timer = setInterval(async () => {
    const s = await api('/api/catalog/state'); if (s.error) return;
    CAT.list.state = s;
    if (!s.running) {
      clearInterval(CAT.timer); await catLoad();
      if (s.drive && s.phase === 'done') { CAT.onDrive.push(baseName(s.path).toLowerCase()); CAT.onDrive.push(stickName(s.file)); CAT.onDone && CAT.onDone(); }
    }
    if ($('#dlgCatalog').open) catRender();
  }, 500);
}

/* file name as it ends up on the stick (a .zip is unpacked), lower case */
function stickName(n) { return String(n || '').replace(/[.]zip$/i, '').toLowerCase(); }
function baseName(p) { return String(p || '').split(/[\\/]/).pop(); }

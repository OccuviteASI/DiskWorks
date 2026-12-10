'use strict';
/* Image tab, "Multiboot USB (Ventoy)" mode: install Ventoy on a drive, update the Ventoy on
   it (the ISOs stay), and manage the ISOs on its data partition. Ventoy's boot files come
   from github.com/ventoy/Ventoy, downloaded on request and checked against the release's
   sha256.txt (dw_ventoy.py). */

const VT = { selFiles: new Set(), ident: {}, newest: {}, updTimer: null, upd: {}, status: null, checked: false, probe: {}, probing: null, isos: null, isosFor: null, style: 'mbr', copyTimer: null, dlTimer: null };

const vtLatest = () => VT.status?.latest?.version || null;
const vtReady = () => (VT.status?.cached || []).slice(-1)[0] || null;      // newest downloaded
const vtCmp = (a, b) => { const x = String(a || '0').split('.').map(Number), y = String(b || '0').split('.').map(Number);
  for (let i = 0; i < Math.max(x.length, y.length); i++) { const d = (x[i] || 0) - (y[i] || 0); if (d) return d; } return 0; };

async function vtLoadStatus() {
  const r = await api('/api/ventoy/status');
  if (!r.error) VT.status = r;
  if (!VT.checked && !r.error) {          // ask GitHub once per session, when the mode is first opened
    VT.checked = true;
    const c = await api('/api/ventoy/check', {});
    if (!c.error) VT.status = c;
  }
}

/* Reads go to the elevated helper, which does one job at a time: queue them, so swapping
   sticks while one is being read does not come back as "busy". */
let vtQueue = Promise.resolve();
function vtProbe(t, force) {
  const run = () => vtProbeNow(t, force);
  vtQueue = vtQueue.then(run, run);
  return vtQueue;
}
async function vtProbeNow(t, force) {
  const key = vtKey(t);
  if (!t || S.status?.helper?.state !== 'ready') return;
  if (VT.probe[key] && !force) return;
  VT.probing = key;
  const r = await api('/api/ventoy/probe', { disk: t.id });
  VT.probing = null;
  if (r.busy || /busy/i.test(r.error || '')) return;     // a job started meanwhile: read again later
  VT.probe[key] = r.error ? { error: r.error } : r;
  VT.isos = null; VT.isosFor = null;
}

/* What was read from a drive is kept per physical drive and layout: a disk id (Windows' disk
   number, /dev/sdb) is reused by the next stick plugged into the same slot, and installing or
   wiping changes the partitions, so either way the drive is read again. */
function vtKey(t) {
  return t ? [t.id, t.serial || '', t.model || '', t.size, (t.partitions || []).map(p => `${p.start}:${p.size}:${p.fs || ''}`).join(',')].join('|') : '';
}

function vtDataPart(t) { return t ? t.partitions.find(p => p.number === 1) : null; }

async function vtLoadIsos(t) {
  const p = vtDataPart(t);
  if (!p?.mount) { VT.isos = null; VT.isosFor = null; return; }
  const r = await api('/api/ventoy/isos?mount=' + encodeURIComponent(p.mount));
  VT.isos = r.error ? { error: r.error } : r; VT.isosFor = vtKey(t);
  const present = new Set((VT.isos.files || []).map(f => f.rel));
  for (const rel of [...VT.selFiles]) if (!present.has(rel)) VT.selFiles.delete(rel);
  // what each file is (record on the stick, file name or ISO label) and the newest release of it
  const id = await api('/api/catalog/identify?drive=' + encodeURIComponent(p.mount));
  VT.ident = Object.fromEntries((id.files || []).map(f => [f.rel, f]));
  const ids = [...new Set((id.files || []).filter(f => f.id && !VT.newest[f.id]).map(f => f.id))];
  ids.forEach(async eid => {
    VT.newest[eid] = { looking: true };
    VT.newest[eid] = await api('/api/catalog/lookup', { id: eid, cached: true });
    if (IM.mode === 'ventoy' && VT.isosFor === vtKey(t)) vtPaintIsos(t);
  });
}

/* the ISO list in sections, like the downloads list: utilities, operating systems, gaming, and
   files DiskWorks does not recognise; a section can be collapsed (remembered in the settings) */
const VT_GROUPS = { tools: 'Bootable utilities', os: 'Operating systems', gaming: 'Gaming', other: 'Not recognised' };
function vtGroupOf(f) { const g = VT.ident[f.rel]?.id ? (VT.ident[f.rel].group || 'tools') : 'other'; return VT_GROUPS[g] ? g : 'tools'; }
/* [[group, null] heading, [group, file], ...] in section order; a collapsed section keeps only its heading */
function vtGroupedFiles(files) {
  const shut = new Set(S.settings?.vtCollapsed || []), out = [];
  for (const g of Object.keys(VT_GROUPS)) {
    const inG = files.filter(f => vtGroupOf(f) === g);
    if (!inG.length) continue;
    out.push([g, null]);
    if (!shut.has(g)) inG.forEach(f => out.push([g, f]));
  }
  return out;
}
function vtGroupRow(g, files) {
  const shut = new Set(S.settings?.vtCollapsed || []).has(g);
  const inG = files.filter(f => vtGroupOf(f) === g);
  const upd = new Set(Object.values(vtUpdatable())).size ? inG.filter(f => Object.values(vtUpdatable()).includes(f)).length : 0;
  const size = inG.reduce((a, f) => a + f.size, 0);
  return `<tr class="grp ${shut ? 'shut' : ''}" data-vtfold="${g}" title="Click to ${shut ? 'expand' : 'collapse'}"><td colspan="5"><span class="fold">${shut ? '▸' : '▾'}</span>${VT_GROUPS[g]} <span class="soft">(${inG.length} · ${fmtBytes(size)}${upd ? ` · ${upd} update${upd > 1 ? 's' : ''}` : ''})</span></td></tr>`;
}

function vtPaintIsos(t) {
  if (IM.mode !== 'ventoy') return;
  const box = $('#vtIsos'), drv = $('#vtDrive');
  if (drv) { const open = drv.querySelector('details')?.open; drv.innerHTML = vtDriveCard(t); if (open) drv.querySelector('details').open = true; }
  if (box) box.innerHTML = vtIsoCard(t);
  wireVentoy(t);
}

/* the "Update all ISOs" row of the drive card */
function vtUpdAllRow(t) {
  const p = vtDataPart(t);
  let btn, hint;
  if (!p?.mount) { btn = 'disabled'; hint = 'Open the Ventoy partition (below) to check its ISOs.'; }
  else if (VT.isosFor !== vtKey(t) || !VT.isos?.files) { btn = 'disabled'; hint = 'Reading the ISOs…'; }
  else {
    const n = Object.keys(vtUpdatable()).length;
    const looking = Object.values(VT.newest).some(x => x?.looking);
    const busy = Object.values(VT.upd || {}).some(j => !['done', 'error'].includes(j.phase));
    if (busy) { btn = 'disabled'; hint = 'Updating ISOs…'; }
    else if (n) { btn = ''; hint = `${n} ISO${n > 1 ? 's have' : ' has'} a newer release; each is downloaded from its publisher, checked, then replaces the old one (unless it is locked).`; }
    else { btn = 'disabled'; hint = looking ? 'Checking the publishers for newer releases…' : (VT.isos.files.length ? 'Every ISO DiskWorks recognises is the newest release.' : 'No ISOs on the drive yet.'); }
    return `<div class="row wrap" style="margin-top:8px"><button class="btn" id="vtUpdAllTop" ${btn}>Update all ISOs${n ? ` (${n})` : ''}</button><span class="hint">${esc(hint)}</span></div>`;
  }
  return `<div class="row wrap" style="margin-top:8px"><button class="btn" id="vtUpdAllTop" ${btn}>Update all ISOs</button><span class="hint">${esc(hint)}</span></div>`;
}

/* one file's status: is the newest release of what it is on the stick? */
function vtFileState(f) {
  const it = VT.ident[f.rel];
  if (!it?.id) return { known: false, it };
  const lt = VT.newest[it.id] || {};
  if (lt.looking) return { known: true, it, looking: true };
  if (lt.vendor) return { known: true, it, vendor: true };
  if (lt.error || !lt.version) return { known: true, it, error: lt.error };
  const same = it.version && !it.unknown ? String(it.version).toLowerCase() === String(lt.version).toLowerCase()
    : !it.unknown && String(it.file).toLowerCase() === String(lt.name || '').toLowerCase();
  // several versions of one product kept side by side: only the newest of them counts as current
  return { known: true, it, lt, current: same, manual: lt.manual };
}
/* the Keep lock: green and locked = kept when its update is downloaded; amber and open = the
   update replaces it */
function vtLock(f) {
  const k = !!VT.ident[f.rel]?.keep;
  return `<button type="button" class="lockbtn ${k ? 'on' : 'off'}" data-vtkeep="${esc(f.rel)}" aria-pressed="${k}" title="${k ? 'Locked: kept when its update is downloaded. Click to unlock.' : 'Unlocked: an update replaces this file. Click to lock (keep) it.'}">${lockIcon(k ? 'closed' : 'open')}</button>`;
}

function vtWhat(f) {
  const st = vtFileState(f), it = st.it, up = VT.upd[it?.id];
  if (!st.known) {
    const q = encodeURIComponent(`${(it?.label || f.rel.split('/').pop()).replace(/\.iso$/i, '')} iso download`);
    return vtLock(f) + ` <span class="soft">not in DiskWorks' list${it?.label ? ` · label “${esc(it.label)}”` : ''}</span> · <a href="https://duckduckgo.com/?q=${q}" target="_blank" rel="noopener">find it on the web ↗</a>`;
  }
  let h = `<b>${esc(it.name)}</b> ${vtLock(f)} ${it.version && !it.unknown ? esc(it.version) : '<span class="soft">(version not known)</span>'}`;
  if (it.by === 'label') h += ' <span class="soft" title="Recognised by the ISO\'s volume label">· by its label</span>';
  if (up && !['done', 'error'].includes(up.phase)) return h + ` · <span class="hint">${up.phase === 'queued' ? 'update waiting…' : `updating${up.size ? ' · ' + Math.round(100 * up.done / up.size) + ' %' : '…'}`}</span>`;
  if (up?.phase === 'error') h += ` · <span class="warn-text">${esc(up.error)}</span>`;
  if (st.looking) return h + ' · <span class="soft">checking for a newer one…</span>';
  if (st.vendor) return h + ' · <span class="soft">made with the vendor\'s app</span>';
  if (st.error) return h + ` · <span class="soft">newest unknown</span>`;
  if (st.current) return h + ' · <span class="good-text">✓ newest</span>';
  const newest = (VT.isos?.files || []).find(x => x !== f && vtFileState(x).current && vtFileState(x).it?.id === it.id);
  if (newest) return h + ` · <span class="warn-text">older copy</span> <span class="soft">— the newest (${esc(st.lt.version)}) is also on the drive${it.keep ? '; kept, because it is locked' : ''}</span>`;
  if (st.manual) return h + ` · <span class="warn-text">newer: ${esc(st.lt.version)}</span> <span class="soft">(download it from Microsoft's page, then Downloads… → Check a downloaded ISO)</span>`;
  return h + ` · <span class="warn-text">${it.unknown ? 'newest' : 'newer'}: ${esc(st.lt.version)}</span>`;
}
/* older copies of a product whose newest release is also on the drive (not switched to Keep) */
function vtOlderCopies() {
  const files = VT.isos?.files || [], cur = {};
  for (const f of files) { const st = vtFileState(f); if (st.known && st.current) cur[st.it.id] = st.lt.version; }
  return files.filter(f => { const st = vtFileState(f); return st.known && st.lt && !st.current && cur[st.it.id] && !st.it.keep; });
}

/* the files whose product has a newer release DiskWorks can fetch (one per product) */
function vtUpdatable() {
  const files = VT.isos?.files || [];
  const newestOnStick = {};
  for (const f of files) { const st = vtFileState(f); if (st.known && st.current) newestOnStick[st.it.id] = true; }
  const out = {};
  for (const f of files) {
    const st = vtFileState(f);
    if (st.known && st.lt && !st.current && !st.manual && !st.vendor && !newestOnStick[st.it.id] && !out[st.it.id]) out[st.it.id] = f;
  }
  return out;
}
async function vtUpdate(t, ids) {
  const p = vtDataPart(t);
  const r = await api('/api/catalog/fetch', { ids, drive: p.mount });
  if (r.error) { toast(r.error, 6000); return; }
  Object.values(r.refused || {}).forEach(m => toast(m, 6000));
  clearInterval(VT.updTimer);
  const tick = async () => {
    const s = await api('/api/catalog/state'); if (s.error) return;
    VT.upd = Object.fromEntries((s.jobs || []).filter(j => j.drive).map(j => [j.id, j]));
    if (!s.running) { clearInterval(VT.updTimer); VT.newest = {}; await vtLoadIsos(t); }
    vtPaintIsos(t);
  };
  VT.updTimer = setInterval(tick, 1000); tick();
}

/* the selected stick already has the newest Ventoy: the Ventoy options fold away (Ventoy options ▸) */
function vtUpToDate(t) {
  const pr = t && VT.probe[vtKey(t)], newest = vtLatest() || vtReady(), dl = VT.status?.download || {};
  return !!(pr?.ventoy && pr.version && newest && vtCmp(pr.version, newest) >= 0 && !['downloading', 'unpacking', 'error'].includes(dl.phase) && !IM.running);
}
const vtFolded = t => vtUpToDate(t) && !VT.showOpts;

function vtReleaseCard(t) {
  const st = VT.status || {}, latest = vtLatest(), ready = vtReady(), dl = st.download || {};
  if (vtFolded(t)) return `<h3 class="sub" style="margin-top:0">Ventoy</h3>`;
  let h = `<h3 class="sub" style="margin-top:0">Ventoy</h3><div class="kv">`;
  h += `<div class="k">Latest release</div><div class="v">${latest ? `<b>${esc(latest)}</b>${st.latest?.published ? ' · ' + esc(String(st.latest.published).slice(0, 10)) : ''}` : (st.latest?.error ? `<span class="soft">${esc(st.latest.error)}</span>` : '<span class="soft">checking…</span>')}
    · <a href="#" id="vtRecheck">check again</a></div>`;
  h += `<div class="k">Downloaded</div><div class="v">${(st.cached || []).length ? (st.cached || []).map(esc).join(', ') + ' <span class="soft">(checked against the release\'s SHA-256)</span>' : '<span class="soft">nothing yet</span>'}</div>`;
  h += `<div class="k">Source</div><div class="v"><span class="soft">${esc(st.source || 'https://github.com/ventoy/Ventoy')} · GPL-3.0 · DiskWorks writes Ventoy's own boot files</span></div></div>`;
  if (dl.phase === 'downloading' || dl.phase === 'unpacking') {
    const pct = dl.size ? Math.round(100 * dl.done / dl.size) : null;
    h += `<div class="progress" style="margin-top:8px"><div class="bar" style="width:${pct ?? 30}%"></div><span class="msg">${dl.phase === 'unpacking' ? 'Checking and unpacking' : 'Downloading'} Ventoy ${esc(dl.version)} · ${fmtBytes(dl.done)}${dl.size ? ' of ' + fmtBytes(dl.size) : ''}</span></div>`;
  } else if (latest && !(st.cached || []).includes(latest)) {
    h += `<div class="row" style="margin-top:8px"><button class="btn primary" id="vtFetch">Download Ventoy ${esc(latest)}</button><span class="hint">About 20 MB from GitHub. Needed before installing or updating.</span></div>`;
  }
  if (dl.phase === 'error') h += `<div class="error" style="margin-top:8px">${esc(dl.error)}</div>`;
  if (ready && latest && vtCmp(ready, latest) < 0 && dl.phase !== 'downloading') h += `<div class="hint">Until ${esc(latest)} is downloaded, DiskWorks uses ${esc(ready)}.</div>`;
  return h;
}

function vtDriveCard(t) {
  if (!t) return '';
  const ver = vtReady();
  const pr = VT.probe[vtKey(t)];
  let h = '';
  if (S.status?.helper?.state !== 'ready') {
    return `<div class="note" style="margin-top:12px">Unlock to see whether ${esc(t.name)} already has Ventoy, and to install or update it. <button class="btn" id="vtUnlock">Unlock</button></div>`;
  }
  if (!pr || VT.probing === vtKey(t)) return `<div class="hint" style="margin-top:12px">Reading ${esc(t.name)}…</div>`;
  if (pr.error) return `<div class="error" style="margin-top:12px">${esc(pr.error)}</div>`;
  const blocked = t.system ? 'This disk holds the running operating system.' : (t.logicalSector && t.logicalSector !== 512 ? `Ventoy needs 512-byte sectors; this drive uses ${t.logicalSector}.` : '');
  if (pr.ventoy && vtFolded(t)) {
    h += `<div class="note vt-ok" style="margin-top:12px"><span class="good-text">✓</span> <b>Ventoy ${esc(pr.version)}</b> is on ${esc(t.name)} and up to date
      <span class="soft">· ${esc((pr.style || '').toUpperCase())} · Secure Boot ${pr.secureBoot ? 'on' : pr.secureBoot === false ? 'off' : '?'} · ${esc(fsName(pr.dataFs) || pr.dataFs || '?')} ${fmtBytes((pr.dataSectors || 0) * 512)}</span>
      <a href="#" id="vtShowOpts" class="vt-opts">Ventoy options ▸</a></div>`;
    h += vtUpdAllRow(t);
    return h;
  }
  if (pr.ventoy) {
    const newer = ver && pr.version && vtCmp(ver, pr.version) > 0;
    h += `<div class="note" style="margin-top:12px"><b>Ventoy ${esc(pr.version || '(version unknown)')}</b> is on ${esc(t.name)} · ${esc((pr.style || '').toUpperCase())} · Secure Boot support ${pr.secureBoot ? 'on' : pr.secureBoot === false ? 'off' : 'unknown'} · data partition ${esc(fsName(pr.dataFs) || pr.dataFs || '?')} ${fmtBytes((pr.dataSectors || 0) * 512)}</div>`;
    h += `<div class="row wrap" style="margin-top:12px">`;
    h += `<button class="btn primary" id="vtUpdate" ${ver && !IM.running && !blocked ? '' : 'disabled'}>${newer ? `Update to Ventoy ${esc(ver)}` : `Reinstall Ventoy ${esc(ver || '')} boot files`}</button>`;
    h += `<span class="hint">${newer ? 'Your ISOs and files stay where they are.' : 'Already up to date; this only rewrites the boot files. Your ISOs stay.'}</span></div>`;
    h += vtUpdAllRow(t);
    if (vtUpToDate(t)) h += `<div style="margin-top:6px"><a href="#" id="vtHideOpts" class="vt-opts">Hide Ventoy options ▴</a></div>`;
    h += `<details style="margin-top:10px"><summary class="hint">Start over: erase the drive and install Ventoy fresh</summary>${vtInstallBlock(t, ver, blocked)}</details>`;
  } else {
    h += `<div class="hint" style="margin-top:12px">${esc(t.name)} has no Ventoy on it.</div>`;
    h += vtInstallBlock(t, ver, blocked);
  }
  return h;
}

function vtInstallBlock(t, ver, blocked) {
  return `<div class="field" style="margin-top:10px"><label>Partition style</label>
      <label class="chk"><input type="radio" name="vtStyle" value="mbr" ${VT.style === 'mbr' ? 'checked' : ''}> MBR — boots on every PC, old BIOS and UEFI (Ventoy's default)</label><br>
      <label class="chk"><input type="radio" name="vtStyle" value="gpt" ${VT.style === 'gpt' ? 'checked' : ''}> GPT — for UEFI machines that insist on it; also boots BIOS</label></div>
    <div class="row wrap" style="margin-top:12px"><button class="btn danger" id="vtInstall" ${ver && !IM.running && !blocked ? '' : 'disabled'}>Install Ventoy ${esc(ver || '')}…</button>
      <span class="hint">${blocked ? esc(blocked) : ver ? 'Everything on the drive is erased. Afterwards, copy ISO files onto it — no further imaging needed.' : 'Download Ventoy first (above).'}</span></div>`;
}

function vtIsoCard(t) {
  const pr = t && VT.probe[vtKey(t)];
  if (!pr?.ventoy) return '';
  const p = vtDataPart(t);
  let h = `<h3 class="sub">ISOs on the drive</h3>`;
  if (!p) return h + `<p class="hint">The data partition is not visible yet. Refresh in a moment.</p>`;
  if (!p.mount) return h + `<div class="row wrap"><button class="btn" id="vtOpen">Open the Ventoy partition</button><span class="hint">It is not mounted on this computer yet.</span></div>`;
  const L = VT.isosFor === vtKey(t) ? VT.isos : null;
  if (!L) return h + `<p class="hint">Reading ${esc(p.mount)}…</p>`;
  if (L.error) return h + `<div class="error">${esc(L.error)}</div>`;
  const c = VT.copy || {};
  h += `<div class="row wrap"><button class="btn primary" id="vtAdd" ${c.running ? 'disabled' : ''}>Add ISO…</button>${(() => { const n = Object.keys(vtUpdatable()).length; return n ? `<button class="btn" id="vtUpdAll" title="Download the newest release of every ISO on the drive that has one, from its publisher">Update all (${n})</button>` : ''; })()}<button class="btn" id="vtUtil" ${c.running ? 'disabled' : ''} title="Download or update utilities and operating systems straight onto this drive">Downloads…</button><button class="btn" id="vtRefreshIsos">Refresh</button>${(() => { const n = vtOlderCopies().length; return n ? `<button class="btn" id="vtDelOld" title="Delete the older copies of ISOs whose newest release is also on the drive (locked files stay)">Remove older copies (${n})</button>` : ''; })()}<button class="btn danger" id="vtDelSel" ${VT.selFiles.size && !c.running ? '' : 'disabled'} title="Delete the ticked files from the drive">Delete selected${VT.selFiles.size ? ` (${VT.selFiles.size})` : ''}</button></div>`;
  if (c.running || c.error || c.sha256) {
    const pct = c.size ? Math.round(100 * c.done / c.size) : 0;
    h += `<div class="progress" style="margin-top:8px"><div class="bar" style="width:${c.running ? pct : 100}%"></div><span class="msg">${c.running ? `Copying ${esc(c.name)} · ${fmtBytes(c.done)} of ${fmtBytes(c.size)} · ${pct} %${c.phase === 'flush' ? ' · flushing to the drive' : ''}` : c.error ? 'Copy stopped' : `Copied ${esc(c.name)}`}</span></div>`;
    if (c.running) h += `<button class="btn small" id="vtCopyCancel" style="margin-top:6px">Cancel copy</button>`;
    if (c.error) h += `<div class="error">${esc(c.error)}</div>`;
    else if (c.sha256 && !c.running) h += `<div class="hint">SHA-256 <code>${esc(c.sha256)}</code></div>`;
  }
  const used = L.total - L.free;
  h += `<div class="row wrap" style="margin-top:12px"><span class="hint">${esc(p.mount)} · ${fmtBytes(L.free)} free of ${fmtBytes(L.total)}${L.config ? ' · ventoy/ventoy.json present' : ''}</span></div>
    <div class="progress" style="height:8px;margin:6px 0 10px"><div class="bar" style="width:${L.total ? (100 * used / L.total).toFixed(1) : 0}%"></div></div>`;
  if (!L.files.length) h += `<p class="hint">No ISO or image files yet. Ventoy will list every .iso, .img, .wim, .vhd(x) and .efi file it finds on this partition.</p>`;
  else h += `<div class="tablewrap"><table class="grid isos"><thead><tr><th class="sel"><input type="checkbox" id="vtSelAll" title="Select all files" ${L.files.length && L.files.every(f => VT.selFiles.has(f.rel)) ? 'checked' : ''}></th><th>File</th><th>What it is</th><th class="num">Size</th><th></th></tr></thead><tbody>${vtGroupedFiles(L.files).map(([g, f]) => {
    if (!f) return vtGroupRow(g, L.files);
    const upd = vtUpdatable(), st = vtFileState(f);
    const canUpd = st.known && upd[st.it.id] === f;
    return `<tr class="${VT.selFiles.has(f.rel) ? 'sel' : ''}"><td class="sel"><input type="checkbox" data-vtsel="${esc(f.rel)}" ${VT.selFiles.has(f.rel) ? 'checked' : ''}></td><td>${esc(f.rel)}</td><td class="what">${vtWhat(f)}</td><td class="num">${fmtBytes(f.size)}</td><td style="text-align:right;white-space:nowrap">${canUpd ? `<button class="btn small primary" data-vtupd="${esc(st.it.id)}" title="Download ${esc(st.lt.version)} from the publisher onto the drive; ${VT.ident[f.rel]?.keep ? 'this file is locked, so it stays' : 'it replaces this file once it has been checked'}">Update</button> ` : ''}<button class="btn small" data-vtrm="${esc(f.rel)}">Remove</button></td></tr>`; }).join('')}</tbody></table></div>`;
  return h;
}

async function renderVentoy(body) {
  if (!VT.status) { body.innerHTML = '<p class="hint">Checking Ventoy…</p>'; await vtLoadStatus(); }
  const t = IM.targets.find(x => x.id === IM.disk) || null;
  let html = vtReleaseCard(t);
  html += `<h3 class="sub">Drive</h3>${targetRows()}`;
  html += `<div id="vtDrive">${vtDriveCard(t)}</div><div id="vtIsos">${vtIsoCard(t)}</div>`;
  html += `<div id="imgProgress" class="${IM.running || IM.result ? '' : 'hidden'}"><div class="progress"><div class="bar" id="imgBar"></div><span class="msg" id="imgMsg"></span></div><div id="imgNotes" class="hint"></div><div id="imgResult"></div><div class="row" style="margin-top:8px"><button class="btn" id="imgCancel" disabled>Cancel</button></div></div>`;
  body.innerHTML = html;
  wireVentoy(t);
  if (IM.result) paintResult(IM.result);
  // fill in what is still missing, then paint again
  if (t && !IM.running && S.status?.helper?.state === 'ready' && !VT.probe[vtKey(t)] && VT.probing !== vtKey(t)) {
    await vtProbe(t);
    if (VT.probe[vtKey(t)] && IM.mode === 'ventoy') renderImage();
    return;
  }
  if (t && VT.probe[vtKey(t)]?.ventoy && vtDataPart(t)?.mount && VT.isosFor !== vtKey(t)) { await vtLoadIsos(t); if (IM.mode === 'ventoy') renderImage(); }
}

/* wire an element once: the panel is repainted in parts, and a second listener on an
   element that was not redrawn would make one click act twice */
function bind(el, ev, fn) { if (!el || el['_dw_' + ev]) return; el['_dw_' + ev] = true; el.addEventListener(ev, fn); }

function wireVentoy(t) {
  bind($('#imgShowAll'), 'change', e => { IM.showAll = e.target.checked; renderImage(); });
  $$('input[name=imgTarget]').forEach(r => bind(r, 'change', () => { IM.disk = r.value; IM.result = null; renderImage(); }));
  $$('input[name=vtStyle]').forEach(r => bind(r, 'change', () => { VT.style = r.value; }));
  bind($('#vtRecheck'), 'click', async e => { e.preventDefault(); const c = await api('/api/ventoy/check', {}); if (!c.error) VT.status = c; renderImage(); });
  bind($('#vtFetch'), 'click', async () => {
    const r = await api('/api/ventoy/fetch', { version: vtLatest() });
    if (r.error) { toast(r.error, 5000); return; }
    VT.status = r; renderImage();
    clearInterval(VT.dlTimer);
    VT.dlTimer = setInterval(async () => {
      const s = await api('/api/ventoy/status'); if (s.error) return;
      VT.status = s;
      if (!['downloading', 'unpacking'].includes(s.download?.phase)) clearInterval(VT.dlTimer);
      if (IM.mode === 'ventoy') renderImage();
    }, 500);
  });
  bind($('#vtUnlock'), 'click', async () => { const r = await unlockAndWait(); if (!r.ok) toast(r.message, 5000); renderImage(); });
  bind($('#vtInstall'), 'click', () => vtStart('install', t));
  bind($('#vtShowOpts'), 'click', ev => { ev.preventDefault(); VT.showOpts = true; renderImage(); });
  bind($('#vtHideOpts'), 'click', ev => { ev.preventDefault(); VT.showOpts = false; renderImage(); });
  bind($('#vtUpdate'), 'click', () => vtStart('update', t));
  bind($('#vtOpen'), 'click', async () => {
    const p = vtDataPart(t);
    const r = await api('/api/access/open', { part: p.id });
    if (r.error) { toast(r.error, 6000); return; }
    await loadTargets(); VT.isosFor = null; renderImage();
  });
  bind($('#vtRefreshIsos'), 'click', async () => { await loadTargets(); VT.isosFor = null; VT.newest = {}; renderImage(); });
  $$('[data-vtkeep]').forEach(c => bind(c, 'click', async () => {
    c.checked = c.getAttribute('aria-pressed') !== 'true';       // the new state
    const r = await api('/api/catalog/keep', { drive: vtDataPart(t).mount, rel: c.dataset.vtkeep, keep: c.checked });
    if (r.error) { toast(r.error, 5000); return; }
    if (VT.ident[c.dataset.vtkeep]) VT.ident[c.dataset.vtkeep].keep = c.checked;
    vtPaintIsos(t);
  }));
  $$('[data-vtfold]').forEach(r => bind(r, 'click', () => {
    const c = new Set(S.settings?.vtCollapsed || []); c.has(r.dataset.vtfold) ? c.delete(r.dataset.vtfold) : c.add(r.dataset.vtfold);
    S.settings.vtCollapsed = [...c]; api('/api/settings', { patch: { vtCollapsed: [...c] } }); vtPaintIsos(t);
  }));
  $$('[data-vtsel]').forEach(c => bind(c, 'change', () => { c.checked ? VT.selFiles.add(c.dataset.vtsel) : VT.selFiles.delete(c.dataset.vtsel); vtPaintIsos(t); }));
  bind($('#vtSelAll'), 'change', ev => { VT.selFiles = new Set(ev.target.checked ? (VT.isos?.files || []).map(f => f.rel) : []); vtPaintIsos(t); });
  bind($('#vtDelOld'), 'click', async () => {
    const files = vtOlderCopies().map(f => f.rel);
    if (!files.length) return;
    if (!confirm(`Delete ${files.length === 1 ? 'this older copy' : `these ${files.length} older copies`} from the Ventoy drive? The newest release of each stays.\n\n${files.join('\n')}`)) return;
    const r = await api('/api/ventoy/isos/remove', { mount: vtDataPart(t).mount, rels: files });
    if (r.error) { toast(r.error, 6000); return; }
    const failed = Object.entries(r.failed || {});
    if (failed.length) toast(`Not deleted: ${failed.map(([f, m]) => `${f} (${m})`).join('; ')}`, 7000);
    await vtLoadIsos(t); vtPaintIsos(t);
  });
  bind($('#vtDelSel'), 'click', async () => {
    const files = [...VT.selFiles];
    if (!files.length) return;
    if (!confirm(`Delete ${files.length === 1 ? 'this file' : `these ${files.length} files`} from the Ventoy drive?\n\n${files.join('\n')}\n\nThis cannot be undone (a lock does not protect against deleting).`)) return;
    const r = await api('/api/ventoy/isos/remove', { mount: vtDataPart(t).mount, rels: files });
    if (r.error) { toast(r.error, 6000); return; }
    const failed = Object.entries(r.failed || {});
    if (failed.length) toast(`Not deleted: ${failed.map(([f, m]) => `${f} (${m})`).join('; ')}`, 7000);
    VT.selFiles.clear();
    await vtLoadIsos(t); vtPaintIsos(t);
  });
  $$('[data-vtupd]').forEach(b => bind(b, 'click', () => vtUpdate(t, [b.dataset.vtupd])));
  bind($('#vtUpdAll'), 'click', () => vtUpdate(t, Object.keys(vtUpdatable())));
  bind($('#vtUpdAllTop'), 'click', () => vtUpdate(t, Object.keys(vtUpdatable())));
  $$('[data-vtrm]').forEach(b => bind(b, 'click', async () => {
    const rel = b.dataset.vtrm;
    if (!confirm(`Remove ${rel} from the Ventoy drive?`)) return;
    const r = await api('/api/ventoy/isos/remove', { mount: vtDataPart(t).mount, rel });
    if (r.error) { toast(r.error, 5000); return; }
    VT.isos = r; renderImage();
  }));
  bind($('#vtAdd'), 'click', async () => {
    const p = vtDataPart(t);
    let path;
    const pk = await api('/api/image/pick', { kind: 'open' });
    if (pk.error) { toast(pk.error, 4000); return; }
    if (pk.manual) { path = prompt('Full path of the ISO file to copy:'); } else path = pk.path;
    if (!path) return;
    const r = await api('/api/ventoy/isos/add', { mount: p.mount, path, fs: VT.probe[vtKey(t)]?.dataFs || p.fs });
    if (r.error) { toast(r.error, 6000); return; }
    vtWatchCopy(t);
  });
  bind($('#vtUtil'), 'click', () => {
    const p = vtDataPart(t);
    openCatalog('ventoy', async path => {
      const r = await api('/api/ventoy/isos/add', { mount: p.mount, path, fs: VT.probe[vtKey(t)]?.dataFs || p.fs });
      if (r.error) { toast(r.error, 6000); return; }
      vtWatchCopy(t);
    }, { drive: p.mount, onDrive: (VT.isos?.files || []).map(f => f.rel.split('/').pop()),
         onDone: async () => { await vtLoadIsos(t); vtPaintIsos(t); } });
  });
  bind($('#vtCopyCancel'), 'click', () => api('/api/ventoy/copy/cancel', {}));
  bind($('#imgCancel'), 'click', () => api('/api/image/cancel', {}));
}

function vtWatchCopy(t) {
  clearInterval(VT.copyTimer);
  const tick = async () => {
    const c = await api('/api/ventoy/copy'); if (c.error) return;
    VT.copy = c;
    if (!c.running) { clearInterval(VT.copyTimer); await vtLoadIsos(t); }
    vtPaintIsos(t);
  };
  VT.copyTimer = setInterval(tick, 500); tick();
}

async function vtStart(kind, t) {
  if (!t) return;
  const ver = vtReady();
  const pr = VT.probe[vtKey(t)] || {};
  let ok;
  if (kind === 'install') {
    ok = await confirmErase(`Erase ${t.name} and install Ventoy?`,
      `<p><b>${esc(t.model || t.name)}</b> · ${fmtBytes(t.size)}${t.letters?.length ? ' · ' + esc(t.letters.join(' ')) : ''}</p>
       <p>Everything on it is erased. DiskWorks writes Ventoy ${esc(ver)} (${VT.style.toUpperCase()}) and an empty exFAT partition for your ISOs.</p>`,
      t.model || t.name, 'Install Ventoy', t);
  } else {
    ok = confirm(`Update Ventoy on ${t.name} from ${pr.version || '?'} to ${ver}?\n\nOnly the boot files are rewritten; the ISOs and other files on the drive stay.`);
  }
  if (!ok) return;
  const r = await api('/api/ventoy/' + kind, { disk: t.id, version: ver, style: VT.style, confirm: true });
  if (r.error) { toast(r.error, 6000); return; }
  IM.running = true; IM.result = null; IM.seq = 0;
  VT.probe[vtKey(t)] = null; VT.isos = null; VT.isosFor = null;
  renderImage();
  clearInterval(IM.timer); IM.timer = setInterval(pollImage, 400);
}

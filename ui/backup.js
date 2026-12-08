'use strict';
/* Backup tab: saved backup jobs (files, folders, drives' files, drive images) to a folder / other
   drive / SMB share / SFTP server / S3 bucket, on a schedule or when the drive is connected, with
   versions thinned out over time, and a restore browser for any version. Backend: dw_backup.py */

const BK = { logOpen: new Set(), details: new Set(), ov: null, since: 0, timer: null, edit: null, handle: null, versions: [], sid: null, src: -1, path: '', sel: new Map(),
             browse: null, lastState: null, openCfg: null };

/* "in 2 min 05 s" / "in 45 s" under 3 minutes (ticks every second), else relTime */
function bkDueText(due) {
  const d = due - Date.now() / 1000;
  if (d <= 0.5) return 'now';
  if (d < 180) { const m = Math.floor(d / 60), s = Math.floor(d % 60); return m ? `in ${m} min ${String(s).padStart(2, '0')} s` : `in ${s} s`; }
  return relTime(due);
}
setInterval(() => document.querySelectorAll('.bk-count').forEach(el => { el.textContent = bkDueText(+el.dataset.due); }), 1000);
const relTime = ts => {
  if (!ts) return '';
  const d = ts - Date.now() / 1000, a = Math.abs(d);
  if (a < 60) return 'just now';
  const s = a < 90 ? 'a minute' : a < 3600 ? `${Math.round(a / 60)} min` : a < 86400 * 1.5 ? `${Math.round(a / 3600)} h` : `${Math.round(a / 86400)} days`;
  return d < 0 ? `${s} ago` : `in ${s}`;
};
const dateTime = ts => ts ? new Date(ts * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '—';
const DEST_KINDS = [['folder', 'Folder or drive'], ['smb', 'Network share (SMB)'], ['sftp', 'SFTP server'], ['s3', 'Cloud (S3-compatible)']];
const S3_PROVIDERS = [
  ['aws', 'Amazon S3', 'https://s3.{region}.amazonaws.com', 'us-east-1'],
  ['b2', 'Backblaze B2', 'https://s3.{region}.backblazeb2.com', 'us-west-004'],
  ['wasabi', 'Wasabi', 'https://s3.{region}.wasabisys.com', 'us-east-1'],
  ['r2', 'Cloudflare R2', 'https://<account id>.r2.cloudflarestorage.com', 'auto'],
  ['other', 'Other (MinIO, NAS, …)', '', 'us-east-1'],
];

/* --- overview ---------------------------------------------------------------------- */
async function bkLoad() {
  const r = await api('/api/backup/jobs');
  if (r.error) { $('#bkError').textContent = r.error; $('#bkError').classList.remove('hidden'); return; }
  $('#bkError').classList.add('hidden');
  BK.ov = r;
  const nr = (r.removed || []).length;
  $('#bkRemovedBtn').textContent = `Removed backups (${nr})`;
  $('#bkRemovedBtn').classList.toggle('hidden', !nr);
  if ($('#dlgBkRemoved').open) bkRemovedRender();
  // redraw the cards only when something on them changed (at most once a minute for the "5 min ago" texts),
  // so a hover, a click or an open menu is not interrupted every 10 seconds
  const sig = JSON.stringify([r.jobs.map(j => ({ ...j, liveSpace: j.liveSpace && [Math.round(j.liveSpace.free / 1e8), j.liveSpace.total] })),
                              r.state && r.state.running && r.state.job, Math.floor(Date.now() / 60000)]);
  if (sig !== BK.sig) { BK.sig = sig; bkRenderJobs(); }
  bkRenderState(r.state);
}

function bkSourceText(s) {
  if (s.type === 'image') return `Drive image: ${s.label || s.model || 'drive'}`;
  return s.label && s.label !== s.path ? `${s.label}` : s.path;
}

function bkRenderJobs() {
  const ov = BK.ov; const box = $('#bkJobs');
  const jobs = ov.jobs || [];
  const sched = jobs.some(j => j.enabled && j.schedule && j.schedule.freq !== 'manual');
  const au = ov.autostart || {};
  const warn = $('#bkSchedNote');
  if (sched && au.available && !au.enabled) {
    warn.innerHTML = `Scheduled backups run while DiskWorks is open or in the tray. <button class="btn small" id="bkAutoOn">Turn on ${esc(au.label || 'Start at sign-in')}</button>`;
    warn.classList.remove('hidden');
    $('#bkAutoOn').onclick = async () => { const x = await api('/api/autostart', { on: true }); if (x.error) toast(x.error, 6000); bkLoad(); };
  } else warn.classList.add('hidden');
  if (!jobs.length) {
    box.innerHTML = '';             // nothing configured: no card, just the + and open icons above
    return;
  }
  const st = ov.state || {};
  box.innerHTML = jobs.map(j => {
    const s = j.state || {};
    const running = st.running && st.job === j.id;
    let status;
    if (running) status = `<span class="bk-mini" data-job="${esc(j.id)}"><span class="bk-mini-bar"><span></span></span><span class="bk-mini-pct">…</span><span class="bk-mini-size"></span><span class="bk-mini-rate"></span><button type="button" class="bk-mini-btn" data-act="details">${BK.details.has(j.id) ? 'Hide details' : 'Details'}</button></span>`;
    else if (j.queued) status = '<span class="pill">Waiting to start</span>';
    else if (!j.enabled) status = '<span class="pill pill-muted">Paused</span>';
    // the drive being away is the current state; an older error is not (it shows again once the drive is back)
    else if (j.destAvailable === false) status = `<span class="pill pill-warn"${s.lastError ? ` title="Last error: ${esc(s.lastError)}"` : ''}>Drive not connected</span>`;
    else if (s.lastError) status = `<span class="pill pill-bad" title="${esc(s.lastError)}">Last backup failed</span>`;
    else if (s.lastCancel && s.lastCancel > (s.lastSuccess || 0)) status = '<span class="pill pill-warn" title="Skipped; the next scheduled backup continues where it stopped">Skipped</span>';
    else if (s.lastSuccess) status = '<span class="pill pill-good">Backed up</span>';
    else status = '<span class="pill pill-muted">Not backed up yet</span>';
    const lines = [];
    if (s.lastSuccess) lines.push(`Last backup ${relTime(s.lastSuccess)}`);
    if (s.versions) lines.push(`${s.versions} version${s.versions === 1 ? '' : 's'}${s.oldest ? ', oldest ' + new Date(s.oldest * 1000).toLocaleDateString() : ''}`);
    if (j.enabled && j.nextDue && !running && !j.queued) lines.push(j.nextDue <= Date.now() / 1000 ? (j.destAvailable === false ? 'Due — waiting for the drive' : 'Due now')
      : `${s.lastRun ? 'Next' : 'First backup'} <span class="bk-count" data-due="${j.nextDue}">${bkDueText(j.nextDue)}</span>`);
    if (s.storeBytes != null) {
      const files = s.lastResult && s.lastResult.bytes;
      const saved = files && s.storeBytes < files ? Math.round(100 * (1 - s.storeBytes / files)) : 0;
      lines.push(`Uses ${fmtDec(s.storeBytes)}${files ? ` for ${fmtDec(files)} of files` : ''}${saved >= 1 ? ` (${saved}% smaller, ${s.versions > 1 ? 'all ' + s.versions + ' versions' : 'compressed'})` : ''}${j.maxBytes ? ' · limit ' + fmtDec(j.maxBytes) : ''}`);
    }
    const lr = s.lastResult || {};
    if (lr.method) lines.push(`Method: ${{ vss: 'VSS snapshot', lvm: 'LVM snapshot', mixed: 'snapshot where possible', plain: 'plain copy' }[lr.method] || lr.method}${lr.method !== 'vss' && lr.method !== 'lvm' && lr.methodWhy ? ' (' + esc(lr.methodWhy) + ')' : ''}`);
    if (lr.changedCount) lines.push(`${lr.changedCount} file${lr.changedCount === 1 ? '' : 's'} changed while copied`);
    const open = BK.details.has(j.id);
    return `<div class="bk-job${running ? ' on' : ''}" data-id="${esc(j.id)}">
      <div class="bk-job-top">
        <b class="bk-name" title="${esc(j.name)}">${esc(j.name)}</b>${status}
        ${running ? '' : `<button type="button" class="bk-mini-btn" data-act="details">${open ? 'Hide details' : 'Details'}</button>`}
        <span class="grow"></span>
        <div class="bk-job-btns">
        ${running ? bkIconBtn('skip', st.kind === 'backup' ? 'Skip this backup' : 'Cancel', 'bk-skip')
          : bkIconBtn('backup', j.queued ? 'Waiting to start' : 'Back up now', 'primary', 'data-act="run"' + (j.queued ? ' disabled' : ''))}
        ${bkIconBtn(j.enabled ? 'pause' : 'play', j.enabled ? 'Pause scheduled backups' : 'Resume scheduled backups', j.enabled ? '' : 'on', 'data-act="toggle"')}
        ${bkIconBtn('restore', 'Restore…', '', 'data-act="restore"' + (s.versions || s.lastSuccess ? '' : ' disabled'))}
        ${bkIconBtn('edit', 'Edit', '', 'data-act="edit"')}
        ${bkIconBtn('more', 'More', '', 'data-act="more"')}
        </div>
      </div>
      <div class="bk-prog${open ? '' : ' hidden'}" data-job="${esc(j.id)}">
        <div class="bk-route"><span>${(j.sources || []).map(s => esc(bkSourceText(s))).join(', ')}</span><span class="arrow">→</span><span>${esc(j.destText)}</span>${j.encrypt ? '<span class="pill pill-muted withico">' + lockIcon('closed') + 'Encrypted</span>' : ''}</div>
        <div class="hint">${esc(j.scheduleText)}${lines.length ? ' · ' + lines.join(' · ') : ''}</div>
        ${running ? '' : bkSpaceBar(j)}
        ${j.destAvailable === false && !running ? `<div class="hint">Plug in the destination drive${j.dest && j.dest.vol && j.dest.vol.label ? ' (' + esc(j.dest.vol.label) + ')' : ''}; ${j.schedule && j.schedule.onConnect ? 'the backup starts when it is connected' : 'then click Back up now'}.</div>`
          : s.lastError ? `<div class="error small">${esc(s.lastError)}</div>` : ''}
        <div class="bk-prog-live"></div>
        ${bkLogHtml(s.log, j.id)}
      </div></div>`;
  }).join('');
  if (BK.lastState) bkRenderState(BK.lastState);
}

/* the destination drive: this backup / other used / free, live for an attached drive, else from the last backup */
function bkSpaceBar(j) {
  const s = j.state || {};
  let sp = j.liveSpace, live = true;
  if (!sp && s.destSpace && s.destSpace.total && j.destAvailable !== false) { sp = { total: s.destSpace.total, free: s.destSpace.free, used: s.destSpace.total - s.destSpace.free }; live = false; }
  if (!sp || !sp.total) return '';
  const mine = Math.min(s.storeBytes || 0, sp.used), other = Math.max(0, sp.used - mine);
  const pc = x => (100 * x / sp.total).toFixed(2) + '%';
  const lowFree = sp.free / sp.total < 0.1;
  return `<div class="bk-space" title="${live ? 'The destination drive now' : 'At the last backup'}">
    <div class="bk-space-bar"><span class="mine" style="width:${pc(mine)}"></span><span class="other" style="width:${pc(other)}"></span></div>
    <div class="bk-space-leg hint">
      ${mine ? `<span><i class="sw mine"></i>This backup ${fmtDec(mine)}${j.maxBytes ? ' (limit ' + fmtDec(j.maxBytes) + ')' : ''}</span>` : ''}
      <span><i class="sw other"></i>${mine ? 'Other' : 'Used'} ${fmtDec(other)}</span>
      <span class="${lowFree ? 'warnish' : ''}"><i class="sw free"></i>Free ${fmtDec(sp.free)}</span>
      <span>of ${fmtDec(sp.total)}${live ? '' : ' (at the last backup)'}</span>
    </div></div>`;
}

/* card buttons are icons; the label is the tooltip and the accessible name */
const BK_ICONS = {
  backup: '<path d="M12 15V4m0 0L8 8m4-4 4 4M4 14v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/>',
  restore: '<path d="M3 12a9 9 0 1 0 2.6-6.4L3 8"/><path d="M3 3v5h5M12 7v5l3 2"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16v4zM13.5 6.5l4 4"/>',
  pause: '<path d="M9 5v14M15 5v14"/>',
  play: '<path d="M8 5.5v13l10.5-6.5L8 5.5z" fill="currentColor"/>',
  skip: '<path d="M6 5.5v13l9-6.5-9-6.5z" fill="currentColor"/><path d="M18 5v14"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  open: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v1"/><path d="M3 7v11a2 2 0 0 0 2 2h12.5a2 2 0 0 0 1.9-1.4L21.5 12a1 1 0 0 0-1-1.3H8.3a2 2 0 0 0-1.9 1.4L4 19"/>',
  more: '<circle cx="5" cy="12" r="1.6" fill="currentColor"/><circle cx="12" cy="12" r="1.6" fill="currentColor"/><circle cx="19" cy="12" r="1.6" fill="currentColor"/>',
};
function bkIconSvg(icon, size = 18) {
  return `<svg viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${BK_ICONS[icon]}</svg>`;
}
function bkIconBtn(icon, label, cls = '', attrs = '') {
  return `<button type="button" class="bk-ib ${cls}" title="${esc(label)}" aria-label="${esc(label)}" ${attrs}><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${BK_ICONS[icon]}</svg></button>`;
}

$('#bkJobs').addEventListener('click', async e => {
  const b = e.target.closest('button[data-act]'); if (!b) return;
  const id = b.closest('.bk-job').dataset.id;
  const j = BK.ov.jobs.find(x => x.id === id);
  if (b.dataset.act === 'run') { const r = await api('/api/backup/run', { id }); if (r.error) toast(r.error, 6000); else { toast('Backup started'); bkPollSoon(); } }
  else if (b.dataset.act === 'edit') bkEdit(j);
  else if (b.dataset.act === 'restore') bkOpenRestore('job:' + id, j.name);
  else if (b.dataset.act === 'more') bkMore(b, j);
  else if (b.dataset.act === 'toggle') {
    const x = await api('/api/backup/enable', { id, on: !j.enabled });
    if (x.error) toast(x.error, 6000); else toast(j.enabled ? `Scheduled backups of “${j.name}” are paused (Back up now still works)` : `Scheduled backups of “${j.name}” are on again`, 4500);
    bkLoad();
  }
  else if (b.dataset.act === 'log') {
    BK.logOpen.has(id) ? BK.logOpen.delete(id) : BK.logOpen.add(id);
    bkRenderJobs();
  }
  else if (b.dataset.act === 'details') {
    BK.details.has(id) ? BK.details.delete(id) : BK.details.add(id);
    bkRenderJobs();
  }
});

function bkMore(btn, j) {
  document.querySelectorAll('.ctx').forEach(c => c.remove());
  const m = document.createElement('div'); m.className = 'ctx';
  m.innerHTML = `    <button data-k="check">Check the backup<span class="why">Confirms every version's data is at the destination</span></button>
    <button data-k="full">Verify every byte<span class="why">Reads all stored data back and checks it (slow on cloud storage)</span></button>
    <button data-k="del">Remove this backup…<span class="why">Keep or delete the backed-up data at the destination</span></button>`;
  document.body.appendChild(m);
  const r = btn.getBoundingClientRect();
  m.style.left = Math.min(r.left, window.innerWidth - 300) + 'px'; m.style.top = (r.bottom + 4) + 'px';
  const close = () => { m.remove(); document.removeEventListener('mousedown', out, true); };
  const out = ev => { if (!m.contains(ev.target)) close(); };
  setTimeout(() => document.addEventListener('mousedown', out, true));
  m.onclick = async ev => {
    const k = ev.target.closest('button')?.dataset.k; if (!k) return; close();
    if (k === 'check' || k === 'full') { const x = await api('/api/backup/check', { handle: 'job:' + j.id, full: k === 'full' }); if (x.error) toast(x.error, 6000); else bkPollSoon(); }
    else if (k === 'del') bkRemoveOpen(j);
  };
}

/* --- removed backups: add back ---------------------------------------------------------------------------- */
function bkRemovedRender() {
  const list = (BK.ov && BK.ov.removed) || [];
  $('#bkRemovedList').innerHTML = list.length ? list.map(r => `<div class="bk-src" data-id="${esc(r.id)}">
      <span class="grow"><b>${esc(r.name)}</b><span class="hint">${esc((r.sources || []).join(', '))} → ${esc(r.destText)}${r.versions ? ' · ' + r.versions + ' version' + (r.versions === 1 ? '' : 's') : ''}${r.removedAt ? ' · removed ' + relTime(r.removedAt) : ''}</span></span>
      <button class="btn small primary" data-readd="${esc(r.id)}">Add back</button>
      <button class="icon-btn small" data-forget="${esc(r.id)}" title="Take it off this list (the data stays at the destination)">✕</button></div>`).join('')
    : '<p class="hint">None.</p>';
}
$('#bkRemovedBtn').onclick = () => { bkRemovedRender(); openDlg('#dlgBkRemoved'); };
$('#bkRemovedList').addEventListener('click', async e => {
  const a = e.target.closest('[data-readd]'), f = e.target.closest('[data-forget]');
  if (a) {
    const x = await api('/api/backup/readd', { id: a.dataset.readd });
    if (x.error) { toast(x.error, 6000); return; }
    toast(`“${x.job.name}” is back`, 4000);
    await bkLoad();
    if (!(BK.ov.removed || []).length) closeDlg('#dlgBkRemoved');
  } else if (f) {
    await api('/api/backup/forgetremoved', { id: f.dataset.forget }); await bkLoad();
  }
});

/* --- remove a backup: keep its data, or stop it and delete the data too ------------------------------------ */
function bkRemoveOpen(j) {
  BK.removing = j;
  const s = j.state || {};
  const n = s.versions || 0;
  $('#bkRmTitle').textContent = `Remove “${j.name}”`;
  $('#bkRmWhere').textContent = j.destText;
  $('#bkRmKeepWhy').textContent = n ? `Its ${n === 1 ? 'version stays' : n + ' versions stay'} at the destination; Open a backup can still restore from it.` : 'Nothing has been backed up yet.';
  $('#bkRmDelWhy').textContent = `Stops it if it is running and deletes ${n === 1 ? 'its only version' : n ? 'all ' + n + ' versions' : 'everything it stored'}${s.storeBytes ? ' (' + fmtDec(s.storeBytes) + ')' : ''} at the destination. The files you backed up are not touched. Cannot be undone.`;
  $('#bkRmKeep').checked = true;
  bkRemoveSync();
  openDlg('#dlgBkRemove');
}
function bkRemoveSync() {
  const del = $('#bkRmDel').checked;
  $('#bkRmGo').textContent = del ? 'Delete backup…' : 'Remove';
  $('#bkRmGo').classList.toggle('danger', del);
  $('#bkRmGo').classList.toggle('primary', !del);
}
['#bkRmKeep', '#bkRmDel'].forEach(x => $(x).addEventListener('change', bkRemoveSync));
$('#bkRmGo').onclick = async () => {
  const j = BK.removing; if (!j) return;
  if ($('#bkRmDel').checked) {
    closeDlg('#dlgBkRemove');
    const ok = await confirmTyped('Delete the backed-up data?', `<p>Every version of “${esc(j.name)}” at <b>${esc(j.destText)}</b> will be deleted. This cannot be undone.</p>`, j.name, 'Delete backup');
    if (!ok) return;
    const x = await api('/api/backup/destroy', { id: j.id });
    if (x.error) toast(x.error, 6000); else { toast('Deleting the backup…'); bkPollSoon(); }
  } else {
    const x = await api('/api/backup/delete', { id: j.id });
    closeDlg('#dlgBkRemove');
    if (x.error) toast(x.error, 6000); else toast('Backup removed; its data stays at the destination. Removed backups (at the top) can add it back.', 6000);
    bkLoad();
  }
};

/* --- progress ------------------------------------------------------------------------- */
/* the running task's progress, drawn inside its backup's card (or at the top when it has none) */
function bkProgHtml(st, inCard) {
  const pct = st.bytesTotal ? Math.min(100, 100 * st.bytes / st.bytesTotal) : (st.filesTotal ? 100 * st.files / st.filesTotal : 0);
  const el = (Date.now() / 1000 - st.started) || 1;
  const rate = Math.max(0, st.bytes - (st.bytesBase || 0)) / el;     // speed of this run (a continued one starts ahead)
  const eta = rate > 0 && st.bytesTotal > st.bytes ? (st.bytesTotal - st.bytes) / rate : null;
  const msg = st.bytesTotal ? `${fmtDec(st.bytes)} of ${fmtDec(st.bytesTotal)} (${pct.toFixed(0)} %)` : (st.filesTotal ? `${(st.files || 0).toLocaleString()} of ${st.filesTotal.toLocaleString()}` : st.phase || '');
  const bits = [];
  if (st.filesTotal) bits.push(`${(st.files || 0).toLocaleString()} of ${st.filesTotal.toLocaleString()} files`);
  if (st.kind === 'backup') bits.push(`${fmtDec(st.uploaded || 0)} new data stored`);
  if (rate > 0 && st.bytes) bits.push(`${fmtDec(rate)}/s`);
  if (eta) bits.push(`about ${fmtDuration(eta)} left`);
  const title = inCard ? (st.kind === 'backup' ? '' : ({ restore: 'Restoring', check: 'Checking', forget: 'Deleting versions', destroy: 'Deleting the backup' }[st.kind] || '') + (st.kind === 'backup' ? '' : ' — ')) + (st.phase || '')
    : `${st.name || 'Backup'} — ${st.phase || ''}`;
  return `<div class="row"><b class="grow bk-prog-title">${esc(title)}</b>${inCard ? '' : `<button type="button" class="btn small bk-skip">${st.kind === 'backup' ? 'Skip this backup' : 'Cancel'}</button>`}</div>
    <div class="progress"><div class="bar" style="width:${pct.toFixed(1)}%"></div><span class="msg">${esc(msg)}</span></div>
    <div class="hint" style="margin-top:6px">${esc(bits.join(' · '))}</div>
    <div class="hint bk-cur">${esc(st.current || '')}</div>`;
}

function bkRenderState(st) {
  BK.lastState = st;
  const top = $('#bkRun');
  document.querySelectorAll('.bk-prog').forEach(el => { if (!st || !st.running || el.dataset.job !== st.job) { const l = el.querySelector('.bk-prog-live'); if (l) l.innerHTML = ''; } });
  if (!st || !st.running) { top.classList.add('hidden'); top.innerHTML = ''; return; }
  const slot = st.job ? document.querySelector(`.bk-prog[data-job="${CSS.escape(st.job)}"] .bk-prog-live`) : null;
  const mini = st.job ? document.querySelector(`.bk-mini[data-job="${CSS.escape(st.job)}"]`) : null;
  if (mini) {
    const pct = st.bytesTotal ? Math.min(100, 100 * st.bytes / st.bytesTotal) : (st.filesTotal ? 100 * st.files / st.filesTotal : 0);
    mini.querySelector('.bk-mini-bar span').style.width = pct.toFixed(1) + '%';
    mini.querySelector('.bk-mini-pct').textContent = (st.bytesTotal || st.filesTotal) ? `${Math.floor(pct)}%` : (st.phase || '…');
    mini.title = st.phase || '';
    const el = Math.max(1, Date.now() / 1000 - (st.started || Date.now() / 1000));
    const rate = Math.max(0, (st.bytes || 0) - (st.bytesBase || 0)) / el;
    const eta = rate > 0 && st.bytesTotal > st.bytes ? (st.bytesTotal - st.bytes) / rate : null;
    mini.querySelector('.bk-mini-size').textContent = st.bytesTotal ? `${fmtDec(st.bytes)} of ${fmtDec(st.bytesTotal)}` : (st.phase || '');
    mini.querySelector('.bk-mini-rate').textContent = [rate > 0 && st.bytes ? fmtDec(rate) + '/s' : '', eta ? fmtDuration(eta) + ' left' : ''].filter(Boolean).join(' · ');
  }
  if (slot) {
    slot.innerHTML = BK.details.has(st.job) ? bkProgHtml(st, true) : '';
    top.classList.add('hidden'); top.innerHTML = '';
  } else {
    top.innerHTML = bkProgHtml(st, false); top.classList.remove('hidden');
  }
}

/* each backup's own log, newest first, inside its Details */
/* folded behind "Log (n) ▸" until opened (remembered per backup while the app runs) */
function bkLogHtml(log, jid) {
  const rows = (log || []).slice().reverse();
  if (!rows.length) return '<div class="bk-log"><div class="hint">No log entries yet.</div></div>';
  const open = BK.logOpen.has(jid);
  const head = `<button type="button" class="bk-log-head bk-logtoggle" data-act="log">${open ? '▾' : '▸'} Log <span class="soft">(${rows.length})</span></button>`;
  if (!open) return `<div class="bk-log folded">${head}</div>`;
  return `<div class="bk-log">${head}${rows.map(e => `<div class="bk-ev ${esc(e.type)}"><span class="soft">${esc(new Date(e.t * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' }))}</span>  ${esc(e.msg)}</div>`).join('')}</div>`;
}
function bkRenderEvents(evs) {
  let reload = false;
  for (const e of evs) {
    if (e.type === 'done' || e.type === 'error') toast(e.msg, 6000);
    if (e.job && BK.details.has(e.job)) reload = true;
  }
  if (reload) { clearTimeout(BK.logTimer); BK.logTimer = setTimeout(bkLoad, 600); }    // the open log shows the new entries
}

async function bkPoll() {
  clearTimeout(BK.timer);
  if (BK.polling) return;            // one request at a time (tab switch + boot both start polling)
  BK.polling = true;
  let r;
  try { r = await api('/api/backup/events?since=' + BK.since); } finally { BK.polling = false; }
  if (!r.error) {
    if (r.seq < BK.since) BK.since = 0;
    if (r.events && r.events.length) bkRenderEvents(r.events);
    BK.since = r.seq;
    const was = BK.lastState && BK.lastState.running;
    bkRenderState(r.state);
    if (!was && r.state.running) bkLoad();          // a backup started (also by its schedule): redraw its card
    if (was && !r.state.running) { bkLoad(); if (BK.handle && $('#dlgRestore').open) bkVersions(true); }
  }
  const visible = !$('#tab-backup').classList.contains('hidden') || $('#dlgRestore').open;
  BK.timer = setTimeout(bkPoll, r.state && r.state.running ? 1000 : visible ? 4000 : 15000);
}
function bkPollSoon() { clearTimeout(BK.timer); BK.timer = setTimeout(bkPoll, 300); setTimeout(bkLoad, 600); }
document.addEventListener('click', e => { if (e.target.closest('.bk-skip')) bkSkip(); });
async function bkSkip() {
  const backup = BK.lastState && BK.lastState.kind === 'backup';
  await api('/api/backup/cancel', {});
  toast(backup ? 'Skipping this backup… the next scheduled one continues where it stopped.' : 'Stopping…', 5000);
}

/* --- destination form (job editor + Open a backup) -------------------------------------------------- */
function destFormHtml(p) {
  return `<div class="seg-tabs" id="${p}Kind">${DEST_KINDS.map(([k, t]) => `<button type="button" data-k="${k}">${t}</button>`).join('')}</div>
  <div data-for="folder" class="dfields">
    <div class="bk-drives" id="${p}Vols"></div>
    <div class="row"><input id="${p}Path" class="grow" placeholder="Folder, e.g. E:\\Backups or /media/me/Backup"><button type="button" class="btn" id="${p}Browse">Browse…</button>${p === 'bkD' ? `<button type="button" class="btn" id="${p}Format">Format a drive…</button>` : ''}</div>
    <p class="hint">Any folder: another drive, a USB drive (found again if its letter changes), a mapped network drive or \\\\server\\share, or the OneDrive / Dropbox / Google Drive folder on this computer (they upload it to the cloud).</p>
  </div>
  <div data-for="smb" class="dfields two">
    <label class="fld2">Server<input id="${p}SmbServer" placeholder="nas.local or 192.168.1.20"></label>
    <label class="fld2">Share<input id="${p}SmbShare" placeholder="backups"></label>
    <label class="fld2">Folder in the share (optional)<input id="${p}SmbPath" placeholder="DiskWorks"></label>
    <label class="fld2">Domain (optional)<input id="${p}SmbDomain"></label>
    <label class="fld2">User name<input id="${p}SmbUser" autocomplete="off"></label>
    <label class="fld2">Password<input id="${p}SmbPass" type="password" autocomplete="new-password" placeholder="(unchanged)"></label>
  </div>
  <div data-for="sftp" class="dfields two">
    <label class="fld2">Server<input id="${p}SftpHost" placeholder="server.example.com"></label>
    <label class="fld2">Port<input id="${p}SftpPort" type="number" value="22" min="1" max="65535"></label>
    <label class="fld2">User name<input id="${p}SftpUser" autocomplete="off"></label>
    <label class="fld2">Password (or key passphrase)<input id="${p}SftpPass" type="password" autocomplete="new-password" placeholder="(unchanged)"></label>
    <label class="fld2">Private key file (optional)<input id="${p}SftpKey" placeholder="~/.ssh/id_ed25519"></label>
    <label class="fld2">Folder on the server<input id="${p}SftpPath" placeholder="backups (relative to your home) or /srv/backups"></label>
    <p class="hint span2">The first connection remembers the server's identity; DiskWorks refuses to connect if it changes. <a href="#" id="${p}SftpForget">Forget the remembered identity</a></p>
  </div>
  <div data-for="s3" class="dfields two">
    <label class="fld2">Provider<select id="${p}S3Prov">${S3_PROVIDERS.map(([k, t]) => `<option value="${k}">${t}</option>`).join('')}</select></label>
    <label class="fld2">Region<input id="${p}S3Region" placeholder="us-east-1"></label>
    <label class="fld2 span2">Endpoint<input id="${p}S3Endpoint" placeholder="https://s3.us-east-1.amazonaws.com"></label>
    <label class="fld2">Bucket<input id="${p}S3Bucket"></label>
    <label class="fld2">Folder in the bucket (optional)<input id="${p}S3Prefix"></label>
    <label class="fld2">Access key ID<input id="${p}S3Access" autocomplete="off"></label>
    <label class="fld2">Secret access key<input id="${p}S3Secret" type="password" autocomplete="new-password" placeholder="(unchanged)"></label>
    <p class="hint span2">Works with Amazon S3, Backblaze B2, Wasabi, Cloudflare R2, MinIO and other S3-compatible storage. Create a key that may read, write, list and delete in this bucket only.</p>
  </div>
  <div class="row" style="margin-top:8px"><button type="button" class="btn small" id="${p}Test">Test connection</button><span id="${p}TestMsg" class="hint"></span></div>`;
}

function destFormWire(p, onKind) {
  const kindBox = $('#' + p + 'Kind');
  kindBox.onclick = e => { const b = e.target.closest('button'); if (b) { destSetKind(p, b.dataset.k); onKind && onKind(b.dataset.k); } };
  $('#' + p + 'Path').addEventListener('input', () => destDrives(p));
  if ($('#' + p + 'Format')) $('#' + p + 'Format').onclick = () => bkFormatOpen();
  $('#' + p + 'Browse').onclick = async () => {
    const r = await api('/api/backup/pick', { what: 'folder' });
    if (r.browser) toast('Type the folder path (the browser cannot open a folder picker)', 5000);
    else if (r.path) { $('#' + p + 'Path').value = r.path; destDrives(p); }
  };
  $('#' + p + 'S3Prov').onchange = e => {
    const pv = S3_PROVIDERS.find(x => x[0] === e.target.value);
    const reg = $('#' + p + 'S3Region').value || pv[3];
    $('#' + p + 'S3Region').value = reg;
    $('#' + p + 'S3Endpoint').value = pv[2].replace('{region}', reg);
  };
  $('#' + p + 'S3Region').onchange = () => { const pv = S3_PROVIDERS.find(x => x[0] === $('#' + p + 'S3Prov').value); if (pv && pv[2].includes('{region}')) $('#' + p + 'S3Endpoint').value = pv[2].replace('{region}', $('#' + p + 'S3Region').value || pv[3]); };
  $('#' + p + 'SftpForget').onclick = async e => {
    e.preventDefault();
    const r = await api('/api/backup/forgetkey', { host: $('#' + p + 'SftpHost').value, port: +$('#' + p + 'SftpPort').value || 22 });
    toast(r.ok ? 'Forgotten; the next connection remembers the new identity' : 'Nothing was remembered for that server');
  };
  $('#' + p + 'Test').onclick = async () => {
    const m = $('#' + p + 'TestMsg'); m.className = 'hint'; m.textContent = 'Connecting…';
    const d = destRead(p);
    const r = await api('/api/backup/test', { dest: d.dest, secret: d.secret, id: BK.edit && BK.edit.id });
    if (r.error) { m.className = 'error small'; m.textContent = r.error; return; }
    const bits = ['Connected, can write and read'];
    if (r.space && r.space.total) bits.push(`${fmtDec(r.space.free)} free of ${fmtDec(r.space.total)}`);
    if (r.fingerprint) bits.push(`server key ${r.fingerprint}`);
    if (r.stores && r.stores.length) bits.push(`backups here: ${r.stores.join(', ')}`);
    m.className = 'good small'; m.textContent = bits.join(' · ');
  };
}

function destSetKind(p, k) {
  $$('#' + p + 'Kind button').forEach(b => b.classList.toggle('on', b.dataset.k === k));
  $$(`#${p}Kind ~ .dfields`).forEach(d => d.classList.toggle('hidden', d.dataset.for !== k));
  $('#' + p + 'Kind').dataset.kind = k;
}

function destFill(p, d, hasSecret) {
  d = d || { kind: 'folder' };
  ['SmbPass', 'SftpPass', 'S3Secret'].forEach(id => { $('#' + p + id).placeholder = hasSecret ? '(unchanged)' : ''; });
  destSetKind(p, d.kind || 'folder');
  const v = (id, x) => { $('#' + p + id).value = x ?? ''; };
  v('Path', d.kind === 'folder' ? d.path : '');
  v('SmbServer', d.server); v('SmbShare', d.share); v('SmbPath', d.kind === 'smb' ? d.path : ''); v('SmbDomain', d.domain); v('SmbUser', d.kind === 'smb' ? d.user : ''); v('SmbPass', '');
  v('SftpHost', d.host); v('SftpPort', d.port || 22); v('SftpUser', d.kind === 'sftp' ? d.user : ''); v('SftpPass', ''); v('SftpKey', d.keyFile); v('SftpPath', d.kind === 'sftp' ? d.path : '');
  v('S3Prov', d.provider || 'aws'); v('S3Region', d.region || ''); v('S3Endpoint', d.endpoint || ''); v('S3Bucket', d.bucket); v('S3Prefix', d.prefix); v('S3Access', d.accessKey); v('S3Secret', '');
  if (d.kind !== 's3' || !d.endpoint) $('#' + p + 'S3Prov').dispatchEvent(new Event('change'));
  $('#' + p + 'TestMsg').textContent = '';
  destDrives(p);
}

/* one button per mounted external drive; the chosen one is highlighted */
function destDrives(p) {
  const vols = (BK.ov && BK.ov.volumes || []).filter(x => x.removable && !x.system);
  const box = $('#' + p + 'Vols');
  const cur = $('#' + p + 'Path').value.toLowerCase();
  const under = r => { const rr = r.toLowerCase().replace(/[\\/]+$/, ''); return cur === rr || cur.startsWith(rr + '\\') || cur.startsWith(rr + '/'); };
  box.innerHTML = vols.length ? vols.map(x => {
    const used = x.size && x.free != null ? Math.max(0, Math.min(100, 100 * (x.size - x.free) / x.size)) : null;
    return `<button type="button" class="bk-drive${cur && under(x.root) ? ' on' : ''}" data-root="${esc(x.root)}" title="${esc((x.disk || '') + ' ' + (x.fs || ''))}">
      <span class="bk-drive-ico">🖴</span>
      <span class="grow"><b>${esc(x.label || 'USB drive')}</b><span class="hint">${esc(x.root)}${x.fs ? ' · ' + esc(String(x.fs).toUpperCase()) : ''}</span>
      ${used != null ? `<span class="bk-drive-bar"><span style="width:${used.toFixed(0)}%"></span></span><span class="hint">${fmtDec(x.free)} free of ${fmtDec(x.size)}</span>` : ''}</span></button>`;
  }).join('') : '<p class="hint">No external drive is connected. Plug one in, or choose any folder below.</p>';
  box.onclick = e => {
    const b = e.target.closest('.bk-drive'); if (!b) return;
    $('#' + p + 'Path').value = b.dataset.root.replace(/[\\/]$/, '') + (b.dataset.root.includes('\\') ? '\\Backups' : '/Backups');
    if (p === 'bkD') { $('#bkEdConnect').checked = true; bkEdSync(); }     // an external drive: back up when it is plugged in
    destDrives(p);
  };
}

function destRead(p) {
  const k = $('#' + p + 'Kind').dataset.kind || 'folder';
  const g = id => $('#' + p + id).value.trim();
  if (k === 'folder') return { dest: { kind: 'folder', path: g('Path') }, secret: '' };
  if (k === 'smb') return { dest: { kind: 'smb', server: g('SmbServer'), share: g('SmbShare'), path: g('SmbPath'), domain: g('SmbDomain'), user: g('SmbUser') }, secret: $('#' + p + 'SmbPass').value };
  if (k === 'sftp') return { dest: { kind: 'sftp', host: g('SftpHost'), port: +g('SftpPort') || 22, user: g('SftpUser'), keyFile: g('SftpKey'), path: g('SftpPath') }, secret: $('#' + p + 'SftpPass').value };
  return { dest: { kind: 's3', provider: g('S3Prov'), region: g('S3Region'), endpoint: g('S3Endpoint'), bucket: g('S3Bucket'), prefix: g('S3Prefix'), accessKey: g('S3Access') }, secret: $('#' + p + 'S3Secret').value };
}

/* --- job editor ------------------------------------------------------------------------------------ */
/* The defaults: hourly, and when the drive is connected; every backup for 24 hours, daily ones
   for a month, weekly ones for as long as there is room (the oldest go when the drive is full). */
const BK_DEFAULTS = { compression: 'standard', schedule: { freq: 'hourly', every: 1, at: '12:00', day: 0, onConnect: true },
                retention: { hours: 24, days: 30, weeks: -1, months: 0, maxVersions: 0 }, thinWhenFull: true, verify: true, notify: true };

function bkEdit(j) {
  const ov = BK.ov || {};
  BK.edit = j ? JSON.parse(JSON.stringify(j)) : {
    name: '', sources: [], dest: { kind: 'folder' }, schedule: { ...BK_DEFAULTS.schedule }, retention: { ...BK_DEFAULTS.retention },
    thinWhenFull: true, encrypt: false, verify: true, notify: true, enabled: true, excludes: (ov.excludes || []).slice(), compression: 'standard',
  };
  $('#bkEdAdv').classList.add('hidden'); $('#bkEdAdvBtn').textContent = 'Advanced ▸';
  const e = BK.edit;
  $('#bkEdTitle').textContent = j ? `Edit “${j.name}”` : 'New backup';
  $('#bkEdName').value = e.name;
  bkRenderSources();
  destFill('bkD', e.dest, e.hasSecret);
  $('#bkEdFreq').value = e.schedule.freq === 'hourly' ? 'hourly:' + (e.schedule.every || 1) : e.schedule.freq;
  $('#bkEdAt').value = e.schedule.at || '12:00';
  $('#bkEdDay').value = e.schedule.day || 0;
  $('#bkEdConnect').checked = !!e.schedule.onConnect;
  const R = e.retention || {};
  $('#bkEdHours').value = R.hours ?? 24; $('#bkEdDays').value = R.days ?? 30;
  $('#bkEdWeeks').value = [...$('#bkEdWeeks').options].some(o => +o.value === +(R.weeks ?? -1)) ? String(R.weeks ?? -1) : '52';
  $('#bkEdFull').checked = e.thinWhenFull !== false;
  $('#bkEdComp').value = e.compression || 'standard';
  $('#bkEdMaxGB').value = e.maxBytes ? +(e.maxBytes / 1e9).toFixed(1) : '';
  $('#bkEdMonths').value = String(R.months ?? 0); $('#bkEdMax').value = R.maxVersions || '';
  $('#bkEdEncrypt').checked = !!e.encrypt;
  $('#bkEdEncrypt').disabled = !!(j && j.state && j.state.versions) || !ov.crypto;
  $('#bkEdPw').value = ''; $('#bkEdPw2').value = '';
  $('#bkEdPw').placeholder = j && j.hasPassword ? '(unchanged)' : '';
  $('#bkEdPw2').placeholder = j && j.hasPassword ? '(unchanged)' : '';
  $('#bkEdVerify').checked = e.verify !== false;
  $('#bkEdNotify').checked = e.notify !== false;
  $('#bkEdSnap').checked = !!e.snapshot; bkSnapSync(); bkMethod();
  $('#bkEdExcl').value = (e.excludes || []).join('\n');
  $('#bkEdErr').classList.add('hidden');
  bkEdSync();
  openDlg('#dlgBackup');
}

function bkEdSync() {
  const f = $('#bkEdFreq').value;
  $('#bkEdAtBox').classList.toggle('hidden', !(f === 'daily' || f === 'weekly'));
  $('#bkEdDayBox').classList.toggle('hidden', f !== 'weekly');
  const folder = ($('#bkDKind').dataset.kind || 'folder') === 'folder';
  $('#bkEdConnectBox').classList.toggle('hidden', !folder);
  $('#bkEdPwBox').classList.toggle('hidden', !$('#bkEdEncrypt').checked);
  const hasImg = BK.edit && BK.edit.sources.some(s => s.type === 'image');
  $('#bkEdImgNote').classList.toggle('hidden', !hasImg);
  $('#bkEdMonthsBox').classList.toggle('hidden', $('#bkEdWeeks').value === '-1');
  bkSummary();
}
['#bkEdFreq', '#bkEdEncrypt', '#bkEdComp', '#bkEdWeeks', '#bkEdConnect', '#bkEdFull', '#bkEdMonths', '#bkEdDay', '#bkEdAt'].forEach(s => $(s).addEventListener('change', bkEdSync));
['#bkEdHours', '#bkEdDays', '#bkEdMax', '#bkEdMaxGB'].forEach(s => $(s).addEventListener('input', bkEdSync));

function bkEdForm() {
  const f = $('#bkEdFreq').value;
  return {
    schedule: { freq: f.startsWith('hourly') ? 'hourly' : f, every: f.startsWith('hourly') ? +f.split(':')[1] : 1, at: $('#bkEdAt').value || '12:00',
                day: +$('#bkEdDay').value, onConnect: $('#bkEdConnect').checked },
    retention: { hours: +$('#bkEdHours').value || 0, days: +$('#bkEdDays').value || 0, weeks: +$('#bkEdWeeks').value,
                 months: $('#bkEdWeeks').value === '-1' ? 0 : +$('#bkEdMonths').value, maxVersions: +$('#bkEdMax').value || 0 },
    thinWhenFull: $('#bkEdFull').checked,
    maxBytes: Math.round((+$('#bkEdMaxGB').value || 0) * 1e9),
    compression: $('#bkEdComp').value,
  };
}

/* the one-line description under "How it runs" */
function bkSummary() {
  const x = bkEdForm(), sc = x.schedule, R = x.retention;
  const days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
  const folder = ($('#bkDKind').dataset.kind || 'folder') === 'folder';
  let when = sc.freq === 'hourly' ? (sc.every === 1 ? 'Every hour' : `Every ${sc.every} hours`)
    : sc.freq === 'daily' ? `Every day at ${sc.at}` : sc.freq === 'weekly' ? `Every ${days[sc.day]} at ${sc.at}` : 'Only when you click Back up now';
  if (folder && sc.onConnect) when += sc.freq === 'manual' ? ', or when the drive is connected' : ', and when the drive is connected';
  const keep = [];
  if (R.hours) keep.push(`every backup for ${R.hours === 24 ? '24 hours' : R.hours + ' hours'}`);
  if (R.days) keep.push(`daily ones for ${R.days === 30 ? 'a month' : R.days + ' days'}`);
  if (R.weeks === -1) keep.push('weekly ones for as long as there is room');
  else if (R.weeks) keep.push(`weekly ones for ${R.weeks === 52 ? 'a year' : R.weeks + ' weeks'}`);
  if (R.weeks !== -1 && R.months) keep.push(R.months === -1 ? 'monthly ones forever' : `monthly ones for ${R.months} months`);
  let txt = `${when}. Keeps ${keep.length ? keep.join(', ').replace(/, ([^,]*)$/, ' and $1') : 'only the newest backup'}`;
  if (R.maxVersions) txt += ` (at most ${R.maxVersions})`;
  txt += '.';
  if (x.compression !== 'standard') txt += x.compression === 'smaller' ? ' Smaller compression.' : ' Smallest compression (slow).';
  if (x.maxBytes) txt += ` Uses at most ${fmtDec(x.maxBytes)} on the destination.`;
  if (x.thinWhenFull) txt += ' When the drive is full, the oldest go first.';
  if ($('#bkEdEncrypt').checked) txt += ' Encrypted.';
  $('#bkEdSummary').textContent = txt;
  const T = BK_DEFAULTS, same = sc.freq === T.schedule.freq && sc.every === T.schedule.every && (!folder || sc.onConnect === T.schedule.onConnect)
    && R.hours === T.retention.hours && R.days === T.retention.days && R.weeks === T.retention.weeks && R.maxVersions === 0 && x.thinWhenFull && !x.maxBytes && x.compression === 'standard';
  $('#bkEdCustom').classList.toggle('hidden', same);
}

$('#bkEdAdvBtn').onclick = () => {
  const adv = $('#bkEdAdv'); adv.classList.toggle('hidden');
  $('#bkEdAdvBtn').textContent = adv.classList.contains('hidden') ? 'Advanced ▸' : 'Advanced ▾';
};
$('#bkEdReset').onclick = () => {
  const T = BK_DEFAULTS;
  $('#bkEdFreq').value = 'hourly:1'; $('#bkEdConnect').checked = true;
  $('#bkEdHours').value = T.retention.hours; $('#bkEdDays').value = T.retention.days; $('#bkEdWeeks').value = '-1';
  $('#bkEdMonths').value = '0'; $('#bkEdMax').value = ''; $('#bkEdFull').checked = true; $('#bkEdMaxGB').value = ''; $('#bkEdComp').value = 'standard';
  $('#bkEdVerify').checked = true; $('#bkEdNotify').checked = true;
  bkEdSync(); toast('Defaults restored');
};

function bkAutoName(e, dest) {
  const src = e.sources[0];
  const what = !src ? 'Backup' : src.type === 'image' ? (src.label || 'Drive image') : (src.label || src.path.split(/[\\/]/).filter(Boolean).pop() || src.path);
  const more = e.sources.length - 1;
  return `${what}${more > 0 ? ` and ${more} more` : ''}`.slice(0, 60);      // named after what it backs up
}

function bkRenderSources() {
  const e = BK.edit;
  $('#bkEdSources').innerHTML = e.sources.length ? e.sources.map((s, i) => `<div class="bk-src"><span class="bk-src-ico">${s.type === 'image' ? '💽' : '📁'}</span>
      <span class="grow"><b>${esc(s.type === 'image' ? 'Drive image: ' + (s.label || '') : (s.label || s.path))}</b><span class="hint">${esc(s.type === 'image' ? 'every sector of the ' + (s.partNumber ? 'partition' : 'drive') + ' (' + fmtDec(s.size) + '); unchanged parts are not stored again' : s.path)}</span></span>
      <button type="button" class="icon-btn" data-rm="${i}" title="Remove">✕</button></div>`).join('')
    : '<p class="hint">Nothing chosen yet.</p>';
  const ov = BK.ov || {};
  $('#bkEdPlaces').innerHTML = (ov.places || []).map(p => `<button type="button" class="chip" data-path="${esc(p.path)}" title="${esc(p.path)}">+ ${esc(p.label)}</button>`).join('');
  $('#bkEdVol').innerHTML = '<option value="">Add a drive (all its files)…</option>' + (ov.volumes || []).map(v => `<option value="${esc(v.root)}">${esc(v.root)}${v.label ? ' ' + esc(v.label) : ''} · ${esc(v.disk || '')}${v.size ? ' · ' + fmtDec(v.size) : ''}</option>`).join('');
  $('#bkEdImg').innerHTML = '<option value="">Add a drive image (every sector)…</option>' + (ov.disks || []).map(d =>
    `<option value="${esc(d.id)}|">${esc(d.name)} · ${esc(d.model || '')} · ${fmtDec(d.size)} (whole drive)</option>` +
    (d.partitions || []).map(p => `<option value="${esc(d.id)}|${p.number}">&nbsp;&nbsp;${esc(d.name)} partition ${p.number}${p.letter ? ' (' + esc(p.letter) + ':)' : ''}${p.label ? ' ' + esc(p.label) : ''} · ${esc(p.fs || '')} · ${fmtDec(p.size)}</option>`).join('')).join('');
  bkEdSync();
  bkMethod();
}

function bkAddPath(path, label) {
  path = (path || '').trim(); if (!path) return;
  const e = BK.edit;
  if (e.sources.some(s => s.type === 'path' && s.path === path)) return;
  e.sources.push({ type: 'path', path, label: label || '' });
  bkRenderSources();
}
$('#bkEdSources').addEventListener('click', e => { const b = e.target.closest('[data-rm]'); if (b) { BK.edit.sources.splice(+b.dataset.rm, 1); bkRenderSources(); } });
$('#bkEdPlaces').addEventListener('click', e => { const b = e.target.closest('.chip'); if (b) bkAddPath(b.dataset.path, b.textContent.replace(/^\+ /, '')); });
$('#bkEdAddFolder').onclick = async () => { const r = await api('/api/backup/pick', { what: 'folder' }); if (r.browser) { $('#bkEdTyped').focus(); toast('Type a path and press Add', 4000); } else if (r.path) bkAddPath(r.path); };
$('#bkEdAddFiles').onclick = async () => { const r = await api('/api/backup/pick', { what: 'file' }); if (r.browser) { $('#bkEdTyped').focus(); toast('Type a path and press Add', 4000); } else (r.paths || []).forEach(p => bkAddPath(p)); };
$('#bkEdAddTyped').onclick = () => { bkAddPath($('#bkEdTyped').value); $('#bkEdTyped').value = ''; };
$('#bkEdTyped').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); $('#bkEdAddTyped').click(); } });
$('#bkEdVol').onchange = e => { const v = (BK.ov.volumes || []).find(x => x.root === e.target.value); if (v) bkAddPath(v.root, `${v.root}${v.label ? ' ' + v.label : ''}`); e.target.value = ''; };
$('#bkEdImg').onchange = e => {
  const [did, pn] = e.target.value.split('|'); e.target.value = '';
  const d = (BK.ov.disks || []).find(x => x.id === did); if (!d) return;
  const p = pn ? d.partitions.find(x => String(x.number) === pn) : null;
  if (d.system && !p) toast('Backing up the drive Windows / the system runs from works, but files that change while it is read may be inconsistent; prefer backing up its files.', 8000);
  BK.edit.sources.push({ type: 'image', disk: d.id, serial: d.serial, model: d.model, size: p ? p.size : d.size, number: d.number,
                         partNumber: p ? p.number : null, label: p ? `${d.name} partition ${p.number}${p.label ? ' ' + p.label : ''}` : `${d.name} ${d.model || ''}`.trim() });
  bkRenderSources();
};

$('#bkEdSave').onclick = async () => {
  const e = BK.edit;
  const d = destRead('bkD');
  e.dest = d.dest;
  e.name = $('#bkEdName').value.trim() || bkAutoName(e, d.dest);
  const x = bkEdForm();
  e.schedule = { ...x.schedule, onConnect: x.schedule.onConnect && d.dest.kind === 'folder' };
  e.retention = x.retention; e.thinWhenFull = x.thinWhenFull; e.maxBytes = x.maxBytes; e.compression = x.compression;
  e.encrypt = $('#bkEdEncrypt').checked; e.verify = $('#bkEdVerify').checked; e.notify = $('#bkEdNotify').checked; e.snapshot = $('#bkEdSnap').checked;
  e.excludes = $('#bkEdExcl').value.split('\n').map(x => x.trim()).filter(Boolean);
  const err = m => { $('#bkEdErr').textContent = m; $('#bkEdErr').classList.remove('hidden'); };
  const pw = $('#bkEdPw').value;
  if (e.encrypt && (pw || !e.hasPassword)) {
    if (pw.length < 8) return err('Use a password of at least 8 characters for the encrypted backup.');
    if (pw !== $('#bkEdPw2').value) return err('The two passwords are different.');
  }
  const job = { ...e, secret: d.secret || undefined, password: e.encrypt && pw ? pw : undefined };
  const btn = $('#bkEdSave'); btn.disabled = true;
  const r = await api('/api/backup/save', { job });
  btn.disabled = false;
  if (r.error) return err(r.error);
  closeDlg('#dlgBackup');
  toast(e.id ? 'Backup saved' : (e.schedule.freq === 'manual' ? 'Backup created' : 'Backup created. The first backup starts in 3 minutes (or click Back up now).'), 6000);
  await bkLoad();
};

/* --- snapshots (Windows VSS, Linux LVM): one approval installs a small elevated tool ------------------------ */
function bkSnapSync() {
  const v = (BK.ov && BK.ov.snap) || {};
  $('#bkEdSnapRow').classList.toggle('hidden', !v.supported);
  const what = v.kind === 'vss' ? 'a Windows shadow copy (VSS) of the drive' : 'an LVM snapshot of the volume';
  const where = v.kind === 'vss' ? 'Local NTFS drives.' : 'Folders on LVM volumes with free space in their volume group; anything else is copied plainly.';
  $('#bkEdSnapLabel').textContent = v.kind === 'vss' ? 'Use a snapshot (VSS), so files that are in use are included' : 'Use a snapshot (LVM), so files are copied as they were at one moment';
  $('#bkEdSnapHint').innerHTML = `Each backup reads ${what}: nothing is skipped because it is open, nothing is copied half-written. ${where} ` + (v.installed
    ? 'Approved on this computer. <a href="#" id="bkSnapRemove">Remove the approval</a>'
    : 'Administrator approval is asked once; after that, scheduled backups use it without asking.');
}
/* which method each folder of this backup would get, and why, before it runs */
async function bkMethod() {
  const box = $('#bkEdMethod'); if (!box) return;
  const v = (BK.ov && BK.ov.snap) || {};
  const paths = ((BK.edit && BK.edit.sources) || []).filter(s => s.type !== 'image' && s.path).map(s => s.path);
  if (!v.supported || !paths.length) { box.innerHTML = ''; return; }
  if (!$('#bkEdSnap').checked) { box.innerHTML = 'Method: <b>Plain copy</b> (open files may be skipped; files that change while copied are reported)'; return; }
  const my = BK.methodSeq = (BK.methodSeq || 0) + 1;
  const r = await api('/api/backup/snap/method', { paths });
  if (my !== BK.methodSeq || r.error) return;
  const seen = new Set(); const rows = [];
  for (const m of r.methods) { if (seen.has(m.volume)) continue; seen.add(m.volume);
    rows.push(`${esc(m.volume)}: <b>${esc(m.name)}</b>${m.why ? ' — ' + esc(m.why) : ''}`); }
  box.innerHTML = 'Method: ' + rows.join('<br>');
}
$('#bkEdSnap').addEventListener('change', async e => {
  const box = e.target;
  if (box.checked && !(BK.ov.snap || {}).installed) {
    box.disabled = true; toast('Approve the administrator prompt (once)…', 8000);
    const r = await api('/api/backup/snap/install', {});
    box.disabled = false;
    if (r.error) { box.checked = false; toast(r.error, 9000); bkMethod(); return; }
    BK.ov.snap = { ...BK.ov.snap, installed: true }; bkSnapSync();
    toast('Approved. Backups with this option now use a snapshot.', 6000);
  }
  bkMethod();
});
$('#bkEdSnapHint').addEventListener('click', async e => {
  if (e.target.id !== 'bkSnapRemove') return;
  e.preventDefault();
  if ($('#bkEdSnap').checked) { toast('Untick the option first (and in any other backup that uses it).', 6000); return; }
  if (!confirm('Remove the approval?\n\nThe snapshot tool is deleted from this computer. Backups are plain copies again.')) return;
  const r = await api('/api/backup/snap/remove', {});
  if (r.error) { toast(r.error, 8000); return; }
  BK.ov.snap = { ...BK.ov.snap, installed: false }; bkSnapSync(); toast('Removed');
});

/* --- skip list: pick files or a folder instead of typing them ------------------------------------------------ */
async function bkExclPick(what) {
  const r = await api('/api/backup/pick', { what });
  if (r.error) { toast(r.error, 6000); return; }
  if (r.browser) { toast('Type the full path of what to skip in the box, one per line.', 6000); return; }
  const picked = r.paths || (r.path ? [r.path] : []);
  if (!picked.length) return;
  const norm = p => String(p).replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
  const tops = ((BK.edit && BK.edit.sources) || []).filter(s => s.type !== 'image' && s.path).map(s => norm(s.path));
  const lines = $('#bkEdExcl').value.split('\n').map(x => x.trim()).filter(Boolean);
  const have = new Set(lines.map(norm));
  let added = 0, outside = 0, whole = 0;
  for (const p of picked) {
    const n = norm(p);
    if (tops.includes(n)) { whole++; continue; }
    if (!tops.some(t => n.startsWith(t + '/') || t === '')) { outside++; continue; }
    if (have.has(n)) continue;
    lines.push(p); have.add(n); added++;
  }
  $('#bkEdExcl').value = lines.join('\n');
  const msg = [];
  if (added) msg.push(`${added} added to the skip list`);
  if (outside) msg.push(`${outside} not added: ${outside === 1 ? 'it is' : 'they are'} not inside anything this backup covers`);
  if (whole) msg.push('to leave out everything in a folder you back up, remove that folder from the backup instead');
  toast(msg.join('; ') || 'Already on the list', outside || whole ? 8000 : 3500);
}
$('#bkEdExclFiles').onclick = () => bkExclPick('file');
$('#bkEdExclFolder').onclick = () => bkExclPick('folder');

/* --- restore -------------------------------------------------------------------------------------------- */
async function bkOpenRestore(handle, label) {
  BK.handle = handle; BK.sid = null; BK.src = -1; BK.path = ''; BK.sel.clear(); BK.versions = [];
  $('#bkRsAdopt').classList.toggle('hidden', !handle.startsWith('open:'));
  $('#bkRsTitle').textContent = `Restore from “${label}”`;
  $('#bkRsVers').innerHTML = '<p class="hint">Loading the versions…</p>';
  $('#bkRsBrowse').innerHTML = '';
  $('#bkRsErr').classList.add('hidden');
  openDlg('#dlgRestore');
  await bkVersions(true);
}

async function bkVersions(refresh) {
  const r = await api('/api/backup/versions', { handle: BK.handle, refresh });
  if (r.error) { $('#bkRsVers').innerHTML = `<div class="error">${esc(r.error)}</div>`; return; }
  BK.versions = r.versions;
  if (!BK.sid || !r.versions.some(v => v.id === BK.sid)) BK.sid = r.versions[0] && r.versions[0].id;
  bkRenderVersions();
  if (BK.sid) bkBrowse(BK.src, BK.path);
}

function bkRenderVersions() {
  $('#bkRsVers').innerHTML = BK.versions.length ? BK.versions.map(v => {
    const s = v.stats || {};
    return `<div class="bk-ver${v.id === BK.sid ? ' on' : ''}" data-sid="${esc(v.id)}">
      <button class="bk-lock ${v.pinned ? 'locked' : ''}" data-pin="${esc(v.id)}" title="${v.pinned ? 'Locked: never removed when old versions are thinned. Click to unlock.' : 'Lock this version so it is never removed'}">${lockIcon(v.pinned ? 'closed' : 'open')}</button>
      <span class="grow"><b>${esc(dateTime(v.ts))}</b><span class="hint">${s.files != null ? `${s.files.toLocaleString()} files · ${fmtDec(s.bytes)}` : ''}${s.uploaded != null ? ` · ${fmtDec(s.uploaded)} new` : ''}${v.host ? ' · ' + esc(v.host) : ''}</span></span>
      <button class="icon-btn small" data-del="${esc(v.id)}" title="Delete this version">🗑</button></div>`;
  }).join('') : '<p class="hint">No versions yet.</p>';
}

$('#bkRsVers').addEventListener('click', async e => {
  const pin = e.target.closest('[data-pin]');
  if (pin) {
    const v = BK.versions.find(x => x.id === pin.dataset.pin);
    const r = await api('/api/backup/pin', { handle: BK.handle, sid: v.id, on: !v.pinned });
    if (r.error) toast(r.error, 6000); else { v.pinned = !v.pinned; bkRenderVersions(); }
    return;
  }
  const del = e.target.closest('[data-del]');
  if (del) {
    const v = BK.versions.find(x => x.id === del.dataset.del);
    if (BK.versions.length === 1) { toast('This is the only version; remove the backup job instead.', 5000); return; }
    if (!confirm(`Delete the version from ${dateTime(v.ts)}?\n\nIts files stay in the other versions that have them.`)) return;
    const r = await api('/api/backup/forget', { handle: BK.handle, sids: [v.id] });
    if (r.error) toast(r.error, 6000); else { toast('Deleting…'); bkPollSoon(); }
    return;
  }
  const row = e.target.closest('.bk-ver');
  if (row) { BK.sid = row.dataset.sid; BK.sel.clear(); bkRenderVersions(); bkBrowse(BK.src, BK.path); }
});

async function bkBrowse(src, path) {
  const r = await api('/api/backup/browse', { handle: BK.handle, sid: BK.sid, src, path });
  if (r.error) { $('#bkRsBrowse').innerHTML = `<div class="error">${esc(r.error)}</div>`; return; }
  if (src >= 0 && !r.items) return bkBrowse(-1, '');
  BK.src = src; BK.path = path; BK.browse = r;
  BK.srcInfo = BK.srcInfo || {};
  if (src < 0) { BK.srcInfo = {}; r.sources.forEach(s => { BK.srcInfo[s.index] = s; }); } else BK.srcInfo[src] = r.source;
  const crumbs = ['<a href="#" data-go="-1|">All</a>'];
  if (src >= 0) {
    crumbs.push(`<a href="#" data-go="${src}|">${esc(r.source.label || r.source.path)}</a>`);
    let acc = '';
    for (const part of path.split('/').filter(Boolean)) { acc = acc ? acc + '/' + part : part; crumbs.push(`<a href="#" data-go="${src}|${esc(acc)}">${esc(part)}</a>`); }
  }
  let rows;
  if (src < 0) {
    rows = r.sources.map(s => ({ key: `${s.index}|`, name: s.label || s.path, sub: s.type === 'image' ? 'drive image' : s.path, type: 'src', size: s.size, src: s.index, path: '' }));
  } else {
    rows = r.items.map(it => ({ key: `${src}|${it.path}`, name: it.name, type: it.type, size: it.size, count: it.count, mtime: it.mtime, src, path: it.path }));
  }
  $('#bkRsBrowse').innerHTML = `<div class="crumbs">${crumbs.join(' <span class="soft">›</span> ')}</div>
    <div class="bk-items">${rows.map(x => `<label class="bk-item" data-key="${esc(x.key)}">
      <input type="checkbox" ${BK.sel.has(x.key) ? 'checked' : ''}>
      <span class="bk-ico">${x.type === 'd' || x.type === 'src' ? '📁' : x.type === 'i' ? '💽' : x.type === 'l' ? '↪' : '📄'}</span>
      <span class="grow bk-iname" ${x.type === 'd' || x.type === 'src' ? 'data-open="1"' : ''}>${esc(x.name)}${x.sub ? `<span class="hint"> ${esc(x.sub)}</span>` : ''}</span>
      <span class="hint num">${x.type === 'd' ? (x.count || 0).toLocaleString() + (x.count === 1 ? ' file · ' : ' files · ') : ''}${x.size != null ? fmtDec(x.size) : ''}</span>
      <span class="hint num">${x.mtime ? new Date(x.mtime * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' }) : ''}</span></label>`).join('') || '<p class="hint">Empty folder.</p>'}</div>`;
  bkSelSync();
}

$('#bkRsBrowse').addEventListener('click', e => {
  const go = e.target.closest('[data-go]');
  if (go) { e.preventDefault(); const [s, ...p] = go.dataset.go.split('|'); bkBrowse(+s, p.join('|')); return; }
  const open = e.target.closest('[data-open]');
  if (open) {
    e.preventDefault();
    const key = open.closest('.bk-item').dataset.key; const [s, ...p] = key.split('|');
    bkBrowse(+s, p.join('|'));
  }
});
$('#bkRsBrowse').addEventListener('change', e => {
  const it = e.target.closest('.bk-item'); if (!it) return;
  const key = it.dataset.key;
  if (e.target.checked) BK.sel.set(key, { src: +key.split('|')[0], path: key.split('|').slice(1).join('|') }); else BK.sel.delete(key);
  bkSelSync();
});
function bkSelSync() {
  const n = BK.sel.size;
  $('#bkRsGo').disabled = !n;
  $('#bkRsGo').textContent = n ? `Restore ${n} item${n === 1 ? '' : 's'}` : 'Restore';
  const tf = $('#bkRsTarget').value === 'folder';
  $('#bkRsFolderBox').classList.toggle('hidden', !tf);
  $('#bkRsDisk').classList.toggle('hidden', !bkSelImage());
}
/* The one selected item, when it is a drive image (the image's source row or its .img inside). */
function bkSelImage() {
  if (BK.sel.size !== 1) return null;
  const v = [...BK.sel.values()][0];
  const s = (BK.srcInfo || {})[v.src];
  return s && s.type === 'image' ? { src: v.src, ...s } : null;
}

/* --- a drive image straight onto a drive (no .img file in between) ------------------------------------------ */
$('#bkRsDisk').onclick = async () => {
  const img = bkSelImage(); if (!img) return;
  const r = await api('/api/image/targets');
  if (r.error) { toast(r.error, 6000); return; }
  BK.rd = { img, pick: null, targets: r.targets };
  const isPart = !!img.part;
  $('#bkRdWhat').textContent = isPart
    ? `“${img.label}” is the image of one partition (${fmtBytes(img.size)}). Choose the partition to put it into; that partition is erased, the rest of its drive is not touched.`
    : `“${img.label}” is the image of a whole drive (${fmtBytes(img.size)}). Choose the drive to put it onto; everything on that drive is erased.`;
  const rows = [];
  for (const t of r.targets) {
    if (isPart) {
      for (const p of t.partitions) rows.push({ key: `${t.id}|${p.id}`, t, p, size: p.size, dis: t.system ? 'on the drive that runs this computer' : p.size < img.size ? 'too small' : '',
        title: `${t.name} partition ${p.number}${p.letter ? ' (' + p.letter + ':)' : ''} · ${p.title || ''}`, sub: `${fmtBytes(p.size)} · ${fsName(p.fs) || 'no file system'} · on ${t.model || 'disk'}` });
    } else {
      rows.push({ key: `${t.id}|`, t, size: t.size, dis: t.system ? 'runs this computer' : t.size < img.size ? 'too small' : '',
        title: `${t.name} · ${t.model || 'disk'}`, sub: `${fmtBytes(t.size)} · ${t.bus || ''}${t.removable ? ' · removable' : ' · internal disk: check twice'}${t.letters?.length ? ' · ' + t.letters.join(' ') : ''}` });
    }
  }
  BK.rd.rows = rows;
  $('#bkRdList').innerHTML = rows.length ? `<div class="targets">${rows.map(x => `<label class="target ${x.dis ? 'dis' : ''}">
      <input type="radio" name="bkRdT" value="${esc(x.key)}" ${x.dis ? 'disabled' : ''}>
      <span class="tmain"><b>${esc(x.title)}</b><span class="hint">${esc(x.sub)}${x.dis ? ' · ' + esc(x.dis) : ''}</span></span></label>`).join('')}</div>`
    : `<p class="hint">${isPart ? 'No partitions found. Create one at least as large as the image on the Disks tab first.' : 'No drives found.'}</p>`;
  $('#bkRdErr').classList.add('hidden'); $('#bkRdGo').disabled = true;
  openDlg('#dlgBkDisk');
};
$('#bkRdList').addEventListener('change', e => { if (e.target.name === 'bkRdT') { BK.rd.pick = e.target.value; $('#bkRdGo').disabled = false; } });
$('#bkRdGo').onclick = async () => {
  const x = BK.rd.rows.find(q => q.key === BK.rd.pick); if (!x) return;
  if (S.status?.helper?.state !== 'ready') { toast('Unlock first: writing to a drive needs administrator rights.', 4000); $('#helperPill').click(); return; }
  const img = BK.rd.img, ver = BK.versions.find(v => v.id === BK.sid);
  const word = x.p ? `partition ${x.p.number}` : (x.t.model || x.t.name);
  closeDlg('#dlgBkDisk');
  const ok = await confirmTyped(x.p ? `Erase ${x.title} and restore the image into it?` : `Erase ${x.t.name} and restore the image onto it?`,
    `<p><b>${esc(x.title)}</b> · ${fmtBytes(x.size)}</p><p>Everything ${x.p ? 'in that partition' : 'on that drive'} will be replaced by <b>${esc(img.label)}</b> (${fmtBytes(img.size)}) from the backup of ${esc(ver ? dateTime(ver.ts) : 'the chosen version')}. It is read back and verified afterwards.</p>`,
    word, 'Restore now');
  if (!ok) return;
  const r = await api('/api/backup/restoredisk', { handle: BK.handle, sid: BK.sid, src: img.src, disk: x.t.id, part: x.p ? x.p.id : undefined, confirm: true });
  if (r.error) { $('#bkRsErr').textContent = r.error; $('#bkRsErr').classList.remove('hidden'); return; }
  closeDlg('#dlgRestore');
  window.followImageJob(x.t.id);
};
$('#bkRsTarget').onchange = bkSelSync;
$('#bkRsBrowseOut').onclick = async () => { const r = await api('/api/backup/pick', { what: 'folder' }); if (r.path) $('#bkRsFolder').value = r.path; else if (r.browser) toast('Type the folder path', 4000); };
$('#bkRsAll').onclick = () => {
  if (BK.browse && BK.src < 0) BK.browse.sources.forEach(s => BK.sel.set(`${s.index}|`, { src: s.index, path: '' }));
  else if (BK.browse) BK.browse.items.forEach(it => BK.sel.set(`${BK.src}|${it.path}`, { src: BK.src, path: it.path }));
  bkBrowse(BK.src, BK.path);
};
$('#bkRsAdopt').onclick = async () => {
  const x = await api('/api/backup/adopt', { handle: BK.handle });
  if (x.error) { toast(x.error, 6000); return; }
  closeDlg('#dlgRestore');
  await bkLoad();
  toast(x.missing && x.missing.length ? `Added “${x.job.name}”. Some of what it backed up is not on this computer (${x.missing.slice(0, 2).join(', ')}${x.missing.length > 2 ? '…' : ''}): click Edit to choose what to back up here.`
    : `Added “${x.job.name}”; it continues in the same backup with its versions.`, 8000);
};
$('#bkRsGo').onclick = async () => {
  const tf = $('#bkRsTarget').value === 'folder';
  const target = tf ? $('#bkRsFolder').value.trim() : 'original';
  if (tf && !target) { toast('Choose the folder to restore into'); return; }
  const conflict = $('#bkRsConflict').value;
  if (!tf && conflict === 'overwrite' && !confirm('Files that exist now will be replaced by the versions from the backup. Continue?')) return;
  const r = await api('/api/backup/restore', { handle: BK.handle, sid: BK.sid, items: [...BK.sel.values()], target, conflict });
  if (r.error) { $('#bkRsErr').textContent = r.error; $('#bkRsErr').classList.remove('hidden'); return; }
  toast('Restoring…'); bkPollSoon();
};

/* --- open a backup (another computer, a removed job) ------------------------------------------------------------- */
$('#bkOpenBtn').onclick = () => { destFill('bkO', { kind: 'folder' }); $('#bkOpPw').value = ''; $('#bkOpErr').classList.add('hidden'); $('#bkOpChoose').innerHTML = ''; openDlg('#dlgBkOpen'); };
$('#bkOpGo').onclick = async () => {
  const d = destRead('bkO');
  const body = { dest: BK.openCfg || d.dest, secret: d.secret, password: $('#bkOpPw').value };
  BK.openCfg = null;
  const r = await api('/api/backup/open', body);
  const err = m => { $('#bkOpErr').textContent = m; $('#bkOpErr').classList.remove('hidden'); };
  if (r.error) { err(r.error); if (r.needPassword) $('#bkOpPw').focus(); return; }
  if (r.choose) {
    $('#bkOpChoose').innerHTML = '<p class="hint">Several backups are here; choose one:</p>' + r.choose.map(n => `<button class="chip" data-n="${esc(n)}">${esc(n)}</button>`).join('');
    $('#bkOpChoose').onclick = e => { const b = e.target.closest('.chip'); if (!b) return; const dd = destRead('bkO').dest; BK.openCfg = bkSub(dd, b.dataset.n); $('#bkOpGo').click(); };
    return;
  }
  closeDlg('#dlgBkOpen');
  bkOpenRestore(r.handle, r.label);
};
function bkSub(d, n) {
  d = { ...d };
  if (d.kind === 'folder') d.path = d.path.replace(/[\\/]+$/, '') + (d.path.includes('\\') ? '\\' : '/') + n;
  else if (d.kind === 's3') d.prefix = [d.prefix, n].filter(Boolean).join('/');
  else d.path = [d.path, n].filter(Boolean).join('/');
  return d;
}

/* --- format a drive for backups (the Disks tab's engine: plan, typed confirmation, apply) ------------------ */
const BK_FS = { win32: [['ntfs', 'NTFS (recommended on Windows)'], ['exfat', 'exFAT (also readable on a Mac and Linux)']],
                linux: [['ext4', 'ext4 (recommended on Linux)'], ['exfat', 'exFAT (also readable on Windows and a Mac)'], ['ntfs', 'NTFS']],
                darwin: [['apfs', 'APFS (recommended on a Mac)'], ['exfat', 'exFAT (also readable on Windows and Linux)']] };
async function bkFormatOpen() {
  const inv = await api('/api/inventory');
  if (inv.error) { toast(inv.error, 6000); return; }
  BK.fmInv = inv;
  const disks = (inv.disks || []).filter(d => !d.system && !d.boot && !d.readonly && !d.offline);
  const ext = d => d.removable || d.hotplug || d.bus === 'USB';
  disks.sort((a, b) => ext(b) - ext(a));
  $('#bkFmDisk').innerHTML = disks.length ? disks.map(d => `<option value="${esc(d.id)}">${esc(d.name)} · ${esc(d.model || '')} · ${fmtDec(d.size)}${ext(d) ? ' · external' : ''}${(d.partitions || []).filter(p => p.label).length ? ' · ' + esc(d.partitions.filter(p => p.label).map(p => p.label).join(', ')) : ''}</option>`).join('')
    : '<option value="">No drive that can be erased is connected</option>';
  const plat = (S.status && S.status.platform) || 'win32';
  $('#bkFmFs').innerHTML = (BK_FS[plat] || BK_FS.win32).map(([v, t]) => `<option value="${v}">${t}</option>`).join('');
  $('#bkFmFsHint').textContent = 'The first choice suits backups made on this computer; exFAT if the drive also moves between Windows, Mac and Linux computers.';
  $('#bkFmErr').classList.add('hidden'); $('#bkFmProg').classList.add('hidden'); $('#bkFmGo').disabled = !disks.length;
  openDlg('#dlgBkFormat');
}
$('#bkFmGo').onclick = async () => {
  const err = m => { $('#bkFmErr').textContent = m; $('#bkFmErr').classList.remove('hidden'); };
  $('#bkFmErr').classList.add('hidden');
  const disk = (BK.fmInv.disks || []).find(d => d.id === $('#bkFmDisk').value); if (!disk) return;
  const fs = $('#bkFmFs').value, label = ($('#bkFmLabel').value.trim() || 'Backups').slice(0, 11);
  if (S.status?.helper?.state !== 'ready') {
    toast('Formatting needs administrator rights: approve the prompt.', 5000);
    const ok = await unlockAndWait(); if (!ok) return err('Formatting needs administrator rights (Unlock).');
  }
  const inv = await api('/api/inventory?refresh=1');
  const ops = [{ op: 'table', disk: disk.id, table: 'gpt' }, { op: 'create', disk: disk.id, fs, label, letter: 'auto', quick: true }];
  const plan = await api('/api/ops/plan', { ops, hash: inv.hash });
  if (plan.error || (plan.errors && plan.errors.length)) return err(plan.error || plan.errors[0].message);
  const parts = (disk.partitions || []).map(p => (p.label || p.letter || p.fs || 'partition')).join(', ');
  const confirmed = await confirmTyped('Erase this drive?', `<p>Everything on <b>${esc(disk.name)} (${esc(disk.model || '')}, ${fmtDec(disk.size)})</b> will be deleted${parts ? ' — ' + esc(parts) : ''}. It becomes one ${esc(fs.toUpperCase())} drive named “${esc(label)}”.</p>`, disk.model || disk.name, 'Erase and format');
  if (!confirmed) return;
  const r = await api('/api/ops/apply', { ops, hash: inv.hash, confirm: true });
  if (r.error) return err(r.error);
  $('#bkFmGo').disabled = true; $('#bkFmProg').classList.remove('hidden');
  let since = 0, done = null;
  while (!done) {
    await new Promise(res => setTimeout(res, 700));
    const ev = await api('/api/ops/events?since=' + since);
    for (const e of ev.events || []) {
      since = e.seq;
      if (e.type === 'step' && e.state === 'run') $('#bkFmMsg').textContent = e.title;
      if (e.type === 'step' && e.state === 'fail') err(e.message || 'A step failed.');
      if (e.type === 'done') done = e;
    }
    const st = ev.state || {}; const n = (st.steps || []).filter(x => x.state === 'done').length;
    $('#bkFmBar').style.width = (st.steps && st.steps.length ? 100 * n / st.steps.length : 10) + '%';
  }
  $('#bkFmGo').disabled = false;
  if (!done.ok) { $('#bkFmMsg').textContent = 'Stopped'; return; }
  $('#bkFmMsg').textContent = 'Formatted. Waiting for the drive to appear…';
  // pick the new drive as the destination once it is mounted (Windows gives it a letter; Linux / macOS mount it)
  for (let i = 0; i < 30; i++) {
    await api('/api/inventory?refresh=1');
    await new Promise(res => setTimeout(res, 1500));
    await bkLoad();
    const v = (BK.ov.volumes || []).find(x => x.label === label && x.disk === disk.name);
    if (v) {
      closeDlg('#dlgBkFormat');
      destSetKind('bkD', 'folder');
      $('#bkDPath').value = v.root.replace(/[\\/]$/, '') + (v.root.includes('\\') ? '\\Backups' : '/Backups');
      $('#bkEdConnect').checked = true;
      destDrives('bkD'); bkEdSync();
      toast(`${label} is ready and chosen as the destination`, 5000);
      return;
    }
  }
  $('#bkFmMsg').textContent = 'Formatted. The drive is not mounted yet: open it in your file manager, then choose it here.';
};

/* --- wiring ---------------------------------------------------------------------------------------------- */
$('#bkDForm').innerHTML = destFormHtml('bkD');
$('#bkOForm').innerHTML = destFormHtml('bkO');
$('#bkNewBtn').innerHTML = bkIconSvg('plus', 22);
$('#bkOpenBtn').innerHTML = bkIconSvg('open', 20);
$('#bkNewBtn').onclick = () => bkEdit(null);
destFormWire('bkD', () => bkEdSync());
destFormWire('bkO');
document.addEventListener('tab', e => { if (e.detail === 'backup') { bkLoad(); bkPoll(); } });
document.addEventListener('booted', () => { if (S.status && S.status.features && S.status.features.backup === false) $('#tabs button[data-tab=backup]').classList.add('hidden'); bkPoll(); });
setInterval(() => { if (!$('#tab-backup').classList.contains('hidden') && !$('#dlgBackup').open) bkLoad(); }, 10000);

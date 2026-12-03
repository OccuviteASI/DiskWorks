'use strict';
/* Backup tab: saved backup jobs (files, folders, drives' files, drive images) to a folder / other
   drive / SMB share / SFTP server / S3 bucket, on a schedule or when the drive is connected, with
   versions thinned Time Machine style, and a restore browser for any version. Backend: dw_backup.py */

const BK = { ov: null, since: 0, timer: null, edit: null, handle: null, versions: [], sid: null, src: -1, path: '', sel: new Map(),
             browse: null, lastState: null, openCfg: null };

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
  bkRenderJobs();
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
    box.innerHTML = `<div class="bk-empty"><b>No backups yet.</b><span class="hint">Choose files, folders or whole drives, where they go (another drive, a network share, an SFTP server or cloud storage) and how often. Every backup is a version you can go back to.</span><button class="btn primary" id="bkFirst">New backup…</button></div>`;
    $('#bkFirst').onclick = () => bkEdit(null);
    return;
  }
  const st = ov.state || {};
  box.innerHTML = jobs.map(j => {
    const s = j.state || {};
    const running = st.running && st.job === j.id;
    let status;
    if (running) status = `<span class="pill pill-good">${st.kind === 'backup' ? 'Backing up…' : 'Busy…'}</span>`;
    else if (j.queued) status = '<span class="pill">Waiting to start</span>';
    else if (!j.enabled) status = '<span class="pill pill-muted">Paused</span>';
    else if (s.lastError) status = `<span class="pill pill-bad" title="${esc(s.lastError)}">Last backup failed</span>`;
    else if (j.destAvailable === false) status = '<span class="pill pill-warn">Destination drive not connected</span>';
    else if (s.lastSuccess) status = '<span class="pill pill-good">Backed up</span>';
    else status = '<span class="pill pill-muted">Not backed up yet</span>';
    const lines = [];
    if (s.lastSuccess) lines.push(`Last backup ${relTime(s.lastSuccess)}`);
    if (s.versions) lines.push(`${s.versions} version${s.versions === 1 ? '' : 's'}${s.oldest ? ', oldest ' + new Date(s.oldest * 1000).toLocaleDateString() : ''}`);
    if (j.enabled && j.nextDue) lines.push(j.nextDue <= Date.now() / 1000 ? (j.destAvailable === false ? 'Due — waiting for the drive' : 'Due now') : `Next ${relTime(j.nextDue)}`);
    if (s.destSpace && s.destSpace.total) lines.push(`Destination: ${fmtDec(s.destSpace.free)} free of ${fmtDec(s.destSpace.total)}`);
    return `<div class="bk-job${running ? ' on' : ''}" data-id="${esc(j.id)}">
      <div class="bk-job-main">
        <div class="row wrap"><b class="bk-name">${esc(j.name)}</b>${status}${j.encrypt ? '<span class="pill pill-muted withico">' + lockIcon('closed') + 'Encrypted</span>' : ''}</div>
        <div class="bk-route"><span>${(j.sources || []).map(s => esc(bkSourceText(s))).join(', ')}</span><span class="arrow">→</span><span>${esc(j.destText)}</span></div>
        <div class="hint">${esc(j.scheduleText)}${lines.length ? ' · ' + lines.map(esc).join(' · ') : ''}</div>
        ${s.lastError ? `<div class="error small">${esc(s.lastError)}</div>` : ''}
      </div>
      <div class="bk-job-btns">
        <button class="btn primary small" data-act="run" ${running || j.queued ? 'disabled' : ''}>Back up now</button>
        <button class="btn small" data-act="restore" ${s.versions || s.lastSuccess ? '' : 'disabled'}>Restore…</button>
        <button class="btn small" data-act="edit">Edit</button>
        <button class="btn small" data-act="more" title="More">⋯</button>
      </div></div>`;
  }).join('');
}

$('#bkJobs').addEventListener('click', async e => {
  const b = e.target.closest('button[data-act]'); if (!b) return;
  const id = b.closest('.bk-job').dataset.id;
  const j = BK.ov.jobs.find(x => x.id === id);
  if (b.dataset.act === 'run') { const r = await api('/api/backup/run', { id }); if (r.error) toast(r.error, 6000); else { toast('Backup started'); bkPollSoon(); } }
  else if (b.dataset.act === 'edit') bkEdit(j);
  else if (b.dataset.act === 'restore') bkOpenRestore('job:' + id, j.name);
  else if (b.dataset.act === 'more') bkMore(b, j);
});

function bkMore(btn, j) {
  document.querySelectorAll('.ctx').forEach(c => c.remove());
  const m = document.createElement('div'); m.className = 'ctx';
  m.innerHTML = `<button data-k="pause">${j.enabled ? 'Pause scheduled backups' : 'Resume scheduled backups'}</button>
    <button data-k="check">Check the backup<span class="why">Confirms every version's data is at the destination</span></button>
    <button data-k="full">Verify every byte<span class="why">Reads all stored data back and checks it (slow on cloud storage)</span></button>
    <button data-k="del">Remove this backup job<span class="why">The backed-up data stays at the destination (Open a backup can still restore it)</span></button>`;
  document.body.appendChild(m);
  const r = btn.getBoundingClientRect();
  m.style.left = Math.min(r.left, window.innerWidth - 300) + 'px'; m.style.top = (r.bottom + 4) + 'px';
  const close = () => { m.remove(); document.removeEventListener('mousedown', out, true); };
  const out = ev => { if (!m.contains(ev.target)) close(); };
  setTimeout(() => document.addEventListener('mousedown', out, true));
  m.onclick = async ev => {
    const k = ev.target.closest('button')?.dataset.k; if (!k) return; close();
    if (k === 'pause') { const job = JSON.parse(JSON.stringify(j)); job.enabled = !j.enabled; const x = await api('/api/backup/save', { job }); if (x.error) toast(x.error, 6000); bkLoad(); }
    else if (k === 'check' || k === 'full') { const x = await api('/api/backup/check', { handle: 'job:' + j.id, full: k === 'full' }); if (x.error) toast(x.error, 6000); else bkPollSoon(); }
    else if (k === 'del') {
      if (!confirm(`Remove the backup job "${j.name}"?\n\nNothing is deleted at the destination; you can still restore from it with Open a backup.`)) return;
      const x = await api('/api/backup/delete', { id: j.id }); if (x.error) toast(x.error, 6000); else toast('Backup job removed'); bkLoad();
    }
  };
}

/* --- progress ------------------------------------------------------------------------- */
function bkRenderState(st) {
  BK.lastState = st;
  const box = $('#bkRun');
  if (!st || !st.running) { box.classList.add('hidden'); return; }
  box.classList.remove('hidden');
  const pct = st.bytesTotal ? Math.min(100, 100 * st.bytes / st.bytesTotal) : (st.filesTotal ? 100 * st.files / st.filesTotal : 0);
  const el = (Date.now() / 1000 - st.started) || 1;
  const rate = st.bytes / el;
  const eta = rate > 0 && st.bytesTotal > st.bytes ? (st.bytesTotal - st.bytes) / rate : null;
  $('#bkRunTitle').textContent = `${st.name || 'Backup'} — ${st.phase || ''}`;
  $('#bkRunBar').style.width = pct.toFixed(1) + '%';
  $('#bkRunMsg').textContent = st.bytesTotal ? `${fmtDec(st.bytes)} of ${fmtDec(st.bytesTotal)} (${pct.toFixed(0)} %)` : (st.filesTotal ? `${(st.files || 0).toLocaleString()} of ${st.filesTotal.toLocaleString()}` : st.phase || '');
  const bits = [];
  if (st.filesTotal) bits.push(`${(st.files || 0).toLocaleString()} of ${st.filesTotal.toLocaleString()} files`);
  if (st.kind === 'backup') bits.push(`${fmtDec(st.uploaded || 0)} new data stored`);
  if (rate > 0 && st.bytes) bits.push(`${fmtDec(rate)}/s`);
  if (eta) bits.push(`about ${eta < 90 ? Math.ceil(eta) + ' s' : Math.ceil(eta / 60) + ' min'} left`);
  $('#bkRunInfo').textContent = bits.join(' · ');
  $('#bkRunCur').textContent = st.current || '';
}

function bkRenderEvents(evs) {
  const box = $('#bkEvents');
  for (const e of evs) {
    const d = document.createElement('div');
    d.className = 'bk-ev ' + e.type;
    d.textContent = `${fmtWhen(e.t)}  ${e.msg}`;
    box.prepend(d);
    if (e.type === 'done' || e.type === 'error') { toast(e.msg, 6000); }
  }
  while (box.children.length > 60) box.lastChild.remove();
  box.classList.toggle('hidden', !box.children.length);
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
    if (was && !r.state.running) { bkLoad(); if (BK.handle && $('#dlgRestore').open) bkVersions(true); }
  }
  const visible = !$('#tab-backup').classList.contains('hidden') || $('#dlgRestore').open;
  BK.timer = setTimeout(bkPoll, r.state && r.state.running ? 1000 : visible ? 4000 : 15000);
}
function bkPollSoon() { clearTimeout(BK.timer); BK.timer = setTimeout(bkPoll, 300); setTimeout(bkLoad, 600); }
$('#bkCancel').onclick = async () => { await api('/api/backup/cancel', {}); toast('Stopping… (the next backup continues where this one stopped)'); };

/* --- destination form (job editor + Open a backup) -------------------------------------------------- */
function destFormHtml(p) {
  return `<div class="seg-tabs" id="${p}Kind">${DEST_KINDS.map(([k, t]) => `<button type="button" data-k="${k}">${t}</button>`).join('')}</div>
  <div data-for="folder" class="dfields">
    <div class="row"><input id="${p}Path" class="grow" placeholder="Folder, e.g. E:\\Backups or /media/me/Backup"><button type="button" class="btn" id="${p}Browse">Browse…</button></div>
    <div class="chips" id="${p}Vols"></div>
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
  $('#' + p + 'Browse').onclick = async () => {
    const r = await api('/api/backup/pick', { what: 'folder' });
    if (r.browser) toast('Type the folder path (the browser cannot open a folder picker)', 5000);
    else if (r.path) $('#' + p + 'Path').value = r.path;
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
  const vols = (BK.ov && BK.ov.volumes || []).filter(x => !x.system);
  $('#' + p + 'Vols').innerHTML = vols.map(x => `<button type="button" class="chip" data-root="${esc(x.root)}" title="${esc(x.disk || '')}">${esc(x.root)}${x.label ? ' ' + esc(x.label) : ''}${x.free != null ? ' · ' + fmtDec(x.free) + ' free' : ''}${x.removable ? ' · USB' : ''}</button>`).join('');
  $('#' + p + 'Vols').onclick = e => {
    const b = e.target.closest('.chip'); if (!b) return;
    $('#' + p + 'Path').value = b.dataset.root.replace(/[\\/]$/, '') + (b.dataset.root.includes('\\') ? '\\Backups' : '/Backups');
    const v = vols.find(x => x.root === b.dataset.root);
    if (v && v.removable && p === 'bkD') $('#bkEdConnect').checked = true;     // a USB drive: back up when it is plugged in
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
function bkEdit(j) {
  const ov = BK.ov || {};
  BK.edit = j ? JSON.parse(JSON.stringify(j)) : {
    name: '', sources: [], dest: { kind: 'folder' }, schedule: { freq: 'daily', at: '12:00', day: 0, every: 1, onConnect: false },
    retention: { hours: 24, days: 30, weeks: 52, months: 0, maxVersions: 0 }, encrypt: false, verify: true, notify: true, enabled: true,
    excludes: (ov.excludes || []).slice(),
  };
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
  $('#bkEdHours').value = R.hours ?? 24; $('#bkEdDays').value = R.days ?? 30; $('#bkEdWeeks').value = R.weeks ?? 52;
  $('#bkEdMonths').value = String(R.months ?? 0); $('#bkEdMax').value = R.maxVersions || '';
  $('#bkEdEncrypt').checked = !!e.encrypt;
  $('#bkEdEncrypt').disabled = !!(j && j.state && j.state.versions) || !ov.crypto;
  $('#bkEdPw').value = ''; $('#bkEdPw2').value = '';
  $('#bkEdPw').placeholder = j && j.hasPassword ? '(unchanged)' : '';
  $('#bkEdPw2').placeholder = j && j.hasPassword ? '(unchanged)' : '';
  $('#bkEdVerify').checked = e.verify !== false;
  $('#bkEdNotify').checked = e.notify !== false;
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
}
['#bkEdFreq', '#bkEdEncrypt'].forEach(s => $(s).addEventListener('change', bkEdSync));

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
}

function bkAddPath(path, label) {
  path = (path || '').trim(); if (!path) return;
  const e = BK.edit;
  if (e.sources.some(s => s.type === 'path' && s.path === path)) return;
  e.sources.push({ type: 'path', path, label: label || '' });
  if (!e.name) { e.name = label || path.split(/[\\/]/).filter(Boolean).pop() || path; $('#bkEdName').value = e.name; }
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
  if (!BK.edit.name) { BK.edit.name = BK.edit.sources.at(-1).label; $('#bkEdName').value = BK.edit.name; }
  bkRenderSources();
};

$('#bkEdSave').onclick = async () => {
  const e = BK.edit;
  e.name = $('#bkEdName').value.trim();
  const d = destRead('bkD');
  e.dest = d.dest;
  const f = $('#bkEdFreq').value;
  e.schedule = { freq: f.startsWith('hourly') ? 'hourly' : f, every: f.startsWith('hourly') ? +f.split(':')[1] : 1, at: $('#bkEdAt').value || '12:00',
                 day: +$('#bkEdDay').value, onConnect: $('#bkEdConnect').checked && d.dest.kind === 'folder' };
  e.retention = { hours: +$('#bkEdHours').value || 0, days: +$('#bkEdDays').value || 0, weeks: +$('#bkEdWeeks').value || 0,
                  months: +$('#bkEdMonths').value, maxVersions: +$('#bkEdMax').value || 0 };
  e.encrypt = $('#bkEdEncrypt').checked; e.verify = $('#bkEdVerify').checked; e.notify = $('#bkEdNotify').checked;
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
  toast(e.id ? 'Backup saved' : 'Backup created');
  await bkLoad();
  if (!e.id && confirm(`Back up “${r.job.name}” now?`)) { await api('/api/backup/run', { id: r.job.id }); bkPollSoon(); }
};

/* --- restore -------------------------------------------------------------------------------------------- */
async function bkOpenRestore(handle, label) {
  BK.handle = handle; BK.sid = null; BK.src = -1; BK.path = ''; BK.sel.clear(); BK.versions = [];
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
}
$('#bkRsTarget').onchange = bkSelSync;
$('#bkRsBrowseOut').onclick = async () => { const r = await api('/api/backup/pick', { what: 'folder' }); if (r.path) $('#bkRsFolder').value = r.path; else if (r.browser) toast('Type the folder path', 4000); };
$('#bkRsAll').onclick = () => {
  if (BK.browse && BK.src < 0) BK.browse.sources.forEach(s => BK.sel.set(`${s.index}|`, { src: s.index, path: '' }));
  else if (BK.browse) BK.browse.items.forEach(it => BK.sel.set(`${BK.src}|${it.path}`, { src: BK.src, path: it.path }));
  bkBrowse(BK.src, BK.path);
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

/* --- wiring ---------------------------------------------------------------------------------------------- */
$('#bkDForm').innerHTML = destFormHtml('bkD');
$('#bkOForm').innerHTML = destFormHtml('bkO');
$('#bkNewBtn').onclick = () => bkEdit(null);
destFormWire('bkD', () => bkEdSync());
destFormWire('bkO');
document.addEventListener('tab', e => { if (e.detail === 'backup') { bkLoad(); bkPoll(); } });
document.addEventListener('booted', () => { if (S.status && S.status.features && S.status.features.backup === false) $('#tabs button[data-tab=backup]').classList.add('hidden'); bkPoll(); });
setInterval(() => { if (!$('#tab-backup').classList.contains('hidden') && !$('#dlgBackup').open) bkLoad(); }, 10000);

'use strict';
/* Duplicate file finder (Space tab). Backend: dw_dupes.py */
const DP = { root: null, groups: [], sel: new Set(), timer: null };

$('#spcDupes').onclick = () => {
  DP.root = $('#spcTarget').value;
  if (!DP.root) { toast('Pick a drive or folder first'); return; }
  $('#dpTitle').textContent = `Duplicate files in ${DP.root}`;
  DP.groups = []; DP.sel.clear(); dpRender(); $('#dpStatus').textContent = '';
  openDlg('#dlgDupes');
  dpPoll();
};
$('#dpScan').onclick = async () => {
  const r = await api('/api/dupes/scan', { root: DP.root, minSize: +$('#dpMin').value });
  if (r.error) { toast(r.error, 6000); return; }
  DP.groups = []; DP.sel.clear(); dpRender(); dpPoll();
};
$('#dpStop').onclick = () => api('/api/dupes/stop', {});

async function dpPoll() {
  clearTimeout(DP.timer);
  const r = await api('/api/dupes?n=300');
  if (r.error) return;
  const st = r.state || {};
  $('#dpScan').disabled = !!st.running; $('#dpStop').disabled = !st.running;
  if (st.running) {
    $('#dpStatus').textContent = st.toHash ? `${st.phase}: ${fmtBytes(st.hashed)} of ${fmtBytes(st.toHash)}` : `${st.phase}: ${(st.files || 0).toLocaleString()} files`;
    DP.timer = setTimeout(dpPoll, 700);
    return;
  }
  if (st.done && r.root === DP.root) {
    $('#dpStatus').textContent = st.error ? st.error : `${r.total.toLocaleString()} group${r.total === 1 ? '' : 's'} among ${(st.files || 0).toLocaleString()} files; ${fmtBytes(st.wasted || 0)} could be freed${r.total > r.groups.length ? ` (largest ${r.groups.length} shown)` : ''}`;
    DP.groups = r.groups; DP.network = !!r.network; dpRender();
    $('#dpDelete').textContent = DP.network ? 'Delete ticked permanently' : 'Move ticked to the Recycle Bin';
  }
}

function dpRender() {
  const day = t => new Date(t * 1000).toLocaleDateString();
  $('#dpList').innerHTML = DP.groups.map((g, i) => `<div class="dp-group"><div class="dp-head"><b>${fmtBytes(g.size)}</b> × ${g.files.length} <span class="soft">· ${fmtBytes(g.size * (g.files.length - 1))} extra</span></div>
    ${g.files.map((f, k) => `<label class="dp-file"><input type="checkbox" data-p="${esc(f.path)}" ${DP.sel.has(f.path) ? 'checked' : ''}><span class="grow" title="${esc(f.path)}">${esc(f.path)}</span><span class="hint">${day(f.mtime)}${k === 0 ? ' · oldest' : ''}</span></label>`).join('')}</div>`).join('')
    || '<p class="hint">Search to list files with identical contents. Nothing is deleted until you tick files and confirm.</p>';
  dpSync();
}
function dpSync() {
  let bytes = 0;
  for (const g of DP.groups) for (const f of g.files) if (DP.sel.has(f.path)) bytes += g.size;
  $('#dpSel').textContent = DP.sel.size ? `${DP.sel.size} file${DP.sel.size === 1 ? '' : 's'} ticked · ${fmtBytes(bytes)}` : '';
  $('#dpDelete').disabled = !DP.sel.size;
}
$('#dpList').addEventListener('change', e => {
  const p = e.target.dataset.p; if (!p) return;
  const g = DP.groups.find(x => x.files.some(f => f.path === p));
  if (e.target.checked) {
    DP.sel.add(p);
    if (g.files.every(f => DP.sel.has(f.path))) { DP.sel.delete(p); e.target.checked = false; toast('Keep at least one copy'); }
  } else DP.sel.delete(p);
  dpSync();
});
$('#dpAuto').onclick = () => { DP.sel.clear(); for (const g of DP.groups) g.files.slice(1).forEach(f => DP.sel.add(f.path)); dpRender(); };
$('#dpDelete').onclick = async () => {
  if (DP.network) {
    const ok = await confirmTyped('Delete these copies for good?', `<p>${DP.sel.size} file(s) on a network share. A network share has no Recycle Bin: they are <b>deleted permanently</b>. One copy of each stays where it is.</p>`, 'delete', 'Delete permanently');
    if (!ok) return;
  } else if (!confirm(`Move ${DP.sel.size} file(s) to the Recycle Bin / Trash? One copy of each stays where it is.`)) return;
  const r = await api('/api/dupes/delete', { paths: [...DP.sel], permanent: !!DP.network });
  if (r.error) { toast(r.error, 6000); return; }
  toast(`${r.deleted.length} file(s) ${DP.network ? 'deleted' : 'moved to the Recycle Bin'}, ${fmtBytes(r.freed)} freed` + (r.errors.length ? `; ${r.errors.length} could not be moved` : ''), 6000);
  DP.sel.clear(); dpPoll();
};

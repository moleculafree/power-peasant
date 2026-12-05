// ---- groups modal ----
function openModal(group){
  editing = group;
  const remote = !!(group && group.remote);
  const poolValue = d => remote
    ? (d.address || String(d.id).slice(String(group.server).length + 1))
    : d.id;
  const base = remote ? devices.filter(d => d.server === group.server) : devices;
  const poolMap = new Map();
  base.forEach(d => poolMap.set(poolValue(d), d));
  // keep hidden members available in the editor: hiding a chip must not drop it
  if(group){
    (group.data && group.data.members || []).forEach(m => {
      const id = String(m.id || '');
      const sid = m.server || group.server || 'local';
      const key = remote
        ? id.replace(new RegExp('^' + String(group.server) + '/'), '')
        : id;
      if(!key || poolMap.has(key)) return;
      poolMap.set(key, {
        id, address: remote ? key : undefined, name: m.name || key,
        connected: !!m.connected, server: sid, server_name: m.server_name || '',
        protocol_label: m.protocol_label, bms_version: m.bms_version
      });
    });
  }
  const pool = [...poolMap.values()];
  const dupes = {};
  pool.forEach(d => {
    const key = deviceCanonical(d);
    dupes[key] = (dupes[key] || 0) + 1;
  });
  $('mtitle').textContent = group ? t('editGroup') : t('newGroup');
  $('gname').value = group ? group.name : '';
  $('gshare').checked = group ? (!remote && !!group.shared) : false;
  $('gmode').value = group ? (group.data && group.data.mode || 'parallel') : 'parallel';
  const members = new Set();
  (group ? (group.members || []) : []).forEach(m => {
    if(remote){ members.add(String(m)); return; }
    if(pool.some(d => poolValue(d) === m)){ members.add(m); return; }
    // legacy groups stored battery names instead of ids
    const hits = pool.filter(d => d.name === m);
    members.add(hits.length === 1 ? poolValue(hits[0]) : m);
  });
  $('gmembers').innerHTML = pool.length
    ? pool.map(d => {
        const value = poolValue(d);
        const meta = [d.protocol_label, d.bms_version ? `v${d.bms_version}` : '']
          .filter(Boolean).join(' · ');
        return `<label><input type="checkbox" value="${esc(value)}" ${members.has(value)?'checked':''}>
          <span class="nm" title="${esc(d.name)}">${esc(d.name)}${meta ? ` <span class="membadge">${esc(meta)}</span>` : ''}${serverBadge(d)}${(d.merged || dupes[deviceCanonical(d)] > 1) ? `<span class="badge grp" title="${esc(mergeTitle(d) || t('merged'))}">⧉</span>` : ''}</span>
          <span class="st">${d.connected ? t('online') : t('offline')}</span></label>`;
      }).join('')
    : `<div style="padding:10px 12px" class="mut">${t('noDevices')}</div>`;
  const showHidden = !group && hiddenGroups.length > 0;
  $('ghiddenwrap').style.display = showHidden ? '' : 'none';
  $('ghidden').innerHTML = showHidden
    ? hiddenGroups.map(g => `<div class="brow">
        <div class="nm" title="${esc(g.name)}">${esc(g.name)}</div>
        <button class="iconbtn mini" type="button" data-grestore="${esc(g.id)}">${esc(t('restore'))}</button>
      </div>`).join('')
    : '';
  $('ghidden').querySelectorAll('[data-grestore]').forEach(btn =>
    btn.onclick = () => restoreGroup(btn.dataset.grestore));
  $('gdelwrap').style.display = group ? '' : 'none';
  $('gremotehint').style.display = remote ? '' : 'none';
  $('modal').classList.add('show');
  setTimeout(()=>$('gname').focus(), 50);
}
function closeModal(){ $('modal').classList.remove('show'); editing = null; }

function groupRawId(group){
  if(!group) return '';
  const sid = group.remote ? group.server : 'local';
  if(sid !== 'local' && String(group.id).startsWith(sid + '/'))
    return String(group.id).slice(sid.length + 1);
  return group.id;
}

async function saveModal(){
  const name = $('gname').value.trim();
  if(!name){ $('gname').focus(); return; }
  const members = [...$('gmembers').querySelectorAll('input:checked')].map(i => i.value);
  const mode = $('gmode').value;
  const shared = $('gshare').checked;
  if(editing){
    const groupId = editing.id;
    if(editing.remote){
      const res = await postJson('/api/groups/fork', {
        server: editing.server, id: groupRawId(editing), name, mode, members, shared
      });
      if(res.ok && res.data && res.data.ok){
        const localId = res.data.group && res.data.group.id;
        closeModal();
        await poll();
        if(localId) select(localId);
      } else {
        showToast(t('viewSaveFailed'), true);
      }
      return;
    }
    const res = await postJson('/api/groups/update', {
      server: 'local', id: groupRawId(editing), name, mode, members, shared
    });
    if(res.ok && res.data && res.data.ok){
      closeModal();
      await poll();
      select(groupId);
    } else {
      showToast(t('viewSaveFailed'), true);
    }
    return;
  }
  // new groups are always local; merge with the current local list
  let payload = [];
  try{
    const fresh = await (await fetch('/api/data', {cache:'no-store'})).json();
    payload = (fresh.groups || []).filter(g => !g.remote).map(g => ({
      id: g.id, name: g.name, mode: (g.data && g.data.mode) || 'parallel', members: g.members || [], shared: !!g.shared
    }));
  }catch(e){
    payload = items().filter(x => x.kind === 'group' && !x.remote).map(g => ({
      id: g.id, name: g.name, mode: (g.data && g.data.mode) || 'parallel', members: g.members || [], shared: !!g.shared
    }));
  }
  const id = crypto.randomUUID();
  payload.push({id, name, mode, members, shared});
  await fetch('/api/groups', {method:'POST', headers:{'Content-Type':'application/json'},
                              body: JSON.stringify({groups: payload})});
  closeModal();
  await poll();
  select(id);
}

async function deleteGroup(){
  if(!editing) return;
  const name = editing.name || '';
  const remote = !!editing.remote;
  const text = remote
    ? t('confirmHideGroupRemote', {name})
    : t('confirmHideGroup', {name});
  let permanent = false;
  if(remote){
    const ok = await askConfirm(t('confirmRemoveGroupTitle'), text, t('remove'));
    if(!ok) return;
  } else {
    const answer = await askConfirmExtra(t('confirmRemoveGroupTitle'), text,
      t('remove'), t('deletePermanently'), '',
      t('confirmDeleteGroupPermanent', {name}));
    if(!answer || !answer.ok) return;
    permanent = !!answer.extra;
  }
  const res = remote
    ? await postJson('/api/servers/hide', {
        server: editing.server, kind: 'group', id: groupRawId(editing), hidden: true
      })
    : await postJson('/api/groups/delete', {
        server: 'local', id: groupRawId(editing), permanent
      });
  if(res.ok && res.data && res.data.ok){
    forgetChartView(editing.id);
    closeModal();
    sel = null;
    await poll();
    showToast(t(permanent ? 'groupDeletedPermanently' : 'groupHidden'));
  } else {
    showToast(t('viewSaveFailed'), true);
  }
}

async function restoreGroup(id){
  const res = await postJson('/api/groups/restore', {id});
  if(res.ok && res.data && res.data.ok){
    closeModal();
    await poll();
    showToast(t('groupRestored'));
    select(id);
  } else {
    showToast(t('viewSaveFailed'), true);
  }
}

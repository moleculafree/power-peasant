// ---- journal dialog ----
let journalEntries = [], journalLast = 0, journalTotal = 0, journalTimer = null;
let journalQuery = '';
const JOURNAL_LEVELS = ['debug', 'info', 'misc', 'warning', 'error'];

function journalLevelsFromStorage(){
  try{
    const raw = JSON.parse(localStorage.getItem('pq_journal_levels') || 'null');
    if(Array.isArray(raw)){
      const kept = raw.filter(x => JOURNAL_LEVELS.includes(x));
      if(kept.length) return new Set(kept);
    }
  }catch(e){}
  return new Set(['info', 'misc', 'warning', 'error']);
}
let journalLevels = journalLevelsFromStorage();

function journalLevelLabel(level){
  return t('log' + level[0].toUpperCase() + level.slice(1));
}
function journalLevelClass(level){
  if(level === 'warning') return 'warn';
  if(level === 'error') return 'bad';
  if(level === 'misc') return 'grp';
  if(level === 'debug') return 'debug';
  return '';
}
function saveJournalLevels(){
  try{ localStorage.setItem('pq_journal_levels', JSON.stringify([...journalLevels])); }catch(e){}
}
function renderJournalFilters(){
  const box = $('journalfilters'); if(!box) return;
  box.innerHTML = JOURNAL_LEVELS.filter(l => journalLevels.has(l)).map(l =>
    `<span class="pill-filter on"><span>${esc(journalLevelLabel(l))}</span>`
    + `<button type="button" class="pillx" data-jlevel="${l}"`
    + ` aria-label="${esc(t('close'))}" title="${esc(t('close'))}">×</button></span>`
  ).join('');
  const add = $('journaladd');
  if(add){
    const rest = JOURNAL_LEVELS.filter(l => !journalLevels.has(l));
    add.innerHTML = `<option value="" selected hidden>${esc(t('journalAddFilter'))}</option>`
      + rest.map(l => `<option value="${l}">${esc(journalLevelLabel(l))}</option>`).join('');
    add.style.display = rest.length ? '' : 'none';
    const wrap = add.closest('.journalfilter');
    if(wrap) wrap.style.display = rest.length ? '' : 'none';
    add.value = '';
  }
}
function journalNearBottom(){
  const el = $('journallist');
  return !el || el.scrollHeight - el.scrollTop - el.clientHeight < 24;
}
function renderJournal(forceBottom){
  const list = $('journallist'); if(!list) return;
  const stick = !!forceBottom || journalNearBottom();
  const q = journalQuery.trim().toLowerCase();
  const rows = journalEntries.filter(e => journalLevels.has(e.level)
    && (!q || String(e.message || '').toLowerCase().includes(q)));
  const head = `<div class="row jrow head">`
    + `<div>${esc(t('journalTime'))}</div>`
    + `<div>${esc(t('journalLevel'))}</div>`
    + `<div>${esc(t('journalMessage'))}</div></div>`;
  const empty = !journalLevels.size ? t('journalNoFilters')
    : (q ? t('journalNoMatch') : t('journalEmpty'));
  const body = rows.length ? rows.map(e => {
    const when = new Date(Number(e.ts || 0) * 1000).toLocaleString();
    return `<div class="row jrow">`
      + `<div class="jts">${esc(when)}</div>`
      + `<div><span class="badge ${journalLevelClass(e.level)}">${esc(journalLevelLabel(e.level))}</span></div>`
      + `<div class="jmsg">${esc(e.message || '')}</div></div>`;
  }).join('') : `<div class="row jrow"><div class="mut" style="grid-column:1/-1">${esc(empty)}</div></div>`;
  list.innerHTML = head + body;
  if(stick) list.scrollTop = list.scrollHeight;
}

let journalBusy = false;

function journalSpinner(){
  const span = document.createElement('span');
  span.className = 'spinner tiny';
  span.setAttribute('aria-hidden', 'true');
  return span;
}

async function journalFetch(after, forceBottom, limit){
  const size = limit || 500;
  const res = await fetch(`/api/journal?after=${encodeURIComponent(after)}&limit=${size}`,
                          {cache:'no-store'});
  const data = await res.json();
  if(!data.ok) throw new Error(data.error === 'local only'
    ? t('journalLocalOnly') : (data.error || 'journal failed'));
  if(!after) journalEntries = [];
  if(Array.isArray(data.entries) && data.entries.length){
    journalEntries = journalEntries.concat(data.entries).slice(-1000);
  }
  journalTotal = Number(data.total || journalEntries.length);
  journalLast = Math.max(journalLast, Number(data.last || 0));
  renderJournal(forceBottom);
}

async function refreshJournal(forceBottom){
  const btn = $('journalrefresh');
  if(journalBusy) return;
  journalBusy = true;
  const original = btn ? btn.innerHTML : '';
  if(btn){
    btn.disabled = true;
    btn.classList.add('busy');
    btn.replaceChildren(journalSpinner(),
                        document.createTextNode(' ' + t('journalRefreshing')));
  }
  try{ await journalFetch(0, forceBottom, 1000); }   // full reload of the kept journal
  catch(err){
    $('journallist').innerHTML = `<div class="row jrow"><div class="mut" style="grid-column:1/-1">${esc(String((err && err.message) || err))}</div></div>`;
  }finally{
    journalBusy = false;
    if(btn){
      btn.disabled = false;
      btn.classList.remove('busy');
      btn.innerHTML = original;
    }
  }
}

// ---- journal: clear by period and levels ----
let jclearLevels = new Set(JOURNAL_LEVELS);

function renderJClearLevels(){
  const box = $('jclearlevels'); if(!box) return;
  box.innerHTML = JOURNAL_LEVELS.map(l =>
    `<button type="button" class="pill-filter${jclearLevels.has(l) ? ' on' : ''}"`
    + ` data-cleve="${l}" aria-pressed="${String(jclearLevels.has(l))}">`
    + `${esc(journalLevelLabel(l))}</button>`).join('');
  const ok = $('jclearok');
  if(ok) ok.disabled = jclearLevels.size === 0;
}

function jclearPeriod(){
  const value = $('jclearperiod').value;
  if(value === 'custom'){
    return {from: fromLocalInput($('jclearfrom').value),
            to: fromLocalInput($('jclearto').value)};
  }
  if(value === 'all') return {from: null, to: null};
  const span = Number(value);
  const to = Date.now() / 1000;
  return {from: Number.isFinite(span) && span > 0 ? to - span : null, to};
}

function openJournalClear(){
  jclearLevels = new Set(JOURNAL_LEVELS);
  $('jclearperiod').value = 'all';
  $('jclearcustom').hidden = true;
  const now = Date.now() / 1000;
  $('jclearfrom').value = toLocalInput(now - 86400);
  $('jclearto').value = toLocalInput(now);
  renderJClearLevels();
  $('jclearmodal').classList.add('show');
}

function closeJournalClear(){
  $('jclearmodal').classList.remove('show');
}

async function submitJournalClear(){
  const period = $('jclearperiod').value;
  const {from, to} = jclearPeriod();
  if(period === 'custom' && (from === null || to === null)){
    showToast(t('journalClearInvalid'), true);
    return;
  }
  if((from === null) !== (to === null) || (from !== null && from >= to)){
    showToast(t('journalClearInvalid'), true);
    return;
  }
  if(!jclearLevels.size){ showToast(t('journalClearNoLevels'), true); return; }
  const btn = $('jclearok');
  btn.disabled = true;
  try{
    const body = {levels: [...jclearLevels]};
    if(from !== null){ body.from = from; body.to = to; }
    const res = await postJson('/api/journal/clear', body);
    const data = res.data || {};
    if(!res.ok || !data.ok) throw new Error(apiError(res));
    closeJournalClear();
    journalEntries = [];
    journalLast = 0;
    journalTotal = 0;
    await refreshJournal(true);
    showToast(t('journalCleared', {n: Number(data.removed || 0)}));
  }catch(err){
    showToast(String((err && err.message) || err), true);
  }finally{
    btn.disabled = false;
    renderJClearLevels();
  }
}

function closeJournal(){
  const modal = $('journalmodal');
  if(modal) modal.classList.remove('show');
  closeJournalClear();
  if(journalTimer){ clearInterval(journalTimer); journalTimer = null; }
}

function openJournal(opts){
  const o = opts || {};
  if(Array.isArray(o.levels) && o.levels.length){
    journalLevels = new Set([...journalLevels,
      ...o.levels.filter(l => JOURNAL_LEVELS.includes(l))]);
    saveJournalLevels();
  }
  journalQuery = String(o.query || '');
  if($('journalsearch')) $('journalsearch').value = journalQuery;
  setMenu(false);
  journalEntries = [];
  journalLast = 0;
  journalTotal = 0;
  renderJournalFilters();
  $('journallist').innerHTML = '';
  $('journalmodal').classList.add('show');
  refreshJournal(true);
  if(journalTimer) clearInterval(journalTimer);
  journalTimer = setInterval(() => {
    if(!ppHidden && !journalBusy) journalFetch(journalLast).catch(() => {});
  }, 3000);
}

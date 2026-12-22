// ---- raw frame viewer ----
const RAW_LIMIT = 100;
const RAW_MAX_FILE = 5 * 1024 * 1024;
const RAW_PERIOD_SEC = {hour: 3600, day: 86400, week: 604800};
const RAW_REPORT_CSS = 'body.rawreport{max-width:1180px;margin:0 auto;padding:24px}'
  + 'body.rawreport .rawdetail{overflow:visible;max-height:none}'
  + 'body.rawreport .rawfull{max-height:none}'
  + 'body.rawreport h1{font-size:22px;margin:0 0 12px}';
const rawState = {
  bases: [], base: '', baseCandidates: [], server: 'local',
  frames: [], selected: '', detail: null,
  source: null, total: 0, hasOlder: false, seq: 0,
  period: 'all', rangeFrom: null, rangeTo: null,
};

function rawErrorText(res){
  const data = res && res.data;
  const error = data && data.error;
  if(error === 'local only') return t('rawLocalOnly');
  if(error === 'remote raw unavailable') return t('rawRemoteUnsupported');
  if(error === 'remote raw file too large') return t('rawFileTooLarge');
  if(error === 'unknown server') return t('rawUnknownServer');
  return apiError(res);
}

function rawSafeBase(name){
  return String(name || '').trim().replace(/[^A-Za-z0-9_.-]/g, '_');
}

function rawServerList(){
  const list = (typeof servers !== 'undefined' && Array.isArray(servers))
    ? servers : [];
  const out = [];
  const local = list.find(s => s.id === 'local');
  out.push({id: 'local', label: local ? serverDisplayName(local) : t('srvLocal')});
  list.filter(s => s.id !== 'local').forEach(s =>
    out.push({id: s.id, label: serverDisplayName(s) || s.id}));
  if(!out.some(s => s.id === rawState.server))
    out.push({id: rawState.server, label: rawState.server});
  return out;
}

function rawSyncServerSelect(){
  const select = $('rawserver');
  if(!select) return;
  const list = rawServerList();
  select.innerHTML = list.map(s =>
    `<option value="${esc(s.id)}">${esc(s.label)}</option>`).join('');
  select.value = rawState.server;
  if(select.value !== rawState.server){
    select.value = 'local';
    rawState.server = 'local';
  }
}

function rawSetHint(text){
  const el = $('rawhint');
  if(el) el.textContent = text || '';
}

let rawBusyCount = 0;
function rawBusyStart(text){
  rawBusyCount++;
  const box = $('rawbusy');
  if(box){
    box.hidden = false;
    const label = $('rawbusytext');
    if(label) label.textContent = text || t('rawLoading');
  }
  const list = $('rawframes');
  if(list) list.setAttribute('aria-busy', 'true');
  const detail = $('rawdetail');
  if(detail) detail.setAttribute('aria-busy', 'true');
}

function rawBusyEnd(){
  rawBusyCount = Math.max(0, rawBusyCount - 1);
  if(rawBusyCount) return;
  const box = $('rawbusy');
  if(box) box.hidden = true;
  const list = $('rawframes');
  if(list) list.setAttribute('aria-busy', 'false');
  const detail = $('rawdetail');
  if(detail) detail.setAttribute('aria-busy', 'false');
}

async function rawWithBusy(text, fn){
  rawBusyStart(text);
  try{ return await fn(); }
  finally{ rawBusyEnd(); }
}

async function rawFetchJson(url){
  try{
    const r = await fetch(url, {cache: 'no-store'});
    const data = await r.json().catch(() => null);
    return {ok: r.ok, status: r.status, data};
  }catch(e){ return {ok: false, status: 0, data: null}; }
}

function rawPeriodRange(period, now, fromValue, toValue){
  if(period === 'custom'){
    const from = fromLocalInput(fromValue);
    const to = fromLocalInput(toValue);
    if(from === null && to === null) return null;
    if(from !== null && to !== null && from > to) return null;
    return {from, to};
  }
  const span = RAW_PERIOD_SEC[period] || 0;
  return {from: span ? now - span : null, to: null};
}

function rawSyncPeriodControls(){
  const select = $('rawperiod');
  if(!select) return;
  const journal = !!(rawState.source && rawState.source.type === 'journal');
  select.disabled = !journal;
  $('rawapply').disabled = !journal;
  $('rawfrom').disabled = !journal;
  $('rawto').disabled = !journal;
  $('rawcustom').hidden = !journal || select.value !== 'custom';
}

function rawApplyPeriod(){
  const select = $('rawperiod');
  const period = select ? select.value : 'all';
  const range = rawPeriodRange(period, Date.now() / 1000,
    $('rawfrom').value, $('rawto').value);
  if(!range){
    showToast(t('rawPeriodInvalid'), true);
    return false;
  }
  rawState.period = period;
  rawState.rangeFrom = range.from;
  rawState.rangeTo = range.to;
  rawSyncPeriodControls();
  if(rawState.source && rawState.source.type === 'journal')
    rawLoadFrames(rawState.source.base, null);
  return true;
}

function rawFrameKey(f){
  return String(f.ts) + '|' + String(f.protocol) + '|' + String(f.hex);
}

function rawHexBytes(hex){
  const text = String(hex || '');
  const out = [];
  for(let i = 0; i < text.length; i += 2) out.push(text.slice(i, i + 2));
  return out;
}

function rawBytesSpaced(hex){
  return rawHexBytes(hex).join(' ');
}

function rawLeHex(hex){
  const bytes = rawHexBytes(hex);
  bytes.reverse();
  return bytes.join('') || '--';
}

function rawPhaseName(code){
  return Number(code) === 4 ? t('rawPhaseFullName')
    : t('rawPhaseCodeName', {n: code});
}

function rawPhaseLabel(code){
  return Number(code) === 4 ? t('rawPhaseFull', {n: code})
    : t('rawPhaseCodeName', {n: code});
}

const RAW_STATE_KEYS = {0: 'rawStateIdle', 1: 'rawStateCharging',
                        2: 'rawStateDischarging', 4: 'rawStateFull'};

function rawStateName(code){
  const key = RAW_STATE_KEYS[Number(code)];
  return key ? t(key) : t('rawStateUnknown', {n: code});
}

function rawStateLabel(code){
  return RAW_STATE_KEYS[Number(code)]
    ? String(code) + ' = ' + rawStateName(code) : rawStateName(code);
}

function rawFieldValue(field){
  const value = field.value;
  switch(field.kind){
    case 'voltage': return ValueFormat.voltage(value) + ' V';
    case 'current': return ValueFormat.current(value) + ' A';
    case 'capacity': return ValueFormat.ampHours(value) + ' Ah';
    case 'percent': return ValueFormat.soc(value) + ' %';
    case 'code': return rawPhaseLabel(value);
    case 'state': return rawStateLabel(value);
    case 'status': {
      let text = '0x' + rawLeHex(field.raw);
      if(field.flags && field.flags.discharge_switch_off)
        text += ' (' + t('rawDischargeOff') + ')';
      return text;
    }
    default: return String(value === null || value === undefined ? '--' : value);
  }
}

function rawStatusSummary(map){
  const parts = [];
  if(map.current) parts.push(ValueFormat.current(map.current.value) + ' A');
  if(map.soc) parts.push(ValueFormat.soc(map.soc.value) + ' % SOC');
  if(map.bms_state) parts.push(rawStateName(map.bms_state.value));
  if(map.charge_phase){
    const code = map.charge_phase.value;
    parts.push(t('rawChargePhaseSummary',
      {n: code, label: rawPhaseName(code)}));
  }
  return parts.join(' | ');
}

function rawStatusFlags(map){
  const protect = map.protection ? map.protection.value : '--';
  const failure = map.failure ? map.failure.value : '--';
  const state = map.bms_state ? rawBytesSpaced(map.bms_state.raw) : '--';
  return t('rawStatusFlags', {protect, failure, state});
}

function rawMeta(detail){
  const source = detail.source || detail.base || t('rawPasteSource');
  const when = detail.ts
    ? new Date(Number(detail.ts) * 1000).toLocaleString() : '--';
  return `<div class="rawmeta">`
    + `<span>${esc(t('rawMetaSource', {source}))}</span>`
    + `<span>${esc(t('rawMetaTime', {time: when}))}</span>`
    + `<span>${esc(t('rawMetaFrame', {n: detail.length}))}</span>`
    + `<span>${esc(t('rawMetaProtocol', {id: detail.protocol}))}</span>`
    + `</div>`;
}

function rawStatusCard(detail, map){
  const f = detail.focus && map[detail.focus.key];
  if(!f) return '';
  const off = f.flags && f.flags.discharge_switch_off
    ? `<div class="rawstatusoff">${esc(t('rawDischargeOff'))}</div>` : '';
  return `<div class="rawstatus" title="${esc(t('rawStatusTip'))}">`
    + `<div><div class="rawstatuslabel">${esc(t('rawStatusTitle', {from: f.offset, to: f.offset + f.length - 1}))}</div>`
    + `<div class="rawstatusraw">${esc(rawBytesSpaced(f.raw))}</div></div>`
    + `<div><div class="rawsummary">${esc(rawStatusSummary(map))}</div>`
    + `<div class="rawflags">${esc(rawStatusFlags(map))}</div>${off}</div>`
    + `</div>`;
}

function rawByteStrip(detail, map){
  const focus = detail.focus;
  if(!focus) return '';
  const bytes = rawHexBytes(detail.hex);
  const start = Math.max(0, focus.offset - 4);
  const end = Math.min(bytes.length, focus.offset + focus.length + 4);
  const cells = bytes.slice(start, end).map((byte, i) => {
    const offset = start + i;
    const on = offset >= focus.offset && offset < focus.offset + focus.length;
    return `<div class="rawbyte${on ? ' on' : ''}" title="${esc(t('rawByteTip', {offset, hex: byte}))}">`
      + `<span>[${offset}]</span><b>${esc(byte)}</b></div>`;
  }).join('');
  const field = map[focus.key];
  const raw = rawBytesSpaced(field ? field.raw : '');
  return `<div class="rawsection">`
    + `<h4>${esc(t('rawBytesTitle', {from: start, to: end - 1}))}</h4>`
    + `<div class="rawbytes">${cells}</div>`
    + `<div class="rawhighlight">${esc(t('rawHighlighted', {from: focus.offset, to: focus.offset + focus.length - 1, raw}))}</div>`
    + `</div>`;
}

function rawFieldsTable(detail){
  const fields = detail.fields || [];
  if(!fields.length) return '';
  const head = `<div class="rawfield head">`
    + `<div>${esc(t('rawColOffset'))}</div>`
    + `<div>${esc(t('rawColRaw'))}</div>`
    + `<div>${esc(t('rawColField'))}</div>`
    + `<div>${esc(t('rawColValue'))}</div></div>`;
  const rows = fields.map(field => {
    const offset = field.length > 1
      ? `[${field.offset}..${field.offset + field.length - 1}]`
      : `[${field.offset}]`;
    const on = detail.focus && field.key === detail.focus.key;
    return `<div class="rawfield${on ? ' on' : ''}">`
      + `<div>${esc(offset)}</div>`
      + `<div class="rawhexcell">${esc(rawBytesSpaced(field.raw))}</div>`
      + `<div>${esc(t('rawField_' + field.key))}</div>`
      + `<div>${esc(rawFieldValue(field))}</div></div>`;
  }).join('');
  return `<div class="rawsection"><h4>${esc(t('rawDecodedFields'))}</h4>`
    + `<div class="rawfields">${head}${rows}</div></div>`;
}

function rawFullHex(detail){
  return `<div class="rawsection"><h4>${esc(t('rawFullFrame', {n: detail.length}))}</h4>`
    + `<pre class="rawfull">${esc(rawBytesSpaced(detail.hex))}</pre></div>`;
}

function rawDetailHtml(detail){
  const map = {};
  (detail.fields || []).forEach(field => { map[field.key] = field; });
  const parts = [rawMeta(detail)];
  if(detail.valid === false)
    parts.push(`<div class="hint rawinvalid">${esc(t('rawInvalidFrame'))}</div>`);
  else if(detail.unsupported)
    parts.push(`<div class="hint">${esc(t('rawUnsupported'))}</div>`);
  parts.push(rawStatusCard(detail, map));
  parts.push(rawByteStrip(detail, map));
  parts.push(rawFieldsTable(detail));
  parts.push(rawFullHex(detail));
  return parts.join('');
}

function rawRenderDetail(){
  const box = $('rawdetail');
  if(!box) return;
  const detail = rawState.detail;
  if(!detail){
    box.innerHTML = `<div class="rawempty mut">${esc(t('rawEmpty'))}</div>`;
    $('rawexport').disabled = true;
    return;
  }
  box.innerHTML = rawDetailHtml(detail);
  $('rawexport').disabled = false;
}

function rawFocusFrame(index){
  const box = $('rawframes');
  if(!box) return;
  const row = box.querySelector(`.rawframe[data-rawidx="${index}"]`);
  if(row){
    row.focus({preventScroll: true});
    if(row.scrollIntoView) row.scrollIntoView({block: 'nearest'});
  } else {
    box.focus();
  }
}

function rawRenderList(){
  const box = $('rawframes');
  if(!box) return;
  const active = document.activeElement;
  const keepFocus = !!(active && box.contains(active));
  const frames = rawState.frames || [];
  $('rawcount').textContent = rawState.total
    ? t('rawFileCount', {shown: frames.length, total: rawState.total})
    : (frames.length ? String(frames.length) : '');
  $('rawolder').hidden = !rawState.hasOlder
    || !rawState.source || rawState.source.type !== 'journal';
  rawSyncPeriodControls();
  if(!frames.length){
    box.innerHTML = `<div class="rawempty mut">${esc(t('rawEmpty'))}</div>`;
    if(keepFocus) box.focus();
    return;
  }
  box.innerHTML = frames.map((frame, index) => {
    const on = rawFrameKey(frame) === rawState.selected;
    const when = frame.ts
      ? new Date(Number(frame.ts) * 1000).toLocaleString()
      : t('rawPasteSource');
    const preview = frame.preview || {};
    const extra = [];
    if(preview.status_block) extra.push('S ' + preview.status_block);
    if(preview.soc !== undefined) extra.push(ValueFormat.soc(preview.soc) + ' %');
    return `<button type="button" class="rawframe${on ? ' on' : ''}" data-rawidx="${index}" role="option" aria-selected="${String(on)}" tabindex="-1" title="${esc(t('rawFrameTip', {time: when}))}">`
      + `<span class="rawframetime">${esc(when)}</span>`
      + `<span class="rawframemeta">${esc(frame.protocol)} · ${esc(String(frame.length))} B`
      + `${extra.length ? ' · ' + esc(extra.join(' · ')) : ''}</span>`
      + `</button>`;
  }).join('');
  if(keepFocus){
    const index = frames.findIndex(frame => rawFrameKey(frame) === rawState.selected);
    if(index >= 0) rawFocusFrame(index);
    else box.focus();
  }
}

async function rawSelectFrame(index){
  return rawWithBusy(t('rawLoading'), () => rawSelectFrameInner(index));
}

async function rawSelectFrameInner(index){
  const frame = rawState.frames[index];
  if(!frame) return;
  const seq = ++rawState.seq;
  rawState.selected = rawFrameKey(frame);
  rawRenderList();
  const source = rawState.source || {};
  const body = {protocol: frame.protocol, hex: frame.hex, ts: frame.ts};
  if(source.type === 'journal') body.base = source.base;
  if(source.type === 'file') body.source = source.name;
  if(source.type === 'paste') body.source = t('rawPasteSource');
  const res = await postJson('/api/raw/decode', body);
  if(seq !== rawState.seq) return;
  if(!res.ok || !res.data || !res.data.ok){
    const msg = rawErrorText(res);
    showToast(msg, true);
    rawSetHint(msg);
    return;
  }
  rawState.detail = res.data;
  rawSetHint('');
  rawRenderDetail();
}

async function rawLoadFrames(base, before){
  return rawWithBusy(t('rawLoading'), () => rawLoadFramesInner(base, before));
}

async function rawLoadFramesInner(base, before){
  if(!base) return;
  if(!before) rawSetHint('');
  const query = new URLSearchParams({base, limit: String(RAW_LIMIT)});
  if(rawState.server && rawState.server !== 'local')
    query.set('server', rawState.server);
  if(before) query.set('before', String(before));
  if(rawState.rangeFrom !== null) query.set('from', String(rawState.rangeFrom));
  if(rawState.rangeTo !== null) query.set('to', String(rawState.rangeTo));
  const res = await rawFetchJson('/api/raw/frames?' + query.toString());
  if(!res.ok || !res.data || !res.data.ok){
    const msg = rawErrorText(res);
    showToast(msg, true);
    rawSetHint(msg);
    return;
  }
  const frames = Array.isArray(res.data.frames) ? res.data.frames : [];
  rawState.source = {type: 'journal', base, server: rawState.server};
  rawState.total = 0;
  rawState.frames = before ? frames.concat(rawState.frames) : frames;
  rawState.hasOlder = frames.length >= RAW_LIMIT;
  rawRenderList();
  if(before) return;
  if(frames.length){
    await rawSelectFrame(frames.length - 1);
  } else {
    rawState.detail = null;
    rawState.selected = '';
    rawSetHint(t('rawEmpty'));
    rawRenderDetail();
  }
}

async function rawLoadSources(){
  return rawWithBusy(t('rawLoading'), rawLoadSourcesInner);
}

async function rawLoadSourcesInner(){
  rawSetHint('');
  rawSyncServerSelect();
  const query = new URLSearchParams({server: rawState.server || 'local'});
  const res = await rawFetchJson('/api/raw/sources?' + query.toString());
  if(!res.ok || !res.data || !res.data.ok){
    const msg = rawErrorText(res);
    rawState.bases = [];
    rawState.frames = [];
    rawState.detail = null;
    rawState.source = null;
    rawState.selected = '';
    rawState.total = 0;
    rawState.hasOlder = false;
    const select = $('rawbase');
    select.innerHTML = '';
    select.disabled = true;
    rawRenderList();
    rawRenderDetail();
    rawSetHint(msg);
    showToast(msg, true);
    return;
  }
  rawState.bases = Array.isArray(res.data.bases) ? res.data.bases : [];
  const select = $('rawbase');
  select.innerHTML = rawState.bases.map(base =>
    `<option value="${esc(base)}">${esc(base)}</option>`).join('');
  select.disabled = !rawState.bases.length;
  if(!rawState.bases.length){
    rawState.frames = [];
    rawState.detail = null;
    rawState.source = null;
    rawState.selected = '';
    rawState.total = 0;
    rawState.hasOlder = false;
    rawRenderList();
    rawRenderDetail();
    rawSetHint(t(rawState.server === 'local'
      ? 'rawNoJournal' : 'rawNoJournalRemote'));
    return;
  }
  const wantedList = (rawState.baseCandidates && rawState.baseCandidates.length
    ? rawState.baseCandidates : [rawState.base])
    .map(value => String(value || '').trim()).filter(Boolean);
  let found = '';
  for(const wanted of wantedList){
    found = rawState.bases.find(base => base === wanted)
      || rawState.bases.find(base =>
           base.toLowerCase() === wanted.toLowerCase()) || '';
    if(found) break;
  }
  const wanted = wantedList[0] || '';
  if(wanted && !found){
    select.insertAdjacentHTML('afterbegin',
      `<option value="${esc(wanted)}">${esc(wanted)}</option>`);
    select.value = wanted;
    rawState.base = wanted;
    rawState.frames = [];
    rawState.detail = null;
    rawState.source = null;
    rawState.selected = '';
    rawState.total = 0;
    rawState.hasOlder = false;
    rawRenderList();
    rawRenderDetail();
    rawSetHint(t('rawNoBase', {name: wanted}));
    return;
  }
  select.value = found || rawState.bases[0];
  rawState.base = select.value;
  rawState.baseCandidates = [rawState.base];
  await rawLoadFrames(select.value, null);
}

async function rawImportPayload(name, dataBase64){
  return rawWithBusy(t('rawLoading'), () => rawImportPayloadInner(name, dataBase64));
}

async function rawImportPayloadInner(name, dataBase64){
  rawSetHint(t('rawLoadingFile'));
  try{
    const res = await postJson('/api/raw/import',
      {name: name || '', data_base64: dataBase64});
    if(!res.ok || !res.data || !res.data.ok) throw new Error(rawErrorText(res));
    rawState.frames = res.data.frames || [];
    rawState.total = Number(res.data.total || rawState.frames.length);
    rawState.source = {type: 'file', name: res.data.name || name || ''};
    rawState.selected = '';
    rawState.detail = null;
    rawState.hasOlder = false;
    rawSetHint('');
    rawRenderList();
    if(rawState.frames.length) await rawSelectFrame(rawState.frames.length - 1);
    else rawRenderDetail();
  }catch(err){
    const msg = String((err && err.message) || err);
    showToast(msg, true);
    rawSetHint('');
  }
}

async function rawImportFile(file){
  return rawWithBusy(t('rawLoadingFile'), () => rawImportFileInner(file));
}

async function rawImportFileInner(file){
  if(!file) return;
  if(file.size > RAW_MAX_FILE){
    showToast(t('rawFileTooLarge'), true);
    return;
  }
  try{
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(reader.error || new Error('read failed'));
      reader.readAsDataURL(file);
    });
    const comma = dataUrl.indexOf(',');
    if(comma < 0) throw new Error(t('rawFileReadFailed'));
    await rawImportPayload(file.name, dataUrl.slice(comma + 1));
  }catch(err){
    const msg = String((err && err.message) || err);
    showToast(msg, true);
    rawSetHint('');
  }finally{
    $('rawfile').value = '';
  }
}

function rawBridgeError(result){
  const err = String((result && result.error) || '');
  if(err === 'file too large') return t('rawFileTooLarge');
  return err || t('rawFileReadFailed');
}

async function rawOpenFilePicker(){
  const api = window.pywebview && window.pywebview.api;
  if(api && typeof api.pick_raw_file === 'function'){
    rawSetHint(t('rawLoadingFile'));
    let result;
    try{ result = await api.pick_raw_file(); }
    catch(err){
      rawSetHint('');
      showToast(String((err && err.message) || err), true);
      return;
    }
    if(!result || result.cancelled){ rawSetHint(''); return; }
    if(!result.ok || !result.data_base64){
      rawSetHint('');
      showToast(rawBridgeError(result), true);
      return;
    }
    await rawImportPayload(result.name || '', result.data_base64);
    return;
  }
  const input = $('rawfile');
  if(input) input.click();
}

async function rawDecodeHex(){
  return rawWithBusy(t('rawLoading'), rawDecodeHexInner);
}

async function rawDecodeHexInner(){
  const text = $('rawhex').value.trim();
  if(!text){
    showToast(t('rawHexPh'), true);
    return;
  }
  const res = await postJson('/api/raw/decode',
    {hex: text, source: t('rawPasteSource')});
  if(!res.ok || !res.data || !res.data.ok){
    showToast(rawErrorText(res), true);
    return;
  }
  const detail = res.data;
  const frame = {
    ts: detail.ts || 0, protocol: detail.protocol, length: detail.length,
    hex: detail.hex, preview: {},
  };
  (detail.fields || []).forEach(field => {
    if(field.key === 'status_block' || field.key === 'soc')
      frame.preview[field.key] = field.value;
  });
  rawState.frames = [frame];
  rawState.total = 0;
  rawState.source = {type: 'paste'};
  rawState.selected = rawFrameKey(frame);
  rawState.hasOlder = false;
  rawState.detail = detail;
  rawSetHint('');
  rawRenderList();
  rawRenderDetail();
}

async function rawExportReport(){
  const detail = rawState.detail;
  if(!detail) return;
  let css = '';
  try{
    const r = await fetch('styles.css', {cache: 'no-store'});
    if(r.ok) css = await r.text();
  }catch(e){}
  const title = t('rawReportTitle', {protocol: detail.protocol});
  const html = '<!doctype html>\n<html lang="' + esc(lang) + '" data-theme="'
    + esc(resolvedTheme()) + '">\n<head><meta charset="utf-8">'
    + '<meta name="viewport" content="width=device-width,initial-scale=1">'
    + '<title>' + esc(title) + '</title><style>' + css + '\n'
    + RAW_REPORT_CSS + '</style></head><body class="rawreport"><h1>'
    + esc(title) + '</h1><div class="rawdetail">'
    + rawDetailHtml(detail) + '</div></body></html>';
  const stamp = detail.ts ? Math.floor(Number(detail.ts)) : 'frame';
  const name = ('decoded_' + String(detail.protocol || 'raw') + '_' + stamp + '.html')
    .replace(/[^a-z0-9_.-]+/gi, '_');
  const url = URL.createObjectURL(new Blob([html], {type: 'text/html;charset=utf-8'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  showToast(t('rawExported'));
}

function openRawViewer(opts){
  const o = opts || {};
  const hasBase = typeof o.base === 'string' && o.base.trim();
  if(typeof o.server === 'string' && o.server.trim())
    rawState.server = o.server.trim();
  else if(!hasBase)
    rawState.server = 'local';
  if(hasBase) rawState.base = o.base.trim();
  else if(!o.server) rawState.base = '';
  if(Array.isArray(o.candidates))
    rawState.baseCandidates = o.candidates
      .map(value => String(value || '').trim()).filter(Boolean);
  else if(hasBase)
    rawState.baseCandidates = [rawState.base];
  else
    rawState.baseCandidates = [];
  setMenu(false);
  $('rawmodal').classList.add('show');
  rawState.frames = [];
  rawState.detail = null;
  rawState.source = null;
  rawState.selected = '';
  rawState.total = 0;
  rawState.hasOlder = false;
  rawState.period = 'all';
  rawState.rangeFrom = null;
  rawState.rangeTo = null;
  if($('rawperiod')) $('rawperiod').value = 'all';
  rawState.seq++;
  rawRenderList();
  rawRenderDetail();
  rawLoadSources();
}

function openRawFromDevice(){
  const x = editingDevice;
  if(!x) return;
  const server = (x.server && x.server !== 'local') ? x.server : 'local';
  const candidates = [...new Set([
    x.log_name,
    rawSafeBase(x.name),
    rawSafeBase(x.original_name),
  ].map(value => String(value || '').trim()).filter(Boolean))];
  const base = candidates[0] || String(x.name || x.original_name || '');
  closeDevice();
  openRawViewer({server, base, candidates});
}

function closeRawViewer(){
  const modal = $('rawmodal');
  if(modal) modal.classList.remove('show');
  rawState.seq++;
}

$('rawclose').onclick = closeRawViewer;
$('rawreload').onclick = () => rawLoadSources();
$('rawopenfile').onclick = rawOpenFilePicker;
$('rawolder').onclick = () => {
  const oldest = rawState.frames[0];
  if(oldest && rawState.source && rawState.source.type === 'journal')
    rawLoadFrames(rawState.source.base, oldest.ts);
};
$('rawserver').onchange = e => {
  rawState.server = e.target.value || 'local';
  rawState.base = '';
  rawState.baseCandidates = [];
  rawLoadSources();
};
$('rawbase').onchange = e => {
  rawState.base = e.target.value;
  rawState.baseCandidates = [rawState.base];
  rawLoadFrames(rawState.base, null);
};
$('rawperiod').onchange = () => {
  if($('rawperiod').value === 'custom'){
    const now = Date.now() / 1000;
    if(!$('rawfrom').value) $('rawfrom').value = toLocalInput(now - 3600);
    if(!$('rawto').value) $('rawto').value = toLocalInput(now);
    rawSyncPeriodControls();
    return;
  }
  rawApplyPeriod();
};
$('rawapply').onclick = rawApplyPeriod;
$('rawfile').onchange = e => rawImportFile(e.target.files && e.target.files[0]);
$('rawdecodehex').onclick = rawDecodeHex;
$('rawhex').addEventListener('keydown', e => {
  if(e.key === 'Enter'){ e.preventDefault(); rawDecodeHex(); }
});
$('rawframes').addEventListener('click', e => {
  const btn = e.target.closest('[data-rawidx]');
  if(btn) rawSelectFrame(Number(btn.dataset.rawidx));
});
$('rawframes').addEventListener('keydown', e => {
  const frames = rawState.frames || [];
  if(!frames.length) return;
  const current = frames.findIndex(f => rawFrameKey(f) === rawState.selected);
  const cur = current < 0 ? frames.length - 1 : current;
  let next = cur;
  if(e.key === 'ArrowDown') next = Math.min(frames.length - 1, cur + 1);
  else if(e.key === 'ArrowUp') next = Math.max(0, cur - 1);
  else if(e.key === 'Home') next = 0;
  else if(e.key === 'End') next = frames.length - 1;
  else if(e.key === 'PageDown') next = Math.min(frames.length - 1, cur + 10);
  else if(e.key === 'PageUp') next = Math.max(0, cur - 10);
  else return;
  e.preventDefault();
  if(next !== current) rawSelectFrame(next);
});
$('rawexport').onclick = rawExportReport;

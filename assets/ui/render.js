function flagsHtml(protocol, d){
  if(d.protect === undefined || d.failure === undefined) return '<span class="mut">--</span>';
  const f = BmsFlags.decode(protocol, d.protect, d.failure);
  if(!f.available) return '<span class="mut">--</span>';
  if(!f.hasProtection && !f.hasFault){
    return '';
  }
  const raw = t('flagsRawTip', {protect: f.protect, failure: f.failure});
  const parts = [];
  if(f.hasProtection){
    const text = BmsFlags.label(f, t);
    const tip = `${t('protectTip', {names: text})} ${raw}`;
    parts.push(`<span class="badge warn" title="${esc(tip)}">${esc(text)}</span>`);
  }
  if(f.hasFault){
    const tip = `${t('faultTip', {failure: f.failure})} ${raw}`;
    parts.push(`<span class="badge bad" title="${esc(tip)}">F:${esc(f.failure)}</span>`);
  }
  return parts.join(' ');
}

function render(){
  renderChips();
  renderScan();
  renderServerWarnings();
  renderRange();
  const x = cur();
  if(selectedHistory && (!x || selectedHistory.id !== x.id)) selectedHistory = null;
  const selected = selectedHistory;
  const st = connState(x);
  const on = !selected && st === 'live';
  const avail = selected ? true : hasData(x);
  const g = isGroup(x);
  const dotState = (serverDown || st === 'offline') ? 'off'
    : (on ? 'on' : (st === 'paused' ? 'paused' : 'wait'));
  const dotClass = `dot ${dotState}${dotMotionClass(x, on)}`;
  if($('dot').className !== dotClass) $('dot').className = dotClass;
  const pageTitle = x ? (isGroup(x) && capLabel(x) ? `${x.name} · ${capLabel(x)}` : x.name) : 'Power Peasant';
  $('name').textContent = (x && x.remote) ? `${pageTitle} · ${x.server_name || x.server}` : pageTitle;
  $('edit').style.display = x ? '' : 'none';
  let statusText;
  if(selected){
    const when = new Date(selected.ts * 1000).toLocaleString();
    statusText = t('archiveStatus', {err: t('freshArchive'), ago: when});
  }
  else if(serverDown) statusText = t('monitorOffline');
  else if(!x) statusText = t('noBatteries');
  else if(on) statusText = g
    ? t('grpStatus', {on:x.data.online, tot:x.data.members_total,
                      mode:t(x.data.mode === 'parallel' ? 'parallel' : 'series')})
    : t('liveStatus', {time:new Date(x.updated*1000).toLocaleTimeString(), n:x.polls});
  else if(x.paused) statusText = archiveText(x, t('monitorPaused'));
  else if(avail){
    const err = x.error && !/^(starting|scanning|connecting)/.test(String(x.error))
      ? deviceErrorText(x) : '';
    statusText = archiveText(x, err || t('noLink'));
  } else statusText = deviceErrorText(x) || t(st === 'offline' ? 'noLink' : 'connecting');
  if(g && !on && x && x.data && x.data.members_total > 0){
    statusText = `[${x.data.online || 0}/${x.data.members_total}] · ${statusText}`;
  }
  $('status').textContent = statusText;
  $('status').title = selected ? statusText
    : ((avail && !on) ? archiveTitle(x) : deviceMeta(x));

  const d = selected ? selected.data : (avail ? x.data : {});
  $('pack').textContent = avail ? ValueFormat.voltage((d.pack_mv||0)/1000) : '--';
  $('cur').textContent = avail ? ValueFormat.current(d.current_a) : '--';
  $('pow').textContent = avail ? ValueFormat.power(d.power_w) : '--';
  $('soc').textContent = avail ? ValueFormat.soc(d.soc) : '--';
  // Live and selected archive snapshots both carry enough data for the
  // remaining-time estimate; only an empty/offline view has no estimate.
  const te = (on || selected)
    ? (g ? (groupTimeEstimate(d) || timeEstimate(d)) : timeEstimate(d))
    : null;
  $('time').textContent = te ? fmtDuration(te.sec) : '--';
  $('time').title = te
    ? t(te.mode === 'charge' ? 'timeToFull' : 'timeToEmpty')
      + (g ? ` · ${t(d.mode === 'series' ? 'series' : 'parallel')}` : '')
      + (g && Number(d.time_excluded) > 0
         ? ` · ${t('timeExcluded', {n: d.time_excluded})}` : '')
    : '';
  $('rem').textContent = avail ? ValueFormat.ampHours(saneRemaining(d)) : '--';
  $('rem').title = avail && remOverCapacity(d)
    ? remOverCapText(d, d.remaining_ah, d.fcc_ah) : '';
  const anomalies = (avail && !g) ? anomaliesFor(d) : [];
  const anomalyFor = code => anomalies.find(a => a.code === code);
  setWarn($('warnRem'), anomalyFor('rem_gt_fcc'));
  setWarn($('warnSoc'), anomalyFor('soc_range'));
  setWarn($('warnPack'), anomalyFor('pack_mismatch'));
  $('fcc').textContent = avail ? ((g && d.partial && d.cap_total_ah)
    ? `${ValueFormat.ampHours(d.fcc_ah)} / ${ValueFormat.ampHours(d.cap_total_ah)}` : ValueFormat.ampHours(d.fcc_ah)) : '--';
  $('ct').textContent = avail && d.cell_temp_c !== null && d.cell_temp_c !== undefined ? ValueFormat.integer(d.cell_temp_c) : '--';
  $('mt').textContent = avail && d.mos_temp_c !== null && d.mos_temp_c !== undefined ? ValueFormat.integer(d.mos_temp_c) : '--';
  $('soh').textContent = avail && d.soh !== null && d.soh !== undefined ? ValueFormat.integer(d.soh) : '--';
  $('cyc').textContent = avail ? ValueFormat.integer(d.cycles) : '--';
  $('dah').textContent = avail ? ValueFormat.ampHours(d.discharged_ah) : '--';
  $('flags').innerHTML = (!avail ? '--' : flagsHtml(x && x.protocol, d))
    + (avail ? bmsStateBadge(d) : '');
  renderGroupAlerts(avail && g ? d : null);
  document.querySelectorAll('.grid').forEach(el => el.classList.toggle('stale', avail && !on));

  $('cells').classList.toggle('stale', avail && !on);
  if(g){
    $('sectitle').textContent = t('members');
    $('delta').textContent = avail ? t('deltaMax', {v:d.delta_mv}) : '--';
    $('delta').className = 'badge ' + (!avail?'':(d.delta_mv<=T.dOk?'ok':(d.delta_mv<=T.dWarn?'warn':'bad')));
    $('bal').textContent = t(x.data.mode === 'parallel' ? 'parallel' : 'series');
    $('bal').className = 'badge grp';
    $('bal').style.display = '';
    $('celllegend').style.display = 'none';
    const packs = (x.data.members || [])
      .filter(m => m.pack_v !== undefined && m.pack_v !== null)
      .map(m => m.pack_v * 1000);
    if(avail && packs.length > 1){
      const spread = Math.round(Math.max(...packs) - Math.min(...packs));
      $('vspread').textContent = t('vSpread', {v:spread});
      $('vspread').className = 'badge ' + (spread<=T.pOk?'ok':(spread<=T.pBad?'warn':'bad'));
      $('vspread').title = t('vSpreadTip');
      $('vspread').style.display = '';
    } else {
      $('vspread').style.display = 'none';
    }
    $('cells').innerHTML = avail
      ? `<div class="row mem head"><div>${t('battery')}</div><div class="num">${t('voltage')}</div>
         <div class="num">${t('currentS')}</div><div class="num">SOC</div>
         <div class="num">${t('deltaCell')}</div><div class="num">${t('temp')}</div></div>`
        + (x.data.members||[]).map(memberRow).join('')
      : '';
    document.querySelectorAll('.row.mem[data-dev]').forEach(el => {
      if(el.dataset.known === '1' && el.dataset.dev){
        el.onclick = () => select(el.dataset.dev);
      }
      el.ondblclick = (event) => {
        event.preventDefault();
        focusGroupMember({id: el.dataset.dev, server: el.dataset.server,
                          name: el.dataset.name});
      };
    });
  } else {
    $('sectitle').textContent = t('cells');
    $('vspread').style.display = 'none';
    $('celllegend').style.display = avail ? '' : 'none';
    const cells = d.cells_mv || [];
    if(!avail || !cells.length){
      $('cells').innerHTML=''; $('delta').textContent='--'; $('bal').textContent='--';
      $('delta').className='badge'; $('bal').className='badge';
      $('bal').style.display='';
    } else {
      const max = Math.max(...cells), min = Math.min(...cells);
      const dmv = d.delta_mv;
      const hi = cells.indexOf(max) + 1, lo = cells.indexOf(min) + 1;
      // Balancing bars keep the cell level colour; the animated stripes use
      // the configured charge / discharge (or idle) colour. The source (highest)
      // and sink (lowest) cells are always animated, plus any BMS-flagged cells.
      const cur = Number(d.current_a);
      const fallbackDir = cur > 0.005 ? 'charge'
        : (cur < -0.005 ? 'discharge'
          : ((d.state === 'discharging' || d.bms_state === 'discharging') ? 'discharge'
            : ((d.state === 'charging' || d.bms_state === 'charging') ? 'charge' : 'idle')));
      const bal = d.balance_cells || [];
      const balActive = bal.length > 0;
      const roleAt = (i) => {
        if(!balActive) return '';
        if(max > min && cells[i] === max) return 'source';
        if(max > min && cells[i] === min) return 'sink';
        return ((d.balance_mask >> i) & 1) ? 'flag' : '';
      };
      // The giving cell (highest, source) discharges -> right to left; the
      // receiving cell (lowest, sink) charges -> left to right. Other flagged
      // cells follow the pack current direction.
      const dirFor = (role) => role === 'source' ? 'discharge'
        : (role === 'sink' ? 'charge' : fallbackDir);
      const stripeFor = (dir) => dir === 'charge' ? 'var(--soc-charge)'
        : (dir === 'discharge' ? 'var(--soc-discharge)' : 'var(--soc-idle)');
      $('cells').innerHTML = `<div class="row head cellrow"><div>#</div><div>${t('level')}</div>
        <div class="num">${t('voltage')}</div></div>` +
        cells.map((mv,i)=>{
          const role = roleAt(i), dir = dirFor(role);
          return cellRow(i,mv,min,max,role,{hi, lo, dmv, dir, stripe:stripeFor(dir)});
        }).join('');
      $('delta').textContent = t('deltaVal', {v:dmv});
      $('delta').className = 'badge ' + (dmv<=T.dOk?'ok':(dmv<=T.dWarn?'warn':'bad'));
      // an idle balancer says nothing useful; show the badge only when cells
      // are actually being balanced
      $('bal').style.display = bal.length ? '' : 'none';
      $('bal').className = 'badge ' + (bal.length?'warn':'');
      if(bal.length){
        $('bal').textContent = max > min
          ? t('balancingFlow', {cells:bal.join(', '), from:hi, to:lo})
          : t('balancing', {list:bal.join(', ')});
        $('bal').title = t('balancingTip', {
          cells:bal.join(', '), from:hi, to:lo,
          vmax:ValueFormat.voltage(max/1000), vmin:ValueFormat.voltage(min/1000),
          delta:dmv});
      } else {
        $('bal').textContent = '';
        $('bal').title = '';
      }
    }
  }
  const cellsBtn = $('metrics').querySelector('[data-m="cells"]');
  cellsBtn.disabled = g;
  cellsBtn.title = g ? t('cellsGroupHint') : '';
  if(g && metric === 'cells') metric = 'pack';
  syncMetricButtons();
  renderGroupOverlayBar();
  drawChart();
  updateBusy();
  if(typeof ppSyncMotion === 'function') ppSyncMotion();
}

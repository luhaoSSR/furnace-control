/* Furnace Control Web App - frontend logic (no external deps) */
(function(){
  'use strict';
  const $ = id => document.getElementById(id);

  let paused = false;
  let lastAlertId = -1;
  let audioCtx = null;
  let histPoints = null;
  let histName = null;
  let livePts = [];

  // ---------- helpers ----------
  async function api(url, opts){
    try{
      const r = await fetch(url, opts);
      return await r.json();
    }catch(e){ console.error('API', url, e); return null; }
  }
  function toast(msg, err){
    const t = $('toast');
    t.textContent = msg;
    t.className = 'toast show' + (err ? ' err' : '');
    clearTimeout(t._timer);
    t._timer = setTimeout(()=>{ t.className='toast'; }, 3500);
  }
  function beep(times){
    try{
      if(!audioCtx) audioCtx = new (window.AudioContext||window.webkitAudioContext)();
      let t = audioCtx.currentTime;
      for(let i=0;i<times;i++){
        const o = audioCtx.createOscillator(), g = audioCtx.createGain();
        o.connect(g); g.connect(audioCtx.destination);
        o.frequency.value = 880; o.type='sine';
        g.gain.setValueAtTime(0.0001, t);
        g.gain.exponentialRampToValueAtTime(0.25, t+0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, t+0.22);
        o.start(t); o.stop(t+0.24);
        t += 0.34;
      }
    }catch(e){}
  }
  const phaseText = {idle:'空闲',ramp:'升温中',hold:'保温中',cool:'随炉冷却',done:'已完成'};

  // ---------- connection ----------
  let cfg = null;
  async function loadConfig(){
    cfg = await api('/api/config');
    if(!cfg) return;
    $('modeSelect').value = cfg.wireless ? '1' : '0';
    $('baudInput').value = cfg.baud;
    $('addrInput').value = cfg.addr;
  }
  async function loadPorts(){
    const ports = await api('/api/ports');
    if(ports && ports.length){
      const sel = $('portSelect'); const cur = sel.value;
      sel.innerHTML = '';
      ports.forEach(p=>{ const o=document.createElement('option'); o.value=p; o.textContent=p; sel.appendChild(o); });
      // prefer the configured port, else keep current selection
      const want = (cfg && cfg.port && ports.includes(cfg.port)) ? cfg.port : (ports.includes(cur) ? cur : ports[0]);
      sel.value = want;
    }
  }
  async function connect(){
    const port = $('portSelect').value;
    const baud = parseInt($('baudInput').value, 10) || 19200;
    const addr = parseInt($('addrInput').value, 10) || 0;
    const wireless = $('modeSelect').value === '1';
    toast('正在连接 '+port+' ...');
    const r = await api('/api/connect', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({port, baud, addr, wireless})});
    if(r && r.ok){ toast(r.msg); beep(1); }
    else toast((r&&r.msg)||'连接失败', true);
    refreshState();
  }
  async function disconnect(){
    const r = await api('/api/disconnect', {method:'POST'});
    if(r) toast(r.msg);
    refreshState();
  }

  // ---------- state ----------
  function setConn(on, warn){
    $('connDot').className = 'dot ' + (warn?'dot-warn':on?'dot-on':'dot-off');
    $('connText').textContent = warn?'链路异常':on?'已连接':'未连接';
  }
  async function refreshState(){
    const s = await api('/api/state');
    if(!s) return;
    setConn(s.connected, s.connected && !s.link_ok);
    $('pvVal').textContent = s.pv!=null ? s.pv.toFixed(1) : '--.-';
    $('svVal').textContent = s.sv!=null ? s.sv.toFixed(1) : '--.-';
    $('mvVal').textContent = s.mv!=null ? s.mv : '--';
    $('mvBar').style.width = (s.mv!=null?Math.min(100,Math.abs(s.mv)):0)+'%';
    $('pvSub').textContent = s.last_ok ? ('更新于 '+s.last_ok.split(' ')[1]) : '等待数据';
  }
  async function refreshLive(){
    if(paused) return;
    const d = await api('/api/live');
    if(!d) return;
    const run = d.run || {};
    $('phaseVal').textContent = phaseText[run.phase] || run.phase || '空闲';
    $('elapsed').textContent = (run.elapsed_s||0).toFixed(1);
    const badge = $('runBadge');
    if(run.active){
      badge.textContent = phaseText[run.phase]||'运行中';
      badge.className = 'badge ' + (run.phase==='hold'?'badge-hold':run.phase==='cool'?'badge-cool':'badge-run');
      $('btnStart').disabled = true; $('btnStop').disabled = false;
    }else{
      badge.textContent = run.abort ? '已中止' : (run.phase==='done'?'已完成':'待机');
      badge.className = 'badge badge-idle';
      $('btnStart').disabled = false; $('btnStop').disabled = true;
    }
    // chart
    const pts = d.points || [];
    livePts = pts;
    $('chartEmpty').style.display = pts.length ? 'none' : 'flex';
    drawChart('liveChart', pts, false);
    if(pts.length>1){
      const t0=pts[0][0], t1=pts[pts.length-1][0];
      $('chartRange').textContent = '时间范围: '+fmtDur(t1-t0)+'  ('+pts.length+' 点)';
    }
    // alerts
    renderAlerts(d.alerts||[]);
  }
  function fmtDur(sec){
    sec=Math.round(sec);
    const h=Math.floor(sec/3600), m=Math.floor((sec%3600)/60), s=sec%60;
    return h? h+'h'+m+'m' : m? m+'m'+s+'s' : s+'s';
  }

  // ---------- chart drawing ----------
  function drawChart(canvasId, pts, isHistory){
    const cv = $(canvasId), ctx = cv.getContext('2d');
    const dpr = window.devicePixelRatio||1;
    const w = cv.clientWidth, h = cv.clientHeight;
    if(cv.width!==w*dpr || cv.height!==h*dpr){ cv.width=w*dpr; cv.height=h*dpr; }
    ctx.setTransform(dpr,0,0,dpr,0,0);
    ctx.clearRect(0,0,w,h);
    if(!pts || pts.length<1) return;
    const padL=44, padR=40, padT=14, padB=26;
    const cw=w-padL-padR, ch=h-padT-padB;
    // scales
    let maxT=Math.max(100, ...pts.map(p=>p[1]||0), ...pts.map(p=>p[2]||0));
    maxT = Math.ceil(maxT/100)*100;
    const t0=pts[0][0], t1=pts[pts.length-1][0], span=Math.max(1,(t1-t0)/60);
    const X = t => padL + ((t-t0)/60/span)*cw;
    const Y = v => padT + ch - (v/maxT)*ch;
    // grid + axes
    ctx.strokeStyle='#263244'; ctx.lineWidth=1; ctx.fillStyle='#7b8899'; ctx.font='10px sans-serif';
    for(let i=0;i<=4;i++){
      const y=padT+ch-(i/4)*ch;
      ctx.beginPath(); ctx.moveTo(padL,y); ctx.lineTo(w-padR,y); ctx.stroke();
      ctx.textAlign='right'; ctx.fillText((maxT*i/4).toFixed(0), padL-6, y+3);
    }
    ctx.textAlign='center';
    for(let i=0;i<=4;i++){
      const x=padL+(i/4)*cw;
      ctx.fillText(((span*i/4)).toFixed(0)+'min', x, h-8);
    }
    // phase bands (history)
    if(isHistory){
      let segStart=null, segPhase=null;
      for(let i=0;i<pts.length;i++){
        const ph=pts[i][4];
        if(ph!==segPhase){
          if(segStart!==null && segPhase==='hold'){
            ctx.fillStyle='rgba(255,184,77,.08)';
            ctx.fillRect(X(segStart),padT,X(pts[i][0]||pts[i-1][0])-X(segStart),ch);
          }
          segStart=pts[i][0]; segPhase=ph;
        }
      }
    }
    // series: [t,pv,sv,mv,phase]
    function line(idx,color,width,scaleFn){
      ctx.strokeStyle=color; ctx.lineWidth=width; ctx.beginPath();
      let started=false;
      for(const p of pts){
        const v=scaleFn(p[idx]); if(v==null||isNaN(v)) continue;
        const x=X(p[0]), y=Y(v);
        if(!started){ctx.moveTo(x,y);started=true;}else ctx.lineTo(x,y);
      }
      ctx.stroke();
    }
    line(2,'#4fa8ff',1.5,v=>v);           // SV
    line(1,'#ff6b4a',2,v=>v);              // PV
    // MV on right axis 0-100 mapped to bottom third
    const Ymv = v => padT+ch-(Math.min(100,Math.abs(v||0))/100)*(ch*0.35);
    ctx.strokeStyle='#3fd38a'; ctx.lineWidth=1.2; ctx.beginPath();
    let st=false;
    for(const p of pts){ const x=X(p[0]), y=Ymv(p[3]); if(!st){ctx.moveTo(x,y);st=true;}else ctx.lineTo(x,y); }
    ctx.stroke();
    ctx.fillStyle='#3fd38a'; ctx.textAlign='left';
    ctx.fillText('MV%', w-padR+4, padT+10);
  }

  // ---------- alerts ----------
  function renderAlerts(list){
    const box = $('eventLog');
    if(!list.length){ box.innerHTML='<div class="log-empty">暂无事件</div>'; return; }
    // beep + toast for new action/error alerts
    for(const a of list){
      if(a.id>lastAlertId){
        if(a.kind==='action'||a.kind==='error'){ beep(a.kind==='error'?2:5); toast(a.msg, a.kind==='error'); }
        lastAlertId=a.id;
      }
    }
    let html='';
    [...list].reverse().forEach(a=>{
      const pv = a.pv!=null ? ('<span class="log-pv">'+Number(a.pv).toFixed(1)+'&deg;C</span>') : '';
      html += '<div class="log-item kind-'+a.kind+'"><span class="log-time">'+a.time.split(' ')[1]+'</span><span class="log-msg">'+esc(a.msg)+'</span>'+pv+'</div>';
    });
    box.innerHTML = html;
  }
  function esc(s){ return (s||'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])); }

  // ---------- control ----------
  function estimate(){
    const tgt=+$('inTarget').value||0, rate=+$('inRate').value||1;
    const pv=parseFloat($('pvVal').textContent)||25;
    const full=$('inFullPower').checked;
    $('inRate').disabled = full;
    let txt;
    if(full){
      txt='预计：⚡ 全功率最快升温（不设速率上限，实际约 20–30 °C/min）到 '+tgt.toFixed(0)+' °C + 保温 '+($('inHold').value||0)+' min + 随炉冷却';
    }else{
      const ramp=Math.max(0,(tgt-pv)/rate);
      txt='预计：升温约 '+ramp.toFixed(0)+' min + 保温 '+($('inHold').value||0)+' min + 随炉冷却';
    }
    $('estText').textContent = txt;
  }
  async function startRun(){
    const full=$('inFullPower').checked;
    const body={
      target_c:+$('inTarget').value, rate_cpm:+$('inRate').value,
      full_power:full,
      hold_min:+$('inHold').value, cool_to:+$('inCool').value,
      cool_mode:$('inCoolMode').value,
      max_run_min:+$('inMaxRun').value,
      alert1_c:+$('inA1').value||0, alert1_msg:$('inA1Msg').value,
      alert2_c:+$('inA2').value||0, alert2_msg:$('inA2Msg').value
    };
    const r = await api('/api/control/start', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    if(r&&r.ok){ toast('实验已启动，炉子开始升温'); beep(1); lastAlertId=-1; setTimeout(refreshLive,300); }
    else toast((r&&r.msg)||'启动失败', true);
  }
  async function stopRun(){
    if(!confirm('确定停止实验？将立即停止加热并恢复仪表参数。')) return;
    const r = await api('/api/control/stop', {method:'POST'});
    if(r&&r.ok) toast('已停止'); else toast((r&&r.msg)||'停止失败', true);
  }

  // ---------- history ----------
  async function loadRuns(){
    const runs = await api('/api/runs');
    const box = $('runList');
    if(!runs || !runs.length){ box.innerHTML='<div class="log-empty">暂无历史数据</div>'; return; }
    let html='';
    runs.forEach(r=>{
      html += '<div class="run-item'+(r.name===histName?' active':'')+'" data-name="'+esc(r.name)+'">'+
              '<div class="rn">'+esc(r.name.replace('run-','').replace('.csv',''))+'</div>'+
              '<div class="rd">'+r.rows+' 点 · 峰值 '+(r.peak!=null?r.peak.toFixed(0):'--')+'&deg;C · '+r.mtime+'</div></div>';
    });
    box.innerHTML = html;
    box.querySelectorAll('.run-item').forEach(el=>{
      el.onclick = ()=> loadRunData(el.dataset.name);
    });
  }
  async function loadRunData(name){
    histName = name;
    $('histEmpty').style.display='none';
    $('btnExportJpg').disabled = false;
    $('btnExportCsv').disabled = false;
    const d = await api('/api/runs/'+encodeURIComponent(name));
    if(!d) return;
    histPoints = d.points;
    drawChart('historyChart', histPoints, true);
    loadRuns();
  }

  // ---------- export ----------
  function openExportModal(){
    if(!histName){ toast('请先选择一个实验', true); return; }
    $('exportModal').classList.add('open');
  }
  function closeExportModal(){ $('exportModal').classList.remove('open'); }
  function doExport(){
    if(!histName) return;
    const style = (document.querySelector('input[name=exStyle]:checked')||{}).value || 'literature';
    const q = new URLSearchParams({
      style, dpi: $('exDpi').value, lang: $('exLang').value,
      title: $('exTitle').value.trim(),
      mv: $('exMv').checked ? '1':'0',
      grid: $('exGrid').checked ? '1':'0'
    });
    const url = '/api/export/'+encodeURIComponent(histName)+'?'+q.toString();
    toast('正在生成高分辨率图片...');
    fetch(url).then(r=>{
      if(!r.ok) throw new Error('export failed');
      return r.blob().then(blob=>({blob, cd:r.headers.get('Content-Disposition')}));
    }).then(({blob,cd})=>{
      const m = cd && cd.match(/filename="?([^";]+)"?/);
      const fname = m ? m[1] : (histName.replace('.csv','')+'-'+style+'.jpg');
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob); a.download = fname;
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
      URL.revokeObjectURL(a.href);
      closeExportModal(); toast('图片已导出: '+fname); beep(1);
    }).catch(e=>{ toast('导出失败: '+e.message, true); });
  }
  function exportCsv(){
    if(!histName){ toast('请先选择一个实验', true); return; }
    const url = '/api/download/'+encodeURIComponent(histName);
    const a = document.createElement('a'); a.href=url; a.download=histName;
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    toast('CSV 已导出: '+histName);
  }

  // ---------- init ----------
  function bind(){
    $('btnConnect').onclick = connect;
    $('btnDisconnect').onclick = disconnect;
    $('btnStart').onclick = startRun;
    $('btnStop').onclick = stopRun;
    $('btnPause').onclick = ()=>{ paused=!paused; $('btnPause').textContent=paused?'继续':'暂停'; };
    $('btnRefreshRuns').onclick = loadRuns;
    $('btnExportJpg').onclick = openExportModal;
    $('btnExportCsv').onclick = exportCsv;
    $('btnCloseModal').onclick = closeExportModal;
    $('btnCancelExport').onclick = closeExportModal;
    $('btnDoExport').onclick = doExport;
    $('exportModal').onclick = e=>{ if(e.target===$('exportModal')) closeExportModal(); };
    $('btnClearLog').onclick = ()=>{ $('eventLog').innerHTML='<div class="log-empty">暂无事件</div>'; };
    ['inTarget','inRate','inHold','inCool'].forEach(id=>$(id).addEventListener('input',estimate));
    $('inFullPower').addEventListener('change',estimate);
    window.addEventListener('resize', ()=>{
      drawChart('liveChart', livePts, false);
      if(histPoints) drawChart('historyChart', histPoints, true);
    });
  }
  async function init(){
    bind(); estimate();
    await loadConfig();
    await loadPorts();
    await refreshState();
    await refreshLive();
    await loadRuns();
    setInterval(refreshState, 1500);
    setInterval(refreshLive, 2000);
    setInterval(loadRuns, 20000);
  }
  // keep last points for resize
  const origRefresh = refreshLive;
  document.addEventListener('DOMContentLoaded', init);
})();

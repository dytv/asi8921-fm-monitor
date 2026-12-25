const FIELD_LO = 30, FIELD_HI = 90;   // 场强竖条量程
const VOL_LO = -60, VOL_HI = 0;       // 音量竖条量程
// 广播电视习惯的多色 LED 音量表分区（dBFS）：绿 < -18，黄 -18~-6，红 > -6
const LED_N = 20;
const LED_STEP = (VOL_HI - VOL_LO) / LED_N;      // 3 dB/格
const ledZone = (i) => {
  const db = VOL_LO + (i + 0.5) * LED_STEP;
  return db < -18 ? 'g' : db < -6 ? 'y' : 'r';
};
let CFG = null, CH = {}, cur = null, curMin = 180, SYS = {};

/* ---------------- 建列：每个频道占一列 ---------------- */
function buildRow(c) {
  const el = document.createElement('div');
  el.className = 'col';
  el.dataset.ch = c.id;
  el.dataset.status = 'offline';
  el.innerHTML = `
    <div class="col-head">
      <div class="h1"><span class="badge">CH${c.id}</span>
        <i class="recdot" title="自动录音"></i>
        <span class="pill offline">离线</span></div>
      <div class="cname">${c.name}</div>
      <div class="freq"><b class="fval">${c.freq_mhz.toFixed(1)}</b><small>MHz</small></div>
    </div>
    <div class="bars">
      <div class="barunit">
        <div class="vbar field"><div class="fill"></div>
          <div class="thr" style="bottom:${((c.field_min - FIELD_LO) / (FIELD_HI - FIELD_LO) * 100).toFixed(1)}%"></div>
        </div>
        <div class="vval fv">--</div>
        <div class="cap">dBμV/m</div>
      </div>
      <div class="barunit">
        <div class="gauge">
          <div class="vbar led"><div class="cells"></div></div>
          <div class="scale"></div>
        </div>
        <div class="vval vv">--</div>
        <div class="cap">dBFS</div>
      </div>
    </div>
    <div class="kv">
      <div><span>载噪比</span><b class="cnr">--</b></div>
      <div><span>调制</span><b class="dev">--</b></div>
      <div><span>载波偏移</span><b class="off">--</b></div>
      <div><span>导频</span><b class="pil">--</b></div>
    </div>
    <canvas class="spark" width="180" height="46"></canvas>
    <div class="msg">等待数据…</div>
    <div class="acts">
      <button class="listen">监听</button>
      <button class="rec">录音</button>
      <button class="detail">详情</button>
    </div>`;
  // 生成 20 段 LED 灯柱（自下而上）
  const box = el.querySelector('.cells');
  const cells = [];
  for (let i = 0; i < LED_N; i++) {
    const d = document.createElement('i');
    d.className = 'cell ' + ledZone(i);
    box.appendChild(d);
    cells.push(d);
  }
  el._cells = cells;
  // 音量表右侧 dBFS 刻度（0 / −6 / −18 / −30 / −45 / −60）
  const scale = el.querySelector('.scale');
  [[0, '0'], [-6, '−6'], [-18, '−18'], [-30, '−30'], [-45, '−45'], [-60, '−60']].forEach(([db, txt]) => {
    const s = document.createElement('span');
    s.style.bottom = ((db - VOL_LO) / (VOL_HI - VOL_LO) * 100).toFixed(1) + '%';
    s.textContent = txt;
    if (db > -6) s.className = 'hot';
    scale.appendChild(s);
  });
  el.querySelector('.detail').onclick = () => openDetail(c.id);
  el.querySelector('.listen').onclick = (e) => toggleListen(c.id, e.target);
  el.querySelector('.rec').onclick = (e) => toggleRecord(c.id, e.target);
  el.querySelector('.cname').onclick = () => openDetail(c.id);
  return el;
}

/* ---------------- 实时刷新 ---------------- */
function setLadder(cells, db, peakDb) {
  const lit = Math.max(0, Math.min(LED_N, Math.ceil((db - VOL_LO) / LED_STEP)));
  const pk = Math.max(-1, Math.min(LED_N - 1, Math.floor((peakDb - VOL_LO) / LED_STEP)));
  for (let i = 0; i < LED_N; i++) {
    const on = i < lit;
    if (cells[i]._on !== on) { cells[i]._on = on; cells[i].classList.toggle('on', on); }
    const isPk = on && i === pk;
    if (cells[i]._pk !== isPk) { cells[i]._pk = isPk; cells[i].classList.toggle('pk', isPk); }
  }
}

function updateRow(c) {
  const el = document.querySelector(`.col[data-ch="${c.id}"]`);
  if (!el) return;
  const q = (s) => el.querySelector(s);
  if (c.offair) el.dataset.offair = '1'; else delete el.dataset.offair;
  el.dataset.status = c.status;
  const pill = q('.pill');
  pill.className = 'pill ' + c.status;
  pill.textContent = ({ ok: '正常', warn: '预警', alarm: '报警', offline: '离线' })[c.status] || c.status;

  if (c.field_dbuv !== null && c.field_dbuv !== undefined) {
    const h = Math.max(0, Math.min(1, (c.field_dbuv - FIELD_LO) / (FIELD_HI - FIELD_LO)));
    q('.vbar.field .fill').style.height = (h * 100).toFixed(1) + '%';
    q('.fv').textContent = c.field_dbuv.toFixed(1);
    q('.cnr').innerHTML = c.cnr_db === null ? '--' : `${c.cnr_db.toFixed(1)}<small>dB</small>`;
    q('.dev').innerHTML = `${c.dev_pct.toFixed(0)}<small>%</small>`;
    q('.off').innerHTML = `${c.offset_hz > 0 ? '+' : ''}${(c.offset_hz / 1000).toFixed(2)}<small>k</small>`;
    q('.pil').innerHTML = (c.pilot_pct === null || c.pilot_pct === undefined) ? '--'
      : `${c.pilot_pct.toFixed(1)}<small>%${c.stereo ? ' ▲' : ''}</small>`;
  }
  setLadder(el._cells, c.audio_dbfs, c.peak_dbfs);
  q('.vv').textContent = c.audio_dbfs.toFixed(1);

  const msg = q('.msg');
  msg.textContent = (c.alarms && c.alarms.length) ? c.alarms[0]
    : (c.warns && c.warns.length) ? c.warns[0]
      : (c.online ? `导频 ${c.stereo ? '立体声' : '单声道'} · 指标在门限内` : (c.err || '接收机离线'));
  msg.className = 'msg ' + ((c.alarms && c.alarms.length) ? 'alarm'
    : (c.warns && c.warns.length) ? 'warn' : '');

  // 录音按钮状态：录制中 / 转码中 / 空闲
  const rb = q('.rec');
  const rec = c.rec || { active: false };
  const dot = q('.recdot');
  if (dot) dot.classList.toggle('on', !!rec.active);
  rb.classList.remove('rec-on', 'busy');
  if (rec.active) {
    rb.classList.add('rec-on');
    rb.textContent = fmtDur(rec.seconds);
    rb.title = `${rec.name}\n录制中，点击停止（停止后自动转码为 ${rec.format.toUpperCase()}）`;
  } else if (rec.encoding) {
    rb.classList.add('busy');
    rb.textContent = '转码中';
    rb.title = `正在转为 ${rec.format.toUpperCase()}：${rec.name}`;
  } else {
    rb.textContent = rec.window_blocked ? '时段外' : '录音';
    rb.title = rec.window_blocked
      ? `当前不在录音时段（${(SYS.record_window || {}).text || ''}），到点自动开始`
      : '开始录制该路音频（MP3 192 kbps）';
    if (rec.window_blocked) rb.classList.add('busy');
  }

  drawTrend(q('.spark'), c.trend || [], { lo: FIELD_LO, hi: FIELD_HI, auto: true });
}

function fmtDur(s) {
  s = Math.round(s || 0);
  const m = Math.floor(s / 60), ss = s % 60;
  return m >= 60 ? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}:${String(ss).padStart(2, '0')}`
    : `${String(m).padStart(2, '0')}:${String(ss).padStart(2, '0')}`;
}

/* ---------------- 趋势曲线 ---------------- */
function setupCanvas(cv, hCss) {
  const dpr = window.devicePixelRatio || 1;
  const w = cv.clientWidth || cv.width, h = hCss || cv.clientHeight || cv.height;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
    cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
  }
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  return { ctx, w, h };
}

function drawTrend(cv, data, opt) {
  const { ctx, w, h } = setupCanvas(cv);
  if (!data || data.length < 2) return;
  let lo = opt.auto ? Math.min(...data) : opt.lo;
  let hi = opt.auto ? Math.max(...data) : opt.hi;
  if (hi - lo < 6) { const c = (hi + lo) / 2; lo = c - 3; hi = c + 3; }
  lo -= 1; hi += 1;
  const X = (i) => i / (data.length - 1) * (w - 2) + 1;
  const Y = (v) => h - 4 - Math.max(0, Math.min(1, (v - lo) / (hi - lo))) * (h - 8);
  ctx.beginPath();
  data.forEach((v, i) => (i ? ctx.lineTo(X(i), Y(v)) : ctx.moveTo(X(i), Y(v))));
  ctx.strokeStyle = '#39c9f2'; ctx.lineWidth = 1.4; ctx.stroke();
  ctx.lineTo(X(data.length - 1), h); ctx.lineTo(X(0), h); ctx.closePath();
  const g = ctx.createLinearGradient(0, 0, 0, h);
  g.addColorStop(0, '#39c9f244'); g.addColorStop(1, '#39c9f200');
  ctx.fillStyle = g; ctx.fill();
}

/* ---------------- 详情：历史曲线 ---------------- */
const CHARTS = [
  { key: 'field', title: '场强（dBμV/m）', color: '#39c9f2', ref: 'field_min', fixed: [30, 90] },
  { key: 'cnr', title: '载噪比（dB）', color: '#a78bfa', ref: 'cnr_min', fixed: [0, 45] },
  { key: 'audio', title: '音频电平（dBFS，含峰值）', color: '#22c55e', second: 'peak', fixed: [-60, 0] },
  { key: 'dev', title: '调制（%）', color: '#f59e0b', ref: 100, fixed: [0, 120] },
];

function buildCharts() {
  document.getElementById('d-charts').innerHTML = CHARTS.map((c, i) => `
    <div class="chart">
      <div class="ct"><span>${c.title}</span><span class="cstat" data-i="${i}"></span></div>
      <canvas data-i="${i}" width="480" height="132"></canvas>
    </div>`).join('');
}

function drawChart(idx, rows) {
  const cfg = CHARTS[idx];
  const cv = document.querySelector(`#d-charts canvas[data-i="${idx}"]`);
  if (!cv) return;
  const { ctx, w, h } = setupCanvas(cv, 132);
  const pad = { l: 36, r: 8, t: 8, b: 16 };
  const vals = rows.map((r) => r[cfg.key]).filter((v) => v !== null && v !== undefined);
  if (!vals.length) {
    ctx.fillStyle = '#7c93a6'; ctx.font = '12px sans-serif';
    ctx.fillText('该时段无数据', 12, h / 2);
    return;
  }
  const lo = cfg.fixed[0], hi = cfg.fixed[1];
  const X = (i) => pad.l + i / Math.max(1, rows.length - 1) * (w - pad.l - pad.r);
  const Y = (v) => h - pad.b - (Math.max(lo, Math.min(hi, v)) - lo) / (hi - lo) * (h - pad.t - pad.b);
  ctx.strokeStyle = '#16232e'; ctx.fillStyle = '#7c93a6'; ctx.font = '10px sans-serif';
  for (let k = 0; k <= 4; k++) {
    const v = lo + (hi - lo) * k / 4, y = Y(v);
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
    ctx.fillText(v.toFixed(0), 4, y + 3);
  }
  if (cfg.ref !== undefined) {
    const rv = typeof cfg.ref === 'string' ? (CH[cur] && CH[cur].cfg ? CH[cur].cfg[cfg.ref] : null) : cfg.ref;
    if (rv !== null && rv !== undefined) {
      const y = Y(rv);
      ctx.beginPath(); ctx.setLineDash([4, 4]); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y);
      ctx.strokeStyle = '#ef444488'; ctx.stroke(); ctx.setLineDash([]);
    }
  }
  const line = (key, color, width) => {
    const pts = rows.map((r, i) => [i, r[key]]).filter((p) => p[1] !== null && p[1] !== undefined);
    if (pts.length < 2) return;
    ctx.beginPath();
    pts.forEach(([i, v], k) => (k ? ctx.lineTo(X(i), Y(v)) : ctx.moveTo(X(i), Y(v))));
    ctx.strokeStyle = color; ctx.lineWidth = width; ctx.stroke();
  };
  if (cfg.second) line(cfg.second, '#93c5a8', 1);
  line(cfg.key, cfg.color, 1.6);
  ctx.fillStyle = '#7c93a6';
  const t0 = rows[0].ts, t1 = rows[rows.length - 1].ts;
  for (let k = 0; k <= 3; k++) {
    const t = t0 + (t1 - t0) * k / 3;
    const s = new Date(t * 1000).toLocaleTimeString('zh-CN', { hour12: false }).slice(0, 5);
    const x = pad.l + (w - pad.l - pad.r) * k / 3;
    ctx.fillText(s, Math.min(x, w - 34), h - 4);
  }
  const sum = document.querySelector(`#d-charts .cstat[data-i="${idx}"]`);
  if (sum) {
    const avg = vals.reduce((a, b) => a + b, 0) / vals.length;
    sum.textContent = `均 ${avg.toFixed(1)} · 峰 ${Math.max(...vals).toFixed(1)}`;
  }
}

async function loadHistory() {
  const rows = await (await fetch(`/api/history/${cur}?minutes=${curMin}&max_points=400`)).json();
  const rs = rows.rows || [];
  CHARTS.forEach((_, i) => drawChart(i, rs));
  document.getElementById('d-stat').textContent = rs.length
    ? `共 ${rs.length} 个采样点，${new Date(rs[0].ts * 1000).toLocaleString('zh-CN', { hour12: false })} 起`
    : '当前时间段暂无历史数据（服务刚启动或该路未运行）';
}

function openDetail(chId) {
  cur = chId;
  const c = (CH[chId] && CH[chId].cfg) || {};
  document.getElementById('d-title').textContent = `CH${chId} · ${c.name || ''}`;
  document.getElementById('d-sub').textContent = `${(c.freq_mhz || 0).toFixed(1)} MHz · 设备 #${c.device}`;
  document.getElementById('detail').classList.remove('hidden');
  renderChips();
  loadHistory();
}

function renderChips() {
  const m = CH[cur] && CH[cur].m;
  const box = document.getElementById('d-chips');
  if (!m) { box.innerHTML = '<div class="chip">等待实时数据</div>'; return; }
  const f = (v, u = '', d = 1) => (v === null || v === undefined) ? '--' : `${Number(v).toFixed(d)}${u}`;
  const chips = [
    ['场强', f(m.field_dbuv, ' dBμV/m')], ['音量 RMS', f(m.audio_dbfs, ' dBFS')],
    ['峰值', f(m.peak_dbfs, ' dBFS')], ['载噪比', f(m.cnr_db, ' dB')],
    ['调制', f(m.dev_pct, ' %', 0)], ['载波偏移', f(m.offset_hz === null ? null : m.offset_hz / 1000, ' kHz', 2)],
    ['导频', f(m.pilot_pct, ' %')], ['状态', ({ ok: '正常', warn: '预警', alarm: '报警', offline: '离线' })[m.status] || '--'],
  ];
  box.innerHTML = chips.map(([k, v]) => `<div class="chip">${k}<b>${v}</b></div>`).join('');
}

/* ---------------- 日志管理 ---------------- */
const fmtSize = (n) => n > 1048576 ? (n / 1048576).toFixed(1) + ' MB' : (n / 1024).toFixed(1) + ' KB';
const fmtTime = (t) => new Date(t * 1000).toLocaleString('zh-CN', { hour12: false });

async function loadLogs(filterCh) {
  const d = await (await fetch('/api/logs')).json();
  document.getElementById('l-sub').textContent =
    `日志目录：${d.dir}/ · 保留 ${d.retention_days} 天 · 共 ${d.files.length} 个文件`;
  const body = document.getElementById('logbody');
  const files = filterCh ? d.files.filter((f) => f.ch === filterCh) : d.files;
  if (!files.length) {
    body.innerHTML = '<div class="empty">暂无日志文件。服务运行 1 分钟后开始按通道按天写入。</div>';
    return;
  }
  body.innerHTML = files.map((f) => `
    <div class="logrow">
      <div>CH${String(f.ch).padStart(2, '0')}</div>
      <div class="fn" title="${f.name}">${f.name}</div>
      <div>${fmtSize(f.size)}</div>
      <div>${fmtTime(f.mtime)}</div>
      <div class="act">
        <button data-dl="${encodeURIComponent(f.name)}">下载</button>
        <button class="danger" data-del="${encodeURIComponent(f.name)}">删除</button>
      </div>
    </div>`).join('');
  body.querySelectorAll('[data-dl]').forEach((b) => {
    b.onclick = () => {
      const name = decodeURIComponent(b.dataset.dl);
      const a = document.createElement('a');
      a.href = `/api/logs/${encodeURIComponent(name)}`;
      a.download = name;
      a.click();
    };
  });
  body.querySelectorAll('[data-del]').forEach((b) => {
    b.onclick = async () => {
      const name = decodeURIComponent(b.dataset.del);
      if (!confirm(`确定删除日志 ${name}？此操作不可恢复。`)) return;
      const r = await fetch(`/api/logs/${encodeURIComponent(name)}`, { method: 'DELETE' });
      if (r.ok) loadLogs(filterCh); else alert('删除失败');
    };
  });
}

/* ---------------- 录音 ---------------- */
async function toggleRecord(ch, btn) {
  const m = CH[ch] && CH[ch].m;
  const active = m && m.rec && m.rec.active;
  if (m && m.rec && m.rec.encoding) return;
  const url = `/api/record/${ch}/${active ? 'stop' : 'start'}`;
  const r = await fetch(url, { method: 'POST' });
  if (!r.ok) { alert('录音操作失败'); return; }
  const info = await r.json();
  if (m) m.rec = info;
  btn.textContent = info.active ? '停止 00:00' : (info.encoding ? '转码中' : '录音');
  btn.classList.toggle('rec-on', !!info.active);
}

let recFilter = null;
async function loadRecords(filterCh) {
  recFilter = filterCh === undefined ? recFilter : filterCh;
  const d = await (await fetch('/api/recordings')).json();
  const body = document.getElementById('rbody');
  let files = d.files;
  if (recFilter) files = files.filter((f) => f.ch === recFilter);
  document.getElementById('r-sub').textContent =
    `录音目录：${d.dir}/ · 保留 ${d.retention_days} 天 · 共 ${d.files.length} 个文件`
    + (recFilter ? ` · 仅 CH${recFilter}` : '');
  const live = Object.values(CH).filter((x) => x.m && x.m.rec && x.m.rec.active);
  const winHtml = `<div class="live">录音时段：${d.window_text}`
    + `${d.window_enabled ? `（时段外自动停止录制）` : '（全天录制）'}`
    + `　·　每段 ${d.segment_minutes} 分钟自动切段，保留 ${d.retention_days} 天</div>`;
  const liveHtml = winHtml + (live.length ? `<div class="live">自动录制中：${live.map((x) =>
    `CH${x.m.id} ${fmtDur(x.m.rec.seconds)}`).join('　')}</div>` : '');
  if (!files.length) {
    body.innerHTML = liveHtml + '<div class="empty">暂无录音文件。点击任意通道行的「录音」按钮开始录制。</div>';
    return;
  }
  body.innerHTML = liveHtml + files.map((f) => {
    const url = `/api/recordings/${encodeURIComponent(f.name)}`;
    const playable = f.format === 'mp3' || f.format === 'wav';
    const player = playable
      ? `<audio controls preload="none" src="${url}"></audio>`
      : `<span class="dim">AC-3 编码，浏览器不能内嵌播放，请下载后用播放器收听</span>`;
    return `
    <div class="reccard" data-name="${f.name}">
      <div class="rc-h">
        <span class="badge">CH${String(f.ch).padStart(2, '0')}</span>
        <span class="rc-name" title="${f.name}">${f.name}</span>
        <span class="dim">${fmtDur(f.seconds)} · ${fmtSize(f.size)} · ${fmtTime(f.mtime)}</span>
      </div>
      ${player}
      <div class="rc-act">
        <a class="plbtn" href="${url}" download>下载</a>
        <button class="danger" data-del="${encodeURIComponent(f.name)}">删除</button>
      </div>
    </div>`;
  }).join('');
  body.querySelectorAll('[data-del]').forEach((b) => {
    b.onclick = async () => {
      const name = decodeURIComponent(b.dataset.del);
      if (!confirm(`确定删除录音 ${name}？`)) return;
      const r = await fetch(`/api/recordings/${encodeURIComponent(name)}`, { method: 'DELETE' });
      if (r.ok) loadRecords(); else alert('删除失败（正在录制或文件不可用）');
    };
  });
}

/* ---------------- 音频监听 ---------------- */
const players = {};
async function toggleListen(ch, btn) {
  if (players[ch]) {
    players[ch].stop(); delete players[ch];
    btn.classList.remove('on'); btn.textContent = '监听';
    return;
  }
  // 采样率必须与实际采集一致（8921 卡为 48 kHz，SDR 链路为 32 kHz），否则声音被拉长变调
  const rate = (CFG && (CFG.capture_rate || CFG.audio_rate)) || 32000;
  const ctx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: rate, latencyHint: 'interactive' });
  await ctx.resume();
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws/audio/${ch}`);
  ws.binaryType = 'arraybuffer';
  // 抖动缓冲：先垫 0.4 s 再播。网络或服务端节拍偶尔晚 20~30 ms 时由缓冲吸收，
  // 只有真的断流（缓冲耗尽）才重新对时，避免每块都留 50 ms 空洞造成断续。
  const LEAD = 0.4;
  let next = ctx.currentTime + LEAD;
  let rebuf = 0;
  ws.onmessage = (ev) => {
    if (!ev.data || ev.data.byteLength < 2) return;
    const i16 = new Int16Array(ev.data);
    const buf = ctx.createBuffer(1, i16.length, rate);
    const d = buf.getChannelData(0);
    for (let i = 0; i < i16.length; i++) d[i] = i16[i] / 32768;
    const src = ctx.createBufferSource();
    src.buffer = buf; src.connect(ctx.destination);
    if (next < ctx.currentTime + 0.02) {      // 欠载：重新垫缓冲
      next = ctx.currentTime + LEAD * 0.6;
      rebuf++;
    }
    src.start(next); next += buf.duration;
  };
  players[ch] = {
    rebufs: () => rebuf,
    stop() { try { ws.close(); } catch (e) {} ctx.close(); },
  };
  btn.classList.add('on'); btn.textContent = '停止';
}

/* ---------------- 断播报警：弹窗 + 声音 ---------------- */
const ALARM = {
  on: true,            // 铃声开关
  muted: false,        // 本次报警已确认静音
  suppressed: false,   // 处于报警生效时段外，只记录不提示
  ctx: null,
  timer: null,
  items: new Map(),    // ch -> {name, freq, reason, seconds, field, audio, cnr}
  prev: {},            // ch -> 上一次 offair 状态
};

function ensureAudio() {
  if (!ALARM.ctx) {
    try {
      ALARM.ctx = new (window.AudioContext || window.webkitAudioContext)();
    } catch (e) { return null; }
  }
  if (ALARM.ctx.state === 'suspended') ALARM.ctx.resume();
  const hint = document.getElementById('siren-hint');
  if (hint) hint.textContent = '声音报警已启用（浏览器需一次点击授权）';
  return ALARM.ctx;
}

// 双音警报：880 Hz / 620 Hz 交替，每 0.45 s 一次
function startSiren() {
  if (!ALARM.on || ALARM.muted || ALARM.timer) return;
  const ctx = ensureAudio();
  if (!ctx) return;
  let high = true;
  const beep = () => {
    const o = ctx.createOscillator(), g = ctx.createGain(), now = ctx.currentTime;
    o.type = 'square';
    o.frequency.value = high ? 880 : 620;
    g.gain.setValueAtTime(0.0001, now);
    g.gain.exponentialRampToValueAtTime(0.09, now + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, now + 0.34);
    o.connect(g); g.connect(ctx.destination);
    o.start(now); o.stop(now + 0.36);
    high = !high;
  };
  beep();
  ALARM.timer = setInterval(beep, 450);
}

function stopSiren() {
  if (ALARM.timer) { clearInterval(ALARM.timer); ALARM.timer = null; }
}

function renderAlarmPanel() {
  const list = document.getElementById('a-list');
  const rows = [...ALARM.items.values()];
  document.getElementById('a-sub').textContent = rows.length
    ? `${rows.length} 路断播 · ${new Date().toLocaleTimeString('zh-CN', { hour12: false })}`
    : '全部恢复';
  list.innerHTML = rows.map((r) => `
    <div class="arow">
      <div class="ach"><span class="badge">CH${r.id}</span><b>${r.freq.toFixed(1)} MHz</b>
        <span class="aname">${r.name}</span></div>
      <div class="areason">${r.reason}</div>
      <div class="avals">
        <span>场强 <b>${r.field === null ? '--' : r.field.toFixed(1)}</b> dBμV/m</span>
        <span>音频 <b>${r.audio === null ? '--' : r.audio.toFixed(1)}</b> dBFS</span>
        <span>CNR <b>${r.cnr === null ? '--' : r.cnr.toFixed(1)}</b> dB</span>
        <span>持续 <b>${Math.round(r.seconds)}</b> s</span>
      </div>
      <div class="aact">
        <button data-detail="${r.id}">查看详情</button>
        <button data-listen="${r.id}">监听</button>
      </div>
    </div>`).join('');
  list.querySelectorAll('[data-detail]').forEach((b) => {
    b.onclick = () => { document.getElementById('alarm').classList.add('hidden'); openDetail(+b.dataset.detail); };
  });
  list.querySelectorAll('[data-listen]').forEach((b) => {
    b.onclick = (e) => toggleListen(+b.dataset.listen, e.target);
  });
}

function raiseAlarm(c) {
  ALARM.items.set(c.id, {
    id: c.id, name: c.name, freq: c.freq_mhz, reason: c.offair_reason || '断播',
    seconds: c.offair_s, field: c.field_dbuv, audio: c.audio_dbfs, cnr: c.cnr_db,
  });
  ALARM.muted = false;
  document.getElementById('alarm').classList.remove('hidden');
  renderAlarmPanel();
  startSiren();
}

function clearAlarm(c) {
  ALARM.items.delete(c.id);
  if (ALARM.items.size === 0) {
    stopSiren();
    document.getElementById('alarm').classList.add('hidden');
  } else {
    renderAlarmPanel();
  }
}

function watchOffair(c) {
  if (ALARM.suppressed) {          // 报警时段外：只记录状态，不弹窗不响铃
    ALARM.prev[c.id] = c.offair;
    return;
  }
  const was = ALARM.prev[c.id];
  if (was === undefined) {           // 首帧：已经在断播的通道也要弹窗
    ALARM.prev[c.id] = c.offair;
    if (c.offair) raiseAlarm(c);
    return;
  }
  if (c.offair && !was) raiseAlarm(c);
  else if (!c.offair && was) clearAlarm(c);
  else if (c.offair) {
    ALARM.items.set(c.id, {
      id: c.id, name: c.name, freq: c.freq_mhz, reason: c.offair_reason || '断播',
      seconds: c.offair_s, field: c.field_dbuv, audio: c.audio_dbfs, cnr: c.cnr_db,
    });
    if (!document.getElementById('alarm').classList.contains('hidden')) renderAlarmPanel();
  }
  ALARM.prev[c.id] = c.offair;
}

/* ---------------- 系统设置：全局 + 分频道 ---------------- */
const SET = { data: null };

function field(o) {
  const label = o.unit ? `${o.label}（${o.unit}）` : o.label;
  const cls = o.cls ? ` ${o.cls}` : '';
  if (o.type === 'check') {
    return `<label class="f chk${cls}"><input type="checkbox" data-k="${o.key}" ${o.val ? 'checked' : ''}>${label}</label>`;
  }
  if (o.type === 'select') {
    const opts = o.opts.map(([v, t]) =>
      `<option value="${v}" ${String(v) === String(o.val) ? 'selected' : ''}>${t}</option>`).join('');
    return `<label class="f${cls}">${label}<select data-k="${o.key}">${opts}</select></label>`;
  }
  const type = o.type === 'text' ? 'text' : 'number';
  return `<label class="f${cls}">${label}<input type="${type}" data-k="${o.key}" value="${o.val ?? ''}"`
    + `${type === 'number' ? ' step="any"' : ''}></label>`;
}

function renderGlobal(s) {
  document.getElementById('s-global').innerHTML = `
    <div class="setgroup">
      <h3>录音与存储</h3>
      <div class="setrow">
        ${field({ key: 'record_auto', label: '时段内自动录制（时段内常开，时段外自动停）', type: 'check', val: s.record_auto, cls: 'wide' })}
        ${field({ key: 'record_format', label: '录音格式', type: 'select', val: s.record_format,
                  opts: [['mp3', 'MP3'], ['ac3', 'AC-3'], ['wav', 'WAV 无损']] })}
        ${field({ key: 'record_bitrate', label: '录音码率', type: 'text', val: s.record_bitrate })}
        ${field({ key: 'record_segment_minutes', label: '自动切段时长', val: s.record_segment_minutes, unit: '分钟' })}
        ${field({ key: 'record_max_minutes', label: '单次录制上限', val: s.record_max_minutes, unit: '分钟' })}
        ${field({ key: 'record_retention_days', label: '录音保留', val: s.record_retention_days, unit: '天' })}
        ${field({ key: 'retention_days', label: '日志保留', val: s.retention_days, unit: '天' })}
      </div>
    </div>
    <div class="setgroup">
      <h3>录音工作时段 · 时段内自动开始，时段外自动停止以节省磁盘</h3>
      <div class="setrow">
        ${field({ key: 'record_window_enabled', label: '启用录音时段', type: 'check', val: s.record_window_enabled })}
        ${field({ key: 'record_window_start', label: '开始（HH:MM）', type: 'text', val: s.record_window_start })}
        ${field({ key: 'record_window_end', label: '结束（HH:MM，可写 24:00）', type: 'text', val: s.record_window_end })}
      </div>
    </div>
    <div class="setgroup">
      <h3>报警生效时段 · 时段外仍监测记录，但不弹窗、不响铃</h3>
      <div class="setrow">
        ${field({ key: 'alarm_window_enabled', label: '启用报警时段', type: 'check', val: s.alarm_window_enabled })}
        ${field({ key: 'alarm_window_start', label: '开始（HH:MM）', type: 'text', val: s.alarm_window_start })}
        ${field({ key: 'alarm_window_end', label: '结束（HH:MM，可写 24:00）', type: 'text', val: s.alarm_window_end })}
      </div>
    </div>`;
}

function renderChannels(chans) {
  const box = document.getElementById('s-channels');
  box.innerHTML = chans.map((c) => `
    <div class="setch ${c.enabled ? '' : 'off'}" data-ch="${c.id}">
      <div class="sch">
        <span class="badge">CH${c.id}</span>
        <b class="ctitle">${c.name || '（未命名）'}</b>
        <span class="tag">设备 #${c.device} · 天线系数 ${c.af_db} dB/m</span>
      </div>
      <div class="setrow">
        ${field({ key: 'enabled', label: '启用该路', type: 'check', val: c.enabled })}
        ${field({ key: 'name', label: '节目名称', type: 'text', val: c.name })}
        ${field({ key: 'freq_mhz', label: '频率', val: c.freq_mhz ?? '', unit: 'MHz' })}
        ${field({ key: 'device', label: '接收机设备号', val: c.device, unit: 'RTL-SDR 序号' })}
        ${field({ key: 'gain_db', label: '接收增益', val: c.gain_db, unit: 'dB' })}
        ${field({ key: 'field_min_dbuv', label: '场强报警门限', val: c.thresholds.field_min_dbuv, unit: 'dBμV/m' })}
        ${field({ key: 'field_warn_dbuv', label: '场强预警门限', val: c.thresholds.field_warn_dbuv, unit: 'dBμV/m' })}
        ${field({ key: 'cnr_min_db', label: '载噪比门限', val: c.thresholds.cnr_min_db, unit: 'dB' })}
        ${field({ key: 'audio_min_dbfs', label: '节目静音门限', val: c.thresholds.audio_min_dbfs, unit: 'dBFS' })}
        ${field({ key: 'field_cut_dbuv', label: '断播场强门限', val: c.thresholds.field_cut_dbuv, unit: 'dBμV/m' })}
        ${field({ key: 'offair_seconds', label: '断播判定时长', val: c.thresholds.offair_seconds, unit: '秒' })}
      </div>
    </div>`).join('');
  box.querySelectorAll('.setch').forEach((el) => {
    const sync = () => {
      el.classList.toggle('off', !el.querySelector('[data-k="enabled"]').checked);
      el.querySelector('.ctitle').textContent =
        el.querySelector('[data-k="name"]').value.trim() || '（未命名）';
    };
    el.addEventListener('input', sync);
    el.addEventListener('change', sync);
  });
}

async function openSettings() {
  document.getElementById('settings').classList.remove('hidden');
  const msg = document.getElementById('s-msg');
  msg.className = 'dim';
  msg.textContent = '读取中…';
  try {
    SET.data = await (await fetch('/api/settings')).json();
  } catch (e) {
    msg.className = 'err';
    msg.textContent = '读取设置失败，请检查服务是否在线。';
    return;
  }
  renderGlobal(SET.data.system);
  renderChannels(SET.data.channels);
  const meta = SET.data.meta || {};
  document.getElementById('s-sub').textContent =
    `全局参数与各频道参数 · 保存后立即生效并写回 ${meta.config_path || 'config.yaml'}`
    + (meta.mock ? ' · 当前为模拟信号源' : '');
  msg.textContent = '';
}

function collectSettings() {
  const num = (v) => (v === '' || v === null ? null : Number(v));
  const sys = {};
  document.querySelectorAll('#s-global [data-k]').forEach((el) => {
    const k = el.dataset.k;
    sys[k] = el.type === 'checkbox' ? el.checked
      : el.type === 'number' ? num(el.value) : el.value.trim();
  });
  const channels = [...document.querySelectorAll('.setch')].map((el) => {
    const o = { id: Number(el.dataset.ch) };
    el.querySelectorAll('[data-k]').forEach((inp) => {
      const k = inp.dataset.k;
      o[k] = inp.type === 'checkbox' ? inp.checked
        : inp.type === 'number' ? num(inp.value) : inp.value.trim();
    });
    return o;
  });
  return { system: sys, channels };
}

function layoutChanged(p) {
  const old = (SET.data && SET.data.channels) || [];
  const on = (arr) => arr.filter((c) => c.enabled).map((c) => c.id).sort().join(',');
  if (on(old) !== on(p.channels)) return true;
  return p.channels.some((c) => {
    const o = old.find((x) => x.id === c.id);
    return !o || o.name !== c.name
      || (o.freq_mhz === null ? null : Number(o.freq_mhz)) !== (c.freq_mhz === null ? null : Number(c.freq_mhz));
  });
}

async function saveSettings() {
  const msg = document.getElementById('s-msg');
  const payload = collectSettings();
  msg.className = 'dim';
  msg.textContent = '正在应用…';
  let d = null;
  try {
    const r = await fetch('/api/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    d = await r.json();
    if (!r.ok) {
      msg.className = 'err';
      msg.textContent = d.detail || '保存失败';
      return;
    }
  } catch (e) {
    msg.className = 'err';
    msg.textContent = '保存失败：无法连接服务';
    return;
  }
  let txt = '已保存并生效';
  if (d.restarted && d.restarted.length) {
    txt += `；CH${d.restarted.join('/CH')} 已按新频点重启采集`;
  }
  if (d.warning) {
    msg.className = 'err';
    msg.textContent = `${txt}（${d.warning}）`;
  } else {
    msg.className = 'ok';
    msg.textContent = txt;
  }
  if (layoutChanged(payload)) {
    msg.textContent = `${txt}；看板将按新配置重排…`;
    setTimeout(() => location.reload(), 1400);
  }
}

/* ---------------- 数据流 ---------------- */
function apply(snap) {
  const sys = snap.system;
  SYS = sys;
  document.getElementById('sys-online').textContent = `${sys.online}/${sys.channels}`;
  const al = document.getElementById('sys-alarm');
  al.textContent = sys.alarm_count;
  al.classList.toggle('hot', sys.alarm_count > 0);
  document.getElementById('sys-fs').textContent = (sys.sample_rate / 1e6).toFixed(3) + ' MSPS';

  // 报警生效时段：时段外只记录不提示
  const aw = sys.alarm_window || {};
  const awin = document.getElementById('sys-awin');
  ALARM.suppressed = !!(aw.enabled && !aw.active);
  awin.textContent = aw.enabled ? `${aw.text}${aw.active ? '' : ' 静默'}` : '全天';
  awin.classList.toggle('hot', ALARM.suppressed);
  if (ALARM.suppressed && ALARM.items.size) {
    ALARM.items.clear();
    stopSiren();
    document.getElementById('alarm').classList.add('hidden');
  }

  snap.channels.forEach((c) => {
    if (!CH[c.id]) CH[c.id] = {};
    CH[c.id].m = c;
    updateRow(c);
    watchOffair(c);
  });
  if (cur && !document.getElementById('detail').classList.contains('hidden')) renderChips();
}

function connect() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws/metrics`);
  const link = document.getElementById('sys-link');
  ws.onopen = () => { link.textContent = '实时连接'; link.className = 'link on'; };
  ws.onmessage = (ev) => apply(JSON.parse(ev.data));
  ws.onclose = () => {
    link.textContent = '重连中'; link.className = 'link off';
    setTimeout(connect, 1500);
  };
  ws.onerror = () => ws.close();
}

async function boot() {
  CFG = await (await fetch('/api/config')).json();
  if (!CFG.channels.length) {
    document.getElementById('list').innerHTML =
      '<div class="empty">配置中没有启用任何频点，请在 config.yaml 的 channels 中填写。</div>';
  }
  CFG.channels.forEach((c) => {
    CH[c.id] = CH[c.id] || {};
    CH[c.id].cfg = c;
    document.getElementById('list').appendChild(buildRow(c));
  });
  const elSub = document.getElementById('subline');
  if (elSub) {
    elSub.textContent =
      `调频广播监测系统 · ${CFG.channels.length} 路 ASI8921 接收 · 场强 / 音量 实时监测`
      + (CFG.mock ? ' · 当前为模拟信号源' : '');
  }
  document.getElementById('sys-fs').textContent = (CFG.sample_rate / 1e6).toFixed(3) + ' MSPS';
  buildCharts();

  const tickClock = () => {
    const d = new Date();
    const p = (v) => String(v).padStart(2, '0');
    const elD = document.getElementById('sys-date');
    const elT = document.getElementById('sys-clock');
    if (elD) elD.textContent = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
    if (elT) elT.textContent = `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  };
  tickClock();
  setInterval(tickClock, 1000);

  document.getElementById('btn-logs').onclick = () => {
    document.getElementById('logs').classList.remove('hidden');
    loadLogs(null);
  };
  // 系统设置
  document.getElementById('btn-set').onclick = () => openSettings();
  document.getElementById('s-close').onclick = () => document.getElementById('settings').classList.add('hidden');
  document.getElementById('s-reload').onclick = () => openSettings();
  document.getElementById('s-save').onclick = () => saveSettings();
  document.querySelectorAll('.settabs button').forEach((b) => {
    b.onclick = () => {
      document.querySelectorAll('.settabs button').forEach((x) => x.classList.remove('on'));
      b.classList.add('on');
      document.getElementById('s-global').classList.toggle('hidden', b.dataset.tab !== 'global');
      document.getElementById('s-channels').classList.toggle('hidden', b.dataset.tab !== 'channels');
    };
  });
  document.getElementById('l-close').onclick = () => document.getElementById('logs').classList.add('hidden');
  document.getElementById('l-refresh').onclick = () => loadLogs(null);
  document.getElementById('btn-rec').onclick = () => {
    document.getElementById('recs').classList.remove('hidden');
    loadRecords(null);
  };
  document.getElementById('r-close').onclick = () => document.getElementById('recs').classList.add('hidden');
  document.getElementById('r-refresh').onclick = () => loadRecords();
  document.getElementById('d-close').onclick = () => document.getElementById('detail').classList.add('hidden');
  document.getElementById('d-logs').onclick = () => {
    document.getElementById('logs').classList.remove('hidden');
    loadLogs(cur);
  };
  document.getElementById('d-recs').onclick = () => {
    document.getElementById('recs').classList.remove('hidden');
    loadRecords(cur);
  };
  document.getElementById('d-listen').onclick = (e) => toggleListen(cur, e.target);
  document.getElementById('d-rec').onclick = (e) => toggleRecord(cur, e.target);
  document.querySelectorAll('.ranges button').forEach((b) => {
    b.onclick = () => {
      document.querySelectorAll('.ranges button').forEach((x) => x.classList.remove('on'));
      b.classList.add('on');
      curMin = +b.dataset.min;
      loadHistory();
    };
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      document.getElementById('detail').classList.add('hidden');
      document.getElementById('logs').classList.add('hidden');
      document.getElementById('recs').classList.add('hidden');
      document.getElementById('settings').classList.add('hidden');
      document.getElementById('alarm').classList.add('hidden');
    }
  });

  // 声音报警：浏览器要求一次用户手势才能出声
  document.addEventListener('click', () => ensureAudio(), { once: true });
  document.getElementById('btn-siren').onclick = (e) => {
    ALARM.on = !ALARM.on;
    e.target.classList.toggle('on', ALARM.on);
    e.target.textContent = ALARM.on ? '铃声 开' : '铃声 关';
    if (ALARM.on) { ALARM.muted = false; if (ALARM.items.size) startSiren(); }
    else stopSiren();
  };
  document.getElementById('a-mute').onclick = () => {
    ALARM.muted = true;
    stopSiren();
    document.getElementById('alarm').classList.add('hidden');
  };
  document.getElementById('a-close').onclick = () => document.getElementById('alarm').classList.add('hidden');
  document.getElementById('sys-alarm').parentElement.onclick = () => {
    if (ALARM.items.size) {
      document.getElementById('alarm').classList.remove('hidden');
      renderAlarmPanel();
    }
  };
  setInterval(() => {
    if (cur && !document.getElementById('detail').classList.contains('hidden')) loadHistory();
    if (!document.getElementById('recs').classList.contains('hidden')) loadRecords();
  }, 15000);

  connect();
}
boot();

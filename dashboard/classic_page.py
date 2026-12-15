"""The old single-file page, still served at /classic."""


# ---------------------------------------------------------------------------------------------- the web layer
PAGE = """<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>FBS field dashboard</title><style>
:root{color-scheme:dark;--bg:#0b0f14;--panel:#121820;--panel2:#0f141b;--line:#232c37;--line2:#1a222c;--text:#e6edf3;--mute:#8b98a5;
 --acc:#3b8eea;--acc2:#1f6feb;--ok:#3fb950;--warn:#d29922;--bad:#f85149;--g2:#a371f7;--g4:#3b8eea;--g5:#2bb3a3;--wf:#e0823d}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
a{color:#58a6ff}
/* ---- header ---- */
header{position:sticky;top:0;z-index:10;background:rgba(18,24,32,.96);backdrop-filter:blur(6px);border-bottom:1px solid var(--line);
 padding:8px 18px;display:flex;gap:14px;align-items:center;flex-wrap:wrap}
header h1{font-size:16px;margin:0;font-weight:700;letter-spacing:.01em;display:flex;align-items:center;gap:8px}
header h1 .logo{width:22px;height:22px;border-radius:6px;background:linear-gradient(135deg,#1f6feb,#2bb3a3);display:inline-block}
.pills{display:flex;gap:6px;flex-wrap:wrap}
.pill2{font-size:12px;border:1px solid var(--line);border-radius:999px;padding:2px 10px;color:var(--mute);display:inline-flex;gap:6px;align-items:center;white-space:nowrap}
.pill2 i{width:7px;height:7px;border-radius:50%;background:#465260;display:inline-block}
.pill2.on{color:var(--text);border-color:#2b4a33}.pill2.on i{background:var(--ok);box-shadow:0 0 6px var(--ok)}
.pill2.busy{color:var(--text);border-color:#4a3f22}.pill2.busy i{background:var(--warn)}
.hctl{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-left:auto}
.hctl .grp2{display:flex;gap:6px;align-items:center;background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:3px 6px}
.hctl small{color:var(--mute)}
/* ---- layout ---- */
.wrap{padding:16px 18px 40px;max-width:1680px;margin:0 auto;display:grid;gap:16px;grid-template-columns:minmax(0,1fr) 360px;align-items:start}
.col{display:grid;gap:16px;min-width:0}
.full{grid-column:1/-1}
@media(max-width:1180px){.wrap{grid-template-columns:minmax(0,1fr)}}
@media(max-width:600px){.wrap{padding:12px 16px 30px}header{padding:8px 16px}.hctl{margin-left:0}.jobrow{grid-template-columns:minmax(0,1fr)}.jobrow small{grid-column:1}.hero svg{width:100%;height:auto}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px;min-width:0}
.card>h2,.sect>summary{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:#9fb0c0;margin:0 0 10px;font-weight:700;display:flex;align-items:center;gap:8px}
.card>h2 .sub,.sect>summary .sub{text-transform:none;letter-spacing:0;font-weight:400;color:var(--mute);font-size:12px}
.card>h2 .right,.sect>summary .right{margin-left:auto;display:flex;gap:6px;align-items:center;text-transform:none;letter-spacing:0;font-weight:400}
.num{display:inline-grid;place-items:center;width:20px;height:20px;border-radius:6px;background:#1c2733;color:#9fc3ea;font-size:11px}
details.sect{min-width:0;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 16px}
details.sect>summary{cursor:pointer;list-style:none;margin:0}details.sect>summary::-webkit-details-marker{display:none}
details.sect>summary::before{content:"▸";color:var(--mute);font-size:12px;width:10px}details.sect[open]>summary::before{content:"▾"}
details.sect[open]>summary{margin-bottom:12px}
details.help{margin-top:8px}details.help>summary{cursor:pointer;color:var(--mute);font-size:12px;list-style:none}
details.help>summary::before{content:"ⓘ ";}details.help>summary::-webkit-details-marker{display:none}
details.help>div{margin-top:6px;color:#adbac7;font-size:12.5px;background:var(--panel2);border:1px solid var(--line2);border-radius:8px;padding:8px 10px}
/* ---- controls ---- */
button{font:inherit;font-size:13px;color:var(--text);background:#1b232d;border:1px solid var(--line);border-radius:8px;padding:5px 11px;cursor:pointer;white-space:nowrap}
button:hover{border-color:#5b6b7b}button.on{background:#1f6f3a;border-color:#2ea043}button.df{padding:3px 10px;font-size:12px;background:#15304f;border-color:#1f4f85}
button.df:hover{background:#1f6feb}button.primary{background:var(--acc2);border-color:var(--acc2)}button.primary.on{background:#1f6f3a;border-color:#2ea043}
button.danger{background:#5a1717;border-color:#b62324}button.ghost{background:transparent}
input,select{background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:7px;padding:4px 8px;font:inherit;font-size:13px}
input:focus,select:focus{outline:none;border-color:var(--acc)}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
small,.grey{color:var(--mute)}.green{color:var(--ok)}.yellow{color:var(--warn)}.red{color:var(--bad)}
.stat{display:flex;justify-content:space-between;gap:10px;font-variant-numeric:tabular-nums;padding:2px 0}
.bar{height:6px;background:#1c242e;border-radius:4px;overflow:hidden;margin:2px 0 8px}
.bar>i{display:block;height:100%;background:var(--acc)}.bar>i.hot{background:var(--bad)}.bar>i.warm{background:var(--warn)}
/* ---- tables ---- */
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;font-size:13px}
th,td{text-align:left;padding:5px 8px;border-bottom:1px solid var(--line2);white-space:nowrap}
th{color:var(--mute);font-weight:600;font-size:12px;position:sticky;top:0;background:var(--panel)}
tbody tr:hover{background:#151d27}
tr.tgt{background:#13263d}tr.tgt td:first-child{box-shadow:inset 3px 0 0 var(--acc)}
.tbox{overflow:auto;border:1px solid var(--line2);border-radius:8px}
td .pill{font-size:11px;padding:1px 8px;border-radius:999px;font-weight:600}
.pill.ok{background:#16351f;color:var(--ok)}.pill.part{background:#3a311a;color:var(--warn)}.pill.none{background:#1f2730;color:var(--mute)}.pill.empty{background:#161c23;color:#6e7681}
.tech{display:inline-block;min-width:28px;text-align:center;font-size:11px;font-weight:700;border-radius:5px;padding:1px 5px;color:#fff}
.tech.t2{background:#5b3d99}.tech.t4{background:#1f5fae}.tech.t5{background:#1d7f74}.tech.tw{background:#9a5420}
.chips{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:0 0 10px}
.chip{font-size:12px;color:#adbac7;background:var(--panel2);border:1px solid var(--line);border-radius:999px;padding:3px 12px;cursor:pointer;user-select:none}
.chip:hover{border-color:#5b6b7b}.chip.on{background:var(--acc2);border-color:var(--acc2);color:#fff}
/* ---- DF hero ---- */
.dfhead{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:10px}
.dftarget{font-size:15px;font-weight:700}
.hero{display:grid;grid-template-columns:260px 1fr;gap:18px;align-items:center;background:var(--panel2);border:1px solid var(--line2);border-radius:12px;padding:12px 16px;margin:8px 0}
@media(max-width:700px){.hero{grid-template-columns:1fr}}
.big{font-size:44px;font-weight:800;font-variant-numeric:tabular-nums;line-height:1}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin-top:8px}
.kpi{background:var(--panel);border:1px solid var(--line2);border-radius:8px;padding:6px 10px}
.kpi b{display:block;font-size:16px;font-variant-numeric:tabular-nums}.kpi span{font-size:11px;color:var(--mute)}
.meter{height:8px;background:#1c242e;border-radius:4px;overflow:hidden;width:180px;display:inline-block;vertical-align:middle}
.meter>i{display:block;height:100%}
.warnbox{background:#3a2a10;border:1px solid #6b4e17;color:#f0c674;border-radius:8px;padding:8px 12px;margin:6px 0}
.empty{padding:22px;text-align:center;color:var(--mute);border:1px dashed var(--line);border-radius:10px}
.dial{font-family:ui-monospace,monospace;color:var(--mute)}
/* ---- tools ---- */
.toolgrid{display:grid;gap:14px 22px;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));align-items:start}.toolgroup{margin:0;min-width:0}
.toolgroup>.gh{color:#9fc3ea;font-size:11px;text-transform:uppercase;letter-spacing:.06em;font-weight:700;margin:0 0 6px;padding-bottom:4px;border-bottom:1px solid var(--line2)}
.jobrow{display:grid;grid-template-columns:165px minmax(0,1fr);gap:6px 8px;align-items:start;margin-bottom:7px}
.jobrow button{width:100%;text-align:left;white-space:normal;line-height:1.25}
.jobrow .jopts{display:flex;gap:6px;flex-wrap:wrap;align-items:center;min-width:0}
.jobrow .tgtin{flex:1;min-width:110px}.optin{width:70px}
label.opt{display:inline-flex;gap:4px;align-items:center;font-size:12px;color:#adbac7;background:var(--panel2);border:1px solid var(--line);border-radius:6px;padding:2px 7px;cursor:pointer;user-select:none}
label.opt input{margin:0}
.jobrow small{grid-column:2}
/* ---- misc ---- */
pre{margin:0;max-height:150px;overflow:auto;font:12px/1.35 ui-monospace,monospace;color:var(--mute);white-space:pre-wrap}
pre.term{max-height:520px;background:#05080c;border:1px solid var(--line);border-radius:8px;padding:10px;color:#c9d1d9;white-space:pre}
.jobs{display:flex;gap:6px;flex-wrap:wrap}
a.dl{color:#58a6ff;text-decoration:none}a.dl:hover{text-decoration:underline}
.del{color:var(--bad);cursor:pointer;padding:0 4px}
.grid3{display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(230px,1fr))}
.grid3 .tcard{background:var(--panel2);border:1px solid var(--line2);border-radius:8px;padding:8px 10px}
.grid3 .tcard h3{font-size:11px;margin:0 0 6px;color:#9fc3ea;text-transform:uppercase;letter-spacing:.05em}
.grid3 .stat span:last-child{font-weight:600}
tr.lg.empty td{color:#6e7681}tr.lg.none td:last-child{color:var(--bad)}tr.lg.part td:last-child{color:#adbac7}
.rtab{margin:0 0 16px}.rtab:last-child{margin-bottom:0}
.rtab .rh{display:flex;align-items:baseline;gap:8px;margin:0 0 6px}.rtab .rh b{font-size:13px;color:#9fc3ea}
h3.sub{margin:12px 0 6px;color:#9fc3ea;font-size:11px;text-transform:uppercase;letter-spacing:.06em}
.two{display:grid;grid-template-columns:1fr 1fr;gap:16px}@media(max-width:900px){.two{grid-template-columns:1fr}}
#latency .stat{flex-direction:column;gap:0;padding:5px 0;border-bottom:1px solid var(--line2)}#latency .stat:last-child{border:0}
#df h3.sub{text-transform:none;letter-spacing:0;font-size:13px;margin-top:14px}
</style></head><body>
<header>
 <h1><span class=logo></span>FBS field dashboard</h1>
 <div class=pills id=hdrstat></div>
 <span class=grey id=clock></span>
 <div class=hctl>
  <span class=grp2 title="distance between the two antenna elements, in metres - must be under half a wavelength (about 61 mm at 2.4 GHz, 29 mm at 5 GHz, 44 mm at 3.5 GHz)"><small>antenna spacing</small><input id=sp size=4 value="0.18"><small>m</small></span>
  <span class=grp2><input id=reclabel size=13 placeholder="session label"><button id=recbtn onclick="rec()">● record</button><small id=recstat></small></span>
  <button class=danger onclick="ctl('stop_all')">■ STOP ALL</button>
 </div>
</header>
<div class=wrap>
 <div class=col>
  <div class=card><h2><span class=num>1</span>Direction finding <span class=sub>DF source: <b id=dfmode></b></span>
     <span class=right><button class=ghost onclick="ctl('auto')" title="follow the modem's strongest pick again">auto target</button></span></h2>
   <div class="row" style="margin-bottom:6px"><button id=dfbtn class=primary onclick="dfctl()">▶ Direction find</button>
     <small id=dfstat class=grey></small>
     <span class=row style="gap:6px;margin-left:auto" title="how many readings are averaged into the bearing: low = reacts fast while you move, high = steadier when standing still"><small>steadiness</small><input id=dfavg size=2 value="5"><small>1 fast · 8 steady</small></span>
     <span class=row style="gap:6px" title="how wide a slice of a 4G cell to capture; auto uses the cell's own bandwidth"><small>4G width</small><input id=dfbw size=4 placeholder="auto"></span></div>
   <div id=df><div class=empty>no target yet - start a modem scan and press <b>DF</b> on a cell below, or give a Wi-Fi device</div></div>
   <details class=help><summary>Wi-Fi device by MAC address</summary><div>
     <div class=row><span>MAC <input id=wfmac size=17 placeholder="aa:bb:cc:dd:ee:ff"></span>
     <span>channel <input id=wfch size=3 placeholder="6"></span>
     <span>band <select id=wfband><option value="2.4">2.4 GHz</option><option value="5">5 GHz</option><option value="6">6 GHz</option></select></span>
     <label class=opt title="continuous: the radio never stops listening; a 2 s rolling buffer is decoded behind it"><input type=checkbox id=wfstream checked>continuous</label>
     <span title="decode processes (the mini PC has 4 cores)">workers <input id=wfworkers size=2 value="4"></span>
     <button class=df onclick="dfwifi(document.getElementById('wfch').value,document.getElementById('wfband').value,document.getElementById('wfmac').value,'')">DF this device</button></div>
     <div style="margin-top:6px">Or press <b>DF</b> on a row of the Wi-Fi tables in Results. The bearing uses <b>only that MAC's frames</b> - every other device on the channel is ignored. Antennas must be closer for Wi-Fi: under ~61 mm at 2.4 GHz, ~29 mm at 5 GHz.</div></div></details>
   <details class=help><summary>Timing &amp; IQ while direction finding</summary><div><div id=dftim class=grid3></div></div></details>
  </div>
  <div class=card><h2><span class=num>2</span>Targets <span class=sub>cells around you, from the modems and the SDR</span></h2>
   <div id=cellnote style="margin-bottom:8px"></div>
   <div id=cellbody>
     <div id=cellf class=chips></div>
     <div class=tbox style="max-height:460px"><table><thead><tr><th>Tech<th title="EARFCN (4G) / ARFCN (2G) / NR-ARFCN (5G)">Channel<th title="PCI (4G/5G) / BSIC (2G)">PCI / BSIC<th>Operator<th>Cell ID<th title="RSRP (4G/5G) / RSSI (2G), dBm">Signal<th>RSRQ<th>Modem seen<th>SDR<th>SDR seen<th></tr></thead><tbody id=cells></tbody></table></div>
     <details class=help><summary>where these come from</summary><div>2G cells come from <b>Modem 2G scan</b>, 4G from <b>Modem scan</b>, 5G from <b>Modem 5G scan</b>. SDR = decoded by the SDR in this session (4G). DF is one-tower for 2G, 4G and 5G: only that cell's own sync signals feed the bearing (BSIC-checked bursts for 2G, the PCI's sync for 4G/5G), so another tower on the same channel is ignored.</div></details></div>
  </div>
 </div>
 <div class=col>
  <div class=card><h2>Mini PC</h2><div id=sys></div></div>
  <div class=card><h2>Speed <span class=sub>capture → decode, live</span></h2><div id=latency></div>
   <details class=help><summary>what the numbers mean</summary><div><b>decode</b> = how long to crack one cell/AP open once captured. While Direction find runs: <b>analysed</b> = share of the air time actually looked at, <b>burst on air → bearing</b> = how far behind real time the bearing is. ms = milliseconds.</div></details></div>
 </div>
 <div class="card full"><h2><span class=num>3</span>Tools <span class=sub>▶ start · ■ stop — leave a box blank for its default (grey text). Only one SDR tool can use the BladeRF at a time; the modems run alongside it.</span></h2><div id=jobs class=toolgrid></div></div>
 <details class="sect full" id=sect_results open><summary><span class=num>4</span>Results <span class=sub>live table per running tool</span></summary>
   <div id=rfilter class=chips></div><div id=results></div></details>
 <details class="sect full" id=sect_term><summary><span class=num>5</span>Live output <span class=sub>everything the terminal shows</span>
   <span class=right><button onclick="event.preventDefault();ctl('clear',LOGTAB)">clear this</button><button onclick="event.preventDefault();ctl('clear')">clear all</button></span></summary>
   <div id=termbody><div id=logtabs class=jobs style="margin-bottom:8px"></div><pre id=logview class=term></pre>
   <small>Follows the tail unless you scroll up; select text to copy without it jumping.</small></div></details>
 <details class="sect full" id=sect_files><summary><span class=num>6</span>Files <span class=sub>pcaps and recorded sessions</span></summary>
   <div class=two><div><h3 class=sub>pcap files (~/field/pcap) <button style="float:right;font-size:11px" onclick="pcapClear()">clear all</button></h3><div id=pcaps></div>
     <small>click to download to this computer · ✕ deletes it on the mini PC</small></div>
   <div><h3 class=sub>recorded sessions (~/field/records)</h3><div id=records></div>
     <small>each session: stats over time, decoded results and timings, each tool's output, pcaps and the targets' raw IQ - downloads as a zip</small></div></div></details>
</div>
<script>
const TARGETS={},OPTS={},META={};
let lastSig="",LOGTAB="",CUR=null,lastLog="",FILTER="all";
let CELLF='all';
function setCellF(f){CELLF=f;load(CUR)}
function esc(x){return String(x==null?'':x).replace(/"/g,'&quot;')}
function bar(pct,hot){let c=pct>85?"hot":pct>65?"warm":"";return `<div class=bar><i class="${c}" style="width:${Math.max(0,Math.min(100,pct||0))}%"></i></div>`}
function setopt(k,o,v){(OPTS[k]=OPTS[k]||{})[o]=v}
function ctl(action,job,opts){fetch('/api/control',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({action,job,targets:TARGETS[job]||'',opts:opts||OPTS[job]||{},
    spacing:parseFloat(document.getElementById('sp').value)||0.18})}).then(r=>r.json()).then(r=>{if(r&&r.msg&&/need|unknown|could not|no blade/i.test(r.msg))alert(r.msg);poll()})}
function buildJobs(s){if(!s)return;let tools=s.tools||[],order=[],byg={};
  for(const t of tools){META[t.k]=t;if(!(t.group in byg)){byg[t.group]=[];order.push(t.group)}byg[t.group].push(t)}
  let h='';
  for(const g of order){h+=`<div class=toolgroup><div class=gh>${g}</div>`;
    for(const t of byg[g]){let st=s.jobs[t.k]||{},on=st.running;
      // every tool shows its target box and options inline, all the time - nothing hidden behind a gear
      h+=`<div class=jobrow><button class="${on?'on':''}" title="${esc(t.desc||'')}" onclick="ctl('${on?'stop':'start'}','${t.k}')">${on?'■ '+t.label:'▶ '+t.label}</button><div class=jopts>`;
      if(t.target)h+=`<input class=tgtin placeholder="${esc(t.target)}" value="${esc(TARGETS[t.k])}" oninput="TARGETS['${t.k}']=this.value">`;
      for(const o of (t.opts||[])){let ov=(OPTS[t.k]||{})[o.k];
        if(o.type==='check')h+=`<label class=opt><input type=checkbox ${ov?'checked':''} onchange="setopt('${t.k}','${o.k}',this.checked)">${o.label}</label>`;
        else h+=`<input class=optin placeholder="${esc(o.label)}" value="${esc(ov)}" oninput="setopt('${t.k}','${o.k}',this.value)">`}
      h+=`<small id=st_${t.k} class=green></small></div><small>${t.desc||''}${t.sdr?' <span class=grey>· SDR</span>':''}</small></div>`}
    h+=`</div>`}
  document.getElementById('jobs').innerHTML=h||'<small class=grey>loading tools…</small>'}
function renderJobs(s){let tools=s.tools||[];
  let sig=tools.map(t=>t.k+(s.jobs[t.k]&&s.jobs[t.k].running?'1':'0')).join('');
  if(sig!==lastSig){lastSig=sig;buildJobs(s)}
  for(const t of tools){let st=s.jobs[t.k]||{},el=document.getElementById('st_'+t.k);
    if(el)el.textContent=st.running?`running ${st.uptime}s${st.cpu!=null?' · CPU '+st.cpu+'%':''}`:''}}
function dfctl(){let on=CUR&&CUR.jobs&&CUR.jobs.df&&CUR.jobs.df.running;
  ctl(on?'stop':'start','df',{average:parseInt(document.getElementById('dfavg').value)||5,
    bw:document.getElementById('dfbw').value.trim()})}
function dfcell(e,p,op,cid,tech){let sp=parseFloat(document.getElementById('sp').value)||0.18;
  let b=(tech==='GSM'||tech==='NR')?{tech:tech,chan:e,id:p,operator:op,cell_id:cid,spacing:sp}:{earfcn:e,pci:p,operator:op,cell_id:cid,spacing:sp};
  fetch('/api/target',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}).then(r=>r.json()).then(poll)}
// the per-burst feed: newest first, scrollable, last 300 bursts. A grey row marks every stretch of more than
// 0.3 s with nothing from this MAC - with continuous mode under 100 % that is mostly air time not analysed.
let FEEDHOLD=false;
function tsec(t){let p=String(t).split(':');return p.length===3?(+p[0])*3600+(+p[1])*60+parseFloat(p[2]):NaN}
function burstFeed(bs,sm,cellmode){
 let who=cellmode==='gsm'?'this BSIC':cellmode?'this PCI':'this MAC';
 let h=`<h3 class=sub>${cellmode==='gsm'?'Every 2G sync burst from this BSIC (SCH + the FCCH one frame before it, 5 pairs every 235 ms; sync#2 = same BSIC from a second transmitter)':cellmode==='nr'?'Every 5G sync block from this PCI (SS/PBCH, one per beam, burst set every ~20 ms)':cellmode?'Every sync burst from this PCI (PSS every 5 ms, ~71 µs each; sync#2 = same PCI from a second tower)':'Every burst from this MAC'} (newest first)</h3>`;
 if(!bs.length)return h+'<small class=grey>no bursts yet</small>';
 let t0=tsec(bs[bs.length-1].t),t1=tsec(bs[0].t),span=t1-t0,rate=span>0?(bs.length/span).toFixed(1):'-';
 h+=`<div class=row style="margin-bottom:4px"><small>${bs.length} bursts shown over ${span>0?span.toFixed(1):'0'} s (${rate}/s)</small>`+
    `<small class=grey>grey rows = gaps with nothing from ${who}${sm&&sm.analysed_pct<100?' ('+(sm.workers!=null?'continuous mode':'record-then-process')+' analyses '+sm.analysed_pct+'% of air time, so most gaps are skipped air, not silence)':''}${cellmode?' · one '+(cellmode==='nr'?'sync block':cellmode==='gsm'?'546 µs burst':'71 µs burst')+' is weak on its own, so single-burst bearings scatter; the big bearing above averages them':''}</small>`+
    `<a class=dl href="/api/df_bursts" download>download all bursts (df_bursts.csv)</a>`+
    `<label class=opt><input type=checkbox ${FEEDHOLD?'checked':''} onchange="FEEDHOLD=this.checked">pause feed</label></div>`;
 if(cellmode)h+=syncGroups(bs);
 let rows='';
 for(let i=0;i<bs.length;i++){let r=bs[i];
   if(i>0){let g=tsec(bs[i-1].t)-tsec(r.t);if(g>(cellmode==='gsm'?0.06:cellmode==='nr'?0.03:cellmode?0.05:0.3))rows+=`<tr><td colspan=9 class=grey style="text-align:center;font-size:11px">··· ${g.toFixed(2)} s with nothing from ${who} ···</td></tr>`}
   rows+=`<tr><td>${r.t}<td>${r.kind}<td>${r.frame}<td>${r.mbps}<td>${r.dur_us}<td>${cell(r.snr)}<td>${r.bearing!==''?r.bearing+'°':'-'}<td>${cell(r.coh)}<td>${r.delay_ms}</tr>`}
 return h+`<div id=feedbox class=tbox style="max-height:420px"><table><thead><tr><th>on air (UTC)<th>type<th>frame<th>Mbps<th>length µs<th>SNR<th>bearing<th>coh<th>delay ms</tr></thead><tbody>${rows}</tbody></table></div>`}
function dfzero(a){if(a==='zero'&&!confirm('Is the front of the car pointing straight at this target right now? The last ~10 s of bursts will be taken as 0°.'))return;
 fetch('/api/df_zero',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:a})}).then(r=>r.json()).then(r=>{if(r&&r.msg)alert(r.msg);poll()})}
function med(a){if(!a.length)return null;a=a.slice().sort((x,y)=>x-y);let m=a.length>>1;return a.length%2?a[m]:(a[m-1]+a[m])/2}
// The two sync bursts of each 10 ms frame can come from different tower antennas: show one bearing per group
// (strong / weak) instead of only the blend, and highlight the stronger one.
function groupNote(bs){let g={};
 for(const r of bs){if(r.bearing===''||!/strong|weak|beam|SCH|FCCH/.test(r.frame||''))continue;(g[r.frame]=g[r.frame]||[]).push(parseFloat(r.bearing))}
 let ks=Object.keys(g);if(ks.length<2)return '';
 let m=ks.map(k=>[k,med(g[k])]),lo=Math.min(...m.map(x=>x[1])),hi=Math.max(...m.map(x=>x[1]));
 return `<div style="margin-top:8px;font-size:12.5px">per group: ${m.map(x=>`${x[0]} <b>${x[1]>=0?'+':''}${x[1].toFixed(1)}°</b>`).join(' · ')}`+
  (hi-lo>10?` <span class=yellow>- they disagree by ${(hi-lo).toFixed(0)}°, so the big number (their average) is not trustworthy: check the antenna spacing/placement, or it is a reflection</span>`:` <span class=green>- they agree</span>`)+`</div>`}
function syncGroups(bs){let g={};
 for(const r of bs){let k=String(r.frame||'sync');(g[k]=g[k]||{snr:[],br:[]});
   if(r.snr!=='')g[k].snr.push(parseFloat(r.snr));if(r.bearing!=='')g[k].br.push(parseFloat(r.bearing))}
 let ks=Object.keys(g).filter(k=>/strong|weak|beam|SCH|FCCH/.test(k));if(!ks.length)return '';
 let beams=ks.some(k=>/beam/.test(k)),gsm=ks.some(k=>/SCH|FCCH/.test(k));
 ks.sort((a,b)=>(med(g[b].snr)||0)-(med(g[a].snr)||0));
 let mx=med(g[ks[0]].snr),rows=ks.map(k=>{let s=med(g[k].snr),b=med(g[k].br),top=k===ks[0];
   return `<tr${top?' style="color:#3fb950;font-weight:600"':''}><td>${k}${top?(beams?' ★ strongest':gsm?' ★ strongest':' ★ stronger'):''}<td>${g[k].br.length}<td>${s==null?'-':s.toFixed(1)}<td>${b==null?'-':b.toFixed(1)+'°'}</tr>`}).join('');
 let spread='';if(ks.length>=2){let b0=med(g[ks[0]].br),b1=med(g[ks[1]].br);if(b0!=null&&b1!=null)spread=Math.abs(b0-b1).toFixed(0)}
 return `<div style="margin:4px 0 8px"><small class=grey>${gsm?`The BTS sends a frequency-correction burst (FCCH) then a sync burst (SCH) one frame later, from the same antenna - their bearings should agree. ${ks.some(k=>/#2/.test(k))?'<b class=red>sync#2 = the same BSIC at a different frame timing: a second transmitter claiming to be this cell (possible fake BTS)</b>':''}`:beams?`This gNB sends its sync block on ${ks.length} beam${ks.length>1?'s':''}, one after another. Each beam's own bearing (median over the blocks below) - they all come from the same mast, so they should agree; a beam that disagrees is mostly a reflection. The strongest beam is the one pointing at you.`:`This tower's bursts alternate every 5 ms between two groups (likely two of its antennas). Each group's own bearing (median over the bursts below)${spread?' - they differ by '+spread+'°':''}. The stronger one is usually the more direct path, but check it against the real tower position when testing.`}</small>`+
   `<table style="max-width:520px"><thead><tr><th>group<th>bursts<th>SNR<th>bearing</tr></thead><tbody>${rows}</tbody></table></div>`}
function dfwifi(ch,band,mac,ssid,std){if(!mac||!ch){alert('give the Wi-Fi MAC and its channel');return}
  band=String(band||'');band=band.startsWith('2')?'2.4':band.startsWith('6')?'6':band?'5':(parseInt(ch)<=14?'2.4':'5');
  fetch('/api/wifi_target',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({mac:mac,channel:ch,band:band,ssid:ssid||'',std:std||'',stream:document.getElementById('wfstream').checked,workers:parseInt(document.getElementById('wfworkers').value)||4,average:parseInt(document.getElementById('dfavg').value)||5,
    spacing:parseFloat(document.getElementById('sp').value)||0.18})}).then(r=>r.json()).then(r=>{if(r&&r.msg&&/need|could not|no blade/i.test(r.msg))alert(r.msg);poll()})}
function wfbtn(ch,band,mac,ssid,std){if(!mac||!ch||!/^[0-9a-f]{2}(:[0-9a-f]{2}){5}$/i.test(mac))return '';
  return `<button class=df onclick="dfwifi('${esc(ch)}','${esc(band)}','${esc(mac)}','${esc(String(ssid||'').replace(/'/g,''))}','${esc(std||'')}')">DF</button>`}
function pcapDel(n){if(confirm('Delete '+n+'?'))fetch('/api/pcap_delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:n})}).then(r=>r.json()).then(poll)}
function recDel(n){if(confirm('Delete capture '+n+' (the whole folder)?'))fetch('/api/record_delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:n})}).then(r=>r.json()).then(poll)}
function pcapClear(){if(confirm('Delete ALL pcap files in ~/field/pcap? (files already saved inside a capture folder are kept)'))fetch('/api/pcap_clear',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'}).then(r=>r.json()).then(poll)}
function rec(){let lb=(document.getElementById('reclabel')||{}).value||'';
 fetch('/api/record',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({label:lb})}).then(r=>r.json()).then(poll)}
function compass(deg,col){ // half dial: -90 (left) .. 0 (ahead) .. +90 (right)
 let W=240,H=138,cx=120,cy=124,r=104,t='';
 for(let a=-90;a<=90;a+=10){let q=a*Math.PI/180,l=a%30?7:14,x1=cx+r*Math.sin(q),y1=cy-r*Math.cos(q),x2=cx+(r-l)*Math.sin(q),y2=cy-(r-l)*Math.cos(q);
   t+=`<line x1=${x1.toFixed(1)} y1=${y1.toFixed(1)} x2=${x2.toFixed(1)} y2=${y2.toFixed(1)} stroke="#3a4654" stroke-width=${a%30?1:2} />`;
   if(a%30===0)t+=`<text x=${(cx+(r-26)*Math.sin(q)).toFixed(1)} y=${(cy-(r-26)*Math.cos(q)+4).toFixed(1)} fill="#6e7c8a" font-size=11 text-anchor=middle>${a>0?'+':''}${a}</text>`}
 let n='';if(deg!=null){let q=Math.max(-90,Math.min(90,deg))*Math.PI/180;
   n=`<line x1=${cx} y1=${cy} x2=${(cx+(r-4)*Math.sin(q)).toFixed(1)} y2=${(cy-(r-4)*Math.cos(q)).toFixed(1)} stroke="${col}" stroke-width=4 stroke-linecap=round />`}
 return `<svg viewBox="0 0 ${W} ${H}" width=${W} height=${H}><path d="M${cx-r} ${cy} A${r} ${r} 0 0 1 ${cx+r} ${cy}" fill="none" stroke="#26313d" stroke-width=2 />${t}${n}<circle cx=${cx} cy=${cy} r=6 fill="${col}" /><text x=${cx} y=12 fill="#8b98a5" font-size=10 text-anchor=middle>ahead</text></svg>`}
function renderHeader(s){let j=s.jobs||{},hw=s.hw||{},sy=s.sys||{},p=[];
 let run=Object.keys(j).filter(k=>j[k].running).map(k=>k==='df'?'Direction find':(META[k]?META[k].label:k));
 p.push(`<span class="pill2 ${hw.blade?(sy.blade_busy?'busy':'on'):''}" title="BladeRF SDR"><i></i>SDR ${hw.blade?(sy.blade_busy?'in use':'ready'):'not found'}</span>`);
 p.push(`<span class="pill2 ${hw.modems?'on':''}" title="Calyx modems (2G/4G)"><i></i>2G/4G modems ${hw.modems!=null?hw.modems:'?'}</span>`);
 p.push(`<span class="pill2 ${hw.quectel?'on':''}" title="Quectel 5G modem"><i></i>5G modem ${hw.quectel?'ready':'not found'}</span>`);
 let cp=sy.cpu;p.push(`<span class="pill2 ${cp==null?'':cp>85?'busy':'on'}"><i></i>CPU ${cp!=null?cp+'%':'-'}${sy.temp!=null?' · '+sy.temp+'°C':''}</span>`);
 p.push(`<span class=pill2 style="color:var(--text)">${run.length?'running: <b>'+run.join(', ')+'</b>':'<span class=grey>nothing running</span>'}</span>`);
 document.getElementById('hdrstat').innerHTML=p.join('')}
function dial(deg){let w=31,i=Math.max(0,Math.min(w-1,Math.round((deg+90)/180*(w-1))));return '['+'-'.repeat(i)+'|'+'-'.repeat(w-1-i)+']'}
function st(l,v){return `<div class=stat><span>${l}</span><span>${v}</span></div>`}
const RCATS=[['all','All'],['ok','Decoded'],['part','Partial'],['none','Nothing'],['empty','Empty']];
const RUNIT={lte:'freq',nr:'freq',gsm:'ARFCN',wifi:'channel',lte_track:'cell',gsm_track:'cell',nr_track:'cell',
 wifi_watch:'device',compare:'cell',compare_gsm:'cell',compare_both:'cell',sync:'cell',modem_timing:'band'};
const RORDER=['lte','lte_track','lte_track_log','nr','nr_track','nr_track_log','gsm','gsm_track','gsm_track_log','wifi','wifi_watch','wifi_watch_log','compare','compare_gsm','compare_both','sync','modem_timing'];
function setFilter(f){FILTER=f;renderResults(CUR)}
function cell(v){return (v===''||v==null)?'<span class=grey>-</span>':v}
function attTable(k,tb,run){let ri=tb.cols.indexOf('Result'),unit=RUNIT[k]||'row';
 if(tb.log)return logTable(k,tb,run);
 let mi=k==='wifi_watch'?tb.cols.indexOf('MAC'):-1,ci=tb.cols.indexOf('Ch'),dfc=mi>=0;
 const rowch=r=>{let c=String(ci>=0?r.vals[ci]:tb.wifi_ch||'').match(/\\d+/);return c?c[0]:''};
 let rows=tb.rows.filter(r=>FILTER==='all'||r.cat===FILTER),h='';
 h+=`<div class=rtab><div class=rh><b>${tb.label}</b><small class=grey>${rows.length} of ${tb.rows.length} ${unit}${run?' · running':' · stopped'}</small></div>`;
 if(!rows.length)h+=`<small class=grey>nothing matches this filter yet</small>`;
 else h+=`<div class=tbox><table><thead><tr>`+tb.cols.map(c=>`<th>${c}`).join('')+(dfc?'<th>':'')+`</tr></thead><tbody>`+
   rows.map(r=>`<tr>`+r.vals.map((v,i)=>i===ri?`<td><span class="pill ${r.cat}">${cell(v)}</span>`:`<td>${cell(v)}`).join('')+
     (dfc?`<td>${wfbtn(rowch(r),(tb.wifi_band==='6'?'6':''),r.vals[mi],'')}`:'')+`</tr>`).join('')+`</tbody></table></div>`;
 return h+`</div>`}
function logTable(k,tb,run){
 let h=`<div class=rtab><div class=rh><b>${tb.label}</b><small class=grey>${tb.rows.length}${tb.total>tb.rows.length?' newest of '+tb.total:''} rows${run?' · running':' · stopped'}</small></div>`;
 return h+`<div class=tbox style="max-height:300px"><table><thead><tr>`+tb.cols.map(c=>`<th>${c}`).join('')+`</tr></thead><tbody>`+
   tb.rows.map(r=>`<tr class="lg ${r.cat}">`+r.vals.map(v=>`<td>${cell(v)}`).join('')+`</tr>`).join('')+`</tbody></table></div></div>`}
function renderResults(s){if(!s)return;let at=s.attempts||{},rs=s.results||{},rh='';
 document.getElementById('rfilter').innerHTML = Object.keys(at).length
   ? RCATS.map(c=>`<span class="chip${FILTER===c[0]?' on':''}" onclick="setFilter('${c[0]}')">${c[1]}</span>`).join('') : '';
 // per-frequency attempts table for each running SDR scan/track/compare, known keys first then any others.
 // Wi-Fi's per-channel sweep table is only shown when it has channel rows (otherwise it just duplicates
 // the "access points" table below with an empty block), so skip it when empty.
 const skipAtt=(k,tb)=>k==='wifi'&&!(tb.rows&&tb.rows.length);
 let shown={};
 const jr=k=>{let j=s.jobs[k.replace(/_log$/,'')];return j&&j.running};
 for(const k of RORDER)if(at[k]){if(!skipAtt(k,at[k]))rh+=attTable(k,at[k],jr(k));shown[k]=1}
 for(const k in at)if(!shown[k]&&!skipAtt(k,at[k]))rh+=attTable(k,at[k],jr(k));
 // the modems' own cell tables (2G CALYX, 5G Quectel): one row per cell, strongest first
 for(const [k,who] of [['modem','CALYX 4G'],['modem2g','CALYX 2G'],['modem5g','Quectel']]){if(!rs[k])continue;
   let tb=rs[k],run=s.jobs[k]&&s.jobs[k].running,ti=tb.cols.indexOf('Tech'),ri=tb.cols.findIndex(c=>c==='RSRP'||c==='RSSI');
   let rows=(tb.rows||[]).slice().sort((a,b)=>(ti>=0?((a[ti]==='NR'?0:1)-(b[ti]==='NR'?0:1)):0)||(+b[ri]||-999)-(+a[ri]||-999));
   if(!rows.length&&!run)continue;
   let n5=ti>=0?rows.filter(r=>r[ti]==='NR').length:0;
   let cnt=k==='modem5g'?`${n5} 5G${rows.length>n5?', '+(rows.length-n5)+' 4G':''}`:`${rows.length} ${k==='modem'?'4G':'2G'} cell(s)`;
   rh+=`<div class=rtab><div class=rh><b>${tb.label} — cells (${who})</b><small class=grey>${cnt}${run?' · running':' · stopped'}</small></div>`;
   if(!rows.length)rh+=`<small class=grey>${tb.note||(k==='modem5g'?'no cells yet - a sweep takes about 30 s to 2 min':(k==='modem'?'no 4G cells yet - a scan takes about 30-60 s':'no 2G cells yet'))}</small></div>`;
   else rh+=`<div class=tbox><table><thead><tr>`+tb.cols.map(c=>`<th>${c}`).join('')+`</tr></thead><tbody>`+
     rows.map(r=>`<tr>`+r.map((v,i)=>i===ti?`<td>${v==='NR'?'<b>5G</b>':'4G'}`:`<td>${cell(v)}`).join('')+`</tr>`).join('')+`</tbody></table></div></div>`}
 // Wi-Fi keeps its per-access-point list too (the attempts table is per channel, not per AP)
 for(const k in rs){if(k!=='wifi')continue;let tb=rs[k],run=s.jobs[k]&&s.jobs[k].running;
   rh+=`<div class=rtab><div class=rh><b>${tb.label} — access points</b><small class=grey>${tb.rows.length} AP(s)${run?' · running':' · stopped'}</small></div>`;
   if(!tb.rows||!tb.rows.length){rh+=`<small class=grey>${tb.note||'no APs yet'}</small></div>`;continue}
   let bi=tb.cols.indexOf('BSSID'),ci=tb.cols.indexOf('Ch'),gi=tb.cols.indexOf('Band'),ni=tb.cols.indexOf('SSID'),di=tb.cols.indexOf('Std');
   rh+=`<div class=tbox><table><thead><tr>`+tb.cols.map(c=>`<th>${c}`).join('')+`<th></tr></thead><tbody>`+
     tb.rows.map(r=>`<tr>`+r.map(v=>`<td>${cell(v)}`).join('')+`<td>${wfbtn(r[ci],r[gi],r[bi],r[ni],di>=0?r[di]:'')}</tr>`).join('')+`</tbody></table></div></div>`}
 document.getElementById('results').innerHTML=rh||'<small class=grey>start a scan (LTE 4G / 5G NR / GSM 2G / Wi-Fi) to see its results table here</small>';}
function renderLatency(s){let el=document.getElementById('latency');if(!el)return;
 let at=(s&&s.attempts)||{},d=s&&s.timings&&s.timings.df,rows=[];
 for(const k of RORDER){let tb=at[k];if(!tb)continue;
   let run=s.jobs[k]&&s.jobs[k].running;
   let di=tb.cols.findIndex(c=>/decode ms/i.test(c));if(di<0)continue;
   let si=tb.cols.findIndex(c=>/dBFS|strength|power|RSRP|level/i.test(c)),dms='',sig='';
   for(let i=tb.rows.length-1;i>=0;i--){let v=tb.rows[i].vals[di];if(v!==''&&v!=null){dms=v;if(si>=0)sig=tb.rows[i].vals[si];break}}
   if(dms===''&&!run)continue;
   rows.push({label:tb.label,run:run,dms:dms,sig:sig,sigcol:si>=0?tb.cols[si]:''})}
 let h='';
 let sm=s&&s.df&&s.df.stream;
 if(sm)h+=`<div class=stat><span><b>Direction find (continuous)</b> <small class=grey>${sm.block_ms} ms block decoded in ${sm.decode_ms} ms x ${sm.workers} workers · analysed ${sm.analysed_pct}% of air time · behind ${sm.behind_ms} ms</small></span><span>burst on air → bearing <b>${sm.delay_ms} ms</b></span></div>`;
 if(d&&d.total_last!=null)h+=`<div class=stat><span><b>Direction find</b> <small class=grey>capture ${d.capture_last} ms + process ${d.bearing_last} ms</small></span><span><b>${d.total_last} ms</b>/reading · raw IQ ${d.held_mb} MB <small class=grey>@ ${d.msps} Msps</small></span></div>`;
 for(const r of rows)h+=`<div class=stat><span>${r.label} ${r.run?'<span class=green>· running</span>':'<span class=grey>· stopped</span>'}</span><span>${r.dms!==''?'decode <b>'+r.dms+' ms</b>':'<span class=grey>—</span>'}${(r.sig!==''&&r.sig!=null)?' · '+r.sig+' <small class=grey>'+r.sigcol+'</small>':''}</span></div>`;
 el.innerHTML=h||'<small class=grey>start a scan or Direction find to see live capture / process / decode latency here</small>'}
function renderTimings(t){t=t||{};let d=t.df,s=t.stability,dec=t.decode||{},cards='';
 if(d){cards+=`<div class=tcard><h3>Direction find — per reading</h3>`+
   st('capture IQ (both ch)',`${d.capture_last} ms <small class=grey>med ${d.capture_med}</small>`)+
   st('acquire (CFO/sync, one-off)',`${d.acquire_last} ms`)+
   st('bearing match (cross-corr)',`${d.bearing_last} ms <small class=grey>med ${d.bearing_med}</small>`)+
   st('<b>total = delay/reading</b>',`<b>${d.total_last} ms</b> <small class=grey>med ${d.total_med}</small>`)+
   st('throughput',`${d.rate_readings_s!=null?d.rate_readings_s+' readings/s':'-'}`)+
   `<small class=grey>n=${d.n} readings logged</small></div>`;
  cards+=`<div class=tcard><h3>IQ / data held</h3>`+
   st('chunk length',`${d.chunk_ms} ms`)+
   st('sample rate',`${d.msps} Msps`)+
   st('samples / chunk / ch',`${d.samples_per_chunk.toLocaleString()}`)+
   st('held per reading',`${d.held_mb} MB <small class=grey>(${d.channels} ch, cf32)</small>`)+
   st('stream rate',`${d.stream_mb_s} MB/s`)+
   `<small class=grey>one 0.5 s chunk per reading — no ring buffer needed (measured)</small></div>`}
 if(s){cards+=`<div class=tcard><h3>Stability (${s.kind})</h3>`+
   st('up',`${s.up_s} s`)+
   st('readings',`${s.readings} (${s.rate}/s)`)+
   st('acquired / not-seen',`${s.acquired}× / ${s.notseen}×`)+
   st('clone flags',`${s.clone}×`)+
   st('median confidence',`${s.conf}`)+
   st('median jitter',`±${s.jitter}°`)+`</div>`}
 document.getElementById('dftim').innerHTML=cards||'<small class=grey>start Direction find to see per-reading timing, IQ held and stability here</small>'}
function load(s){if(!s||!s.sys){return}
 CUR=s;
 document.getElementById('clock').textContent=s.time;
 document.getElementById('dfmode').textContent=s.df_mode==='auto'?'auto (modem pick)':s.df_mode;
 renderHeader(s);
 let dfon=s.jobs.df&&s.jobs.df.running,dfb=document.getElementById('dfbtn');
 dfb.textContent=dfon?'■ stop Direction find':'▶ start Direction find';dfb.className='primary'+(dfon?' on':'');
 document.getElementById('dfstat').textContent=dfon?`running ${s.jobs.df.uptime}s`:'stopped';
 document.getElementById('recbtn').textContent=s.recording?'■ stop recording':'● record';
 document.getElementById('recbtn').className=s.recording?'on':'';
 document.getElementById('recstat').innerHTML=s.recording?` <span class=green>REC</span> ${s.rec_label||''} · ${s.rec_rows||0} snapshots · ${s.rec_pcaps||0} pcap(s)${s.rec_iq?' · '+s.rec_iq+' IQ':''}`:'';
 {let rl=document.getElementById('reclabel');if(rl&&s.recording&&rl.value!==s.rec_label)rl.value=s.rec_label;}
 renderJobs(s);
 let sy=s.sys,h='';
 h+=`<div class=stat><span>CPU <small class=grey>all ${sy.cores||'?'} cores, like top</small></span><span>${sy.cpu_total!=null?sy.cpu_total+'%':'-'}</span></div>`+bar(sy.cpu);
 h+=`<div class=stat><span>&nbsp;&nbsp;<small class=grey>whole PC (of 100%)</small></span><span>${sy.cpu!=null?sy.cpu+'%':'-'}</span></div>`;
 if(sy.blade_busy)h+=`<div class=stat><span>&nbsp;&nbsp;of which SDR/blade</span><span>${sy.sdr_cpu!=null?sy.sdr_cpu+'%':'-'}</span></div>`+bar(sy.sdr_cpu!=null?sy.sdr_cpu/(sy.cores||1):null);
 let mp=sy.mem_total?100*sy.mem_used/sy.mem_total:0;
 h+=`<div class=stat><span>Memory</span><span>${sy.mem_used||'-'} / ${sy.mem_total||'-'} MB</span></div>`+bar(mp);
 h+=`<div class=stat><span>Load (1m)</span><span>${sy.load!=null?sy.load:'-'}</span></div>`;
 h+=`<div class=stat><span>CPU temp</span><span>${sy.temp!=null?sy.temp+' °C':'-'}</span></div>`;
 h+=`<div class=stat><span>Disk free</span><span>${sy.disk_free_gb!=null?sy.disk_free_gb+' GB':'-'}</span></div>`;
 document.getElementById('sys').innerHTML=h;
 let d=s.df,dh='';
 if(d&&d.target){let t=d.target,b=d.bearing;
   dh=t.wifi?`<div class=row><span class="tech tw">Wi-Fi</span><b class=dftarget>${t.mac}</b> ${t.ssid||''} channel ${t.channel} (${t.band} GHz) <small class=grey>MAC-gated: only this device's frames${t.ofdm_only?' · OFDM only (this AP has 802.11b off: 20 Msps, faster)':''}</small></div>`+
       ''
     :t.freq?`<div class=row>${t.tech==='GSM'?'<span class="tech t2">2G</span>':'<span class="tech t5">5G</span>'}<b class=dftarget>${t.tech==='GSM'?'ARFCN '+t.chan+' · BSIC '+t.id:'NR-ARFCN '+t.chan+' · PCI '+t.id}</b> ${t.operator||''} ${t.cell_id!=null?'Cell ID '+t.cell_id:''} ${t.gated?(t.tech==='GSM'?'<small class=grey>BSIC-gated: only this BTS (its SCH sync bursts, BSIC decoded and checked, plus the FCCH before each)</small>':'<small class=grey>PCI-gated: only sync blocks from this gNB (PSS+SSS+PBCH), every beam</small>'):`<small class=yellow>frequency-only: strongest signal on this channel${t.tech==='GSM'?' (200 kHz)':''}, not gated to this ${t.tech==='GSM'?'BSIC':'PCI'} yet</small>`}</div>`
     :`<div class=row><span class="tech t4">4G</span><b class=dftarget>EARFCN ${t.earfcn} · PCI ${t.pci}</b> ${t.operator||''} ${t.cell_id!=null?'Cell ID '+t.cell_id:''}</div>`;
   if(t.spacing_ok===false)dh+=`<div class=warnbox><b>Antennas too far apart for this frequency.</b> ${t.mhz?t.mhz+' MHz needs':'This needs'} spacing under <b>${t.half_wave_mm} mm</b>, but spacing is set to ${Math.round((parseFloat(document.getElementById('sp').value)||0)*1000)} mm - the bearing will jump about and can point the wrong way. Move the antennas closer and type the real spacing in the top bar.</div>`;
   {let col=b?(b.conf>0.6?'green':b.conf>0.3?'yellow':'grey'):'grey',cc=b?(b.conf>0.6?'var(--ok)':b.conf>0.3?'var(--warn)':'var(--mute)'):'var(--mute)';
     dh+=`<div class=hero><div>${compass(b?b.bearing:null,cc)}</div><div>`+
       (b?`<div class=row style="align-items:baseline"><span class="big ${col}">${b.bearing>=0?'+':''}${b.bearing.toFixed(1)}°</span><span class=grey>${b.bearing>3?'to the right':b.bearing<-3?'to the left':'straight ahead'}</span></div>`+
          `<div class=row style="margin-top:8px"><span>confidence</span><span class=meter><i style="width:${Math.round(100*Math.max(0,Math.min(1,b.conf)))}%;background:${cc}"></i></span><b class="${col}">${b.conf.toFixed(2)}</b><small class=grey>${b.conf>0.6?'good':b.conf>0.3?'fair':'weak - keep still or move closer'}</small></div>`
         :`<div class="big grey">—</div><div class=grey style="margin-top:6px">${dfon?'waiting for the first bearing…':'press <b>▶ start Direction find</b>'}</div>`)+
       groupNote(d.bursts||[])+`<div class=grey style="margin-top:8px;font-size:12px">0° = straight ahead of the antenna pair, + right, − left. A two-antenna pair cannot tell front from back.</div></div></div>`}
   if(b&&b.clone)dh+=`<div class=red><b>PCI seen from more than one direction - possible clone / fake cell</b></div>`;
   {let c=d.cal;dh+=`<div class=row style="margin-top:4px"><small>zero offset ${c&&c.cal_phase!=null?`<b>${c.cal_phase>=0?'+':''}${c.cal_phase.toFixed(3)} rad</b> <span class=grey>set ${String(c.utc||'').slice(11,16)} UTC from ${c.bursts} bursts (read ${c.was_deg}° before)</span>`:'<span class=yellow>not set for this frequency</span>'}</small>`+
     `<button onclick="dfzero('zero')" title="Point the front of the car straight at this target, let DF run ~10 s, then press">zero here (pointing straight at it)</button>`+
     (c&&c.cal_phase!=null?`<button onclick="dfzero('clear')">clear offset</button>`:'')+`</div>`}
   if(t.wifi||(t.freq&&d.stream)){let sm=d.stream,bs=d.bursts||[];
     if(sm)dh+=`<div class=kpis>`+
       `<div class=kpi><span>air time analysed</span><b class="${sm.analysed_pct>=90?'green':sm.analysed_pct>=40?'yellow':'red'}">${sm.analysed_pct}%</b></div>`+
       `<div class=kpi><span>burst on air → bearing</span><b>${sm.delay_ms} ms</b></div>`+
       `<div class=kpi><span>behind the radio</span><b>${sm.behind_ms} ms</b></div>`+
       `<div class=kpi><span>continuous stream</span><b>${sm.msps} Msps ×2</b></div>`+
       `<div class=kpi><span>block ${sm.block_ms} ms decoded in</span><b>${sm.decode_ms} ms${sm.workers!=null?' ×'+sm.workers:''}</b></div>`+
       `<div class=kpi><span>gaps · skipped</span><b>${sm.gaps} · ${sm.skipped_s} s</b></div></div>`;
     else if(t.stream)dh+=`<div class=grey style="margin-top:6px">continuous mode: stream figures appear here once it runs (if the stream cannot start it falls back to record-decode-repeat - see Live output)</div>`;
     dh+=burstFeed(bs,sm,t.freq?(t.tech==='GSM'?'gsm':'nr'):(t.wifi?undefined:true))}
   else if(d.bursts&&d.bursts.length){let tdf=s.timings&&s.timings.df;
     dh+=burstFeed(d.bursts,tdf&&tdf.total_last?{analysed_pct:Math.min(100,Math.round(100*tdf.chunk_ms/tdf.total_last))}:null,t.freq?(t.tech==='GSM'?'gsm':'nr'):true)}
   if(!b&&dfon&&t.wifi)dh+=`<div class=grey>waiting for frames from this MAC - is it on this channel and active?</div>`}
 else dh=`<div class=empty>No target yet.<br>Start a <b>Modem scan</b> (Tools) and press <b>DF</b> on a cell in Targets, or pick a Wi-Fi device below.</div>`;
 {let fb=document.getElementById('feedbox'),st=fb?fb.scrollTop:0;
  if(!(FEEDHOLD&&fb))document.getElementById('df').innerHTML=dh;
  fb=document.getElementById('feedbox');if(fb&&st)fb.scrollTop=st;}
 renderTimings(s.timings);
 let c='';const TN={GSM:'2G',LTE:'4G',NR:'5G'},TC={GSM:'t2',LTE:'t4',NR:'t5'};
 let wr=[],wt=(s.results||{}).wifi;
 if(wt&&wt.rows){let bi=wt.cols.indexOf('BSSID'),ci=wt.cols.indexOf('Ch'),gi=wt.cols.indexOf('Band'),ni=wt.cols.indexOf('SSID'),di=wt.cols.indexOf('Std'),
   si=wt.cols.findIndex(x=>/dBm|RSSI|signal|power|level/i.test(x));
   wr=wt.rows.map(r=>({ch:r[ci],band:r[gi],mac:r[bi],ssid:r[ni],std:di>=0?r[di]:'',sig:si>=0?r[si]:''}))}
 let cnt={all:s.cells.length+wr.length,GSM:0,LTE:0,NR:0,WIFI:wr.length};for(const r of s.cells)cnt[r.tech||'LTE']=(cnt[r.tech||'LTE']||0)+1;
 document.getElementById('cellf').innerHTML=[['all','All'],['GSM','2G'],['LTE','4G'],['NR','5G'],['WIFI','Wi-Fi']].map(x=>`<span class="chip${CELLF===x[0]?' on':''}" onclick="setCellF('${x[0]}')">${x[1]} <small>${cnt[x[0]]||0}</small></span>`).join('');
 for(const r of s.cells){if(CELLF!=='all'&&CELLF!==(r.tech||'LTE'))continue;let T=s.df&&s.df.target,tech=r.tech||'LTE';
   let t=T&&(T.freq?(T.tech===tech&&T.chan==r.chan&&T.id==r.id):(tech==='LTE'&&T.earfcn==r.chan&&T.pci==r.id));
   let cid=r.cell_id!=null&&r.cell_id!==''?r.cell_id:null;
   c+=`<tr class="${t?'tgt':''}"><td><span class="tech ${TC[tech]||''}">${TN[tech]||tech}</span>${r.band?' <small class=grey>'+(/^\\d/.test(r.band)?'n':'')+r.band+'</small>':''}<td>${r.chan}<td>${r.id}<td>${r.operator||''}<td>${cid!=null?cid:'-'}<td>${r.rsrp!=null?r.rsrp:'-'}<td>${r.rsrq||'-'}<td>${r.modem_seen||'-'}`+
      `<td class="${r.decoded?'green':'grey'}">${tech!=='LTE'?'':r.decoded?'decoded':'-'}<td>${r.sdr_seen||'-'}`+
      `<td><button class=df title="${tech==='GSM'?'one-tower DF (BSIC-gated)':'one-tower DF (PCI-gated)'}" onclick="dfcell(${r.chan},${r.id},'${(r.operator||'').replace(/'/g,'')}',${cid!=null?JSON.stringify(String(cid)).replace(/"/g,"'"):'null'},'${tech}')">DF</button></tr>`}
 if(CELLF==='all'||CELLF==='WIFI')for(const w of wr){let T=s.df&&s.df.target,t=T&&T.wifi&&String(T.mac).toLowerCase()===String(w.mac).toLowerCase();
   c+=`<tr class="${t?'tgt':''}"><td><span class="tech tw">Wi-Fi</span> <small class=grey>${w.band||''}</small><td>${cell(w.ch)}<td>-<td>${cell(w.ssid)}<td>${cell(w.mac)}<td>${cell(w.sig)}<td>-<td>-<td class=green>decoded<td>-<td>${wfbtn(w.ch,w.band,w.mac,w.ssid,w.std)}</tr>`}
 document.getElementById('cells').innerHTML=c||`<tr><td colspan=11 class=grey>${CELLF==='all'?'no cells yet - start a modem scan (2G, 4G or 5G) or a Wi-Fi scan':'nothing in this filter yet'}</td></tr>`;
 // when there is nothing live to point at, collapse this card to a single line instead of a big empty/stale table
 let slim=!s.cells.length&&!wr.length&&!s.modem_on;
 document.getElementById('cellbody').style.display=slim?'none':'';
 let note=document.getElementById('cellnote');
 if(note)note.innerHTML=s.modem_on?`<span class=green>modem running</span> · updated ${s.cells_age!=null?s.cells_age+'s ago':'-'} · click DF on a cell to point the blade at it`
   :slim?`<div class=empty>Start <b>Modem scan</b> (or Modem 2G / 5G scan, or Wi-Fi APs) in Tools to see what is around you, then press <b>DF</b> on one.</div>`
   :`<span class=yellow>modem not running</span> - these cells are the last scan${s.cells_age!=null?' ('+s.cells_age+'s ago)':''}; start Modem scan for live cells`;
 renderResults(s);
 renderLatency(s);
 let logs=s.logs||{},tabs=Object.keys(logs);
 if(!tabs.includes(LOGTAB))LOGTAB=tabs[0]||'';
 document.getElementById('logtabs').innerHTML=tabs.map(t=>`<button class="${t===LOGTAB?'on':''}" onclick="LOGTAB='${t}';lastLog='';poll()">${META[t]?META[t].label:t}</button>`).join('')||'<small class=grey>start a tool to see its full live output here</small>';
 let lv=document.getElementById('logview');
 if(!document.getElementById('sect_term').open){
   // terminal collapsed - skip the expensive textContent rewrite entirely
 }else{
 let txt=(logs[LOGTAB]||[]).join('\\n')||'(no output yet)';
 // Only touch the terminal when the text actually changed AND the user is not mid-selection in it. Rewriting
 // textContent every second wiped any highlight (so copy failed) and fought with scrolling; this leaves it alone
 // while you read, select or scroll up, and only follows the tail when you are already at the bottom.
 let sel=window.getSelection();
 let selecting=sel&&!sel.isCollapsed&&lv.contains(sel.anchorNode);
 if(txt!==lastLog&&!selecting){
   let atEnd=lv.scrollTop+lv.clientHeight>=lv.scrollHeight-40;
   lv.textContent=txt;lastLog=txt;
   if(atEnd)lv.scrollTop=lv.scrollHeight;                     // follow the tail unless the user scrolled up
 }
 }
 let pc=s.pcaps||[];
 document.getElementById('pcaps').innerHTML=pc.length?pc.map(f=>`<div class=stat><span><a class=dl href="/api/pcap?name=${encodeURIComponent(f.name)}" download>${f.name}</a></span><span>${f.mb} MB · ${f.age}s ago <span class=del title="delete" onclick="pcapDel('${f.name}')">✕</span></span></div>`).join(''):'<small class=grey>none yet</small>';
 let rc=s.records||[],re=document.getElementById('records');
 if(re)re.innerHTML=rc.length?rc.map(f=>`<div class=stat><span><a class=dl href="/api/record_zip?dir=${encodeURIComponent(f.name)}" download>${f.name}.zip</a></span><span>${f.mb} MB · ${f.files} file(s)${f.pcaps?', '+f.pcaps+' pcap':''}${f.iq?', '+f.iq+' IQ':''}${f.terminals?', '+f.terminals+' terminal':''} · ${f.age}s ago <span class=del title="delete" onclick="recDel('${f.name}')">✕</span></span></div>`).join(''):'<small class=grey>none yet - type a label and hit ● record</small>';
}
function poll(){fetch('/api/state').then(r=>r.json()).then(load).catch(()=>{})}
// remember which sections are open/closed (per browser)
for(const d of document.querySelectorAll('details[id]')){
 try{let v=localStorage.getItem('open_'+d.id);if(v!==null)d.open=v==='1'}catch(e){}
 d.addEventListener('toggle',()=>{try{localStorage.setItem('open_'+d.id,d.open?'1':'0')}catch(e){}if(d.id==='sect_term'&&d.open){lastLog='';load(CUR)}})}
setInterval(poll,1000);poll();
</script></body></html>"""

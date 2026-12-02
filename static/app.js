/*
Seconded — local meeting transcription & summarization
Copyright (C) 2026 Seconded contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
 */
const $ = s => document.querySelector(s);
const T = (k, v) => I18N.T(k, v);

let es, curStatus='idle', currentSession=null;

// ---------- event source ----------
function connect(){
  es = new EventSource('/events');
  es.addEventListener('status', e => { const d=JSON.parse(e.data); setStatus(I18N.Tstatus(d.msg||''));
    if (/regenerated/i.test(d.msg||'')){ onRegenDone(); $('#regen-note').textContent=T('regen_done'); } });
  es.addEventListener('live',   e => { $('#livetext').textContent = JSON.parse(e.data).text; });
  es.addEventListener('utterance', e => onUtterance(JSON.parse(e.data)));
  es.addEventListener('final',  e => renderFinal(JSON.parse(e.data)));
  es.addEventListener('translation',     e => onTranslationEvent(JSON.parse(e.data)));
  es.addEventListener('utterance_translated', e => onTranslationEvent(JSON.parse(e.data)));
  es.addEventListener('tts_ready',      e => onTtsReady(JSON.parse(e.data)));
  es.addEventListener('translation_off', e => onTranslationOff(JSON.parse(e.data)));
  es.onerror = () => {};
}

function api(path, body){
  const opt = {method:'POST'};
  if(body){ opt.body = JSON.stringify(body); opt.headers = {'Content-Type':'application/json'}; }
  return fetch(path,opt).then(r=>r.json()).catch(()=>({}));
}

// ---------- status banner ----------
const PHASE_KEYS = { idle:'phase_idle', loading:'phase_loading', live:'phase_live',
                     finalizing:'phase_finalizing', done:'phase_done', error:'phase_error' };
function setStatus(msg){ $('#status').textContent = msg; }
function paintBanner(){
  const b = $('#banner');
  b.className = (curStatus==='live'?'recording': curStatus==='finalizing'||curStatus==='loading'?'processing':
                 curStatus==='done'?'done': curStatus==='error'?'error':'');
  $('#phase').textContent = T(PHASE_KEYS[curStatus] || 'phase_idle');
  $('#cancelbtn').style.display = (curStatus==='loading'||curStatus==='finalizing') ? '' : 'none';
  // uploads can't share a session with a live recording / running pipeline
  const busy = ['live','loading','finalizing'].includes(curStatus);
  const up = $('#uplabel');
  if (up){ up.style.opacity = busy ? '.45' : ''; up.style.pointerEvents = busy ? 'none' : ''; }
  document.title = (curStatus==='live' ? '🔴 ' : curStatus==='finalizing'||curStatus==='loading' ? '⏳ ' : '')
                 + 'Seconded';
}

async function cancelProcessing(){
  if(!confirm(T('confirm_cancel'))) return;
  stopMic();
  const r = await fetch('/cancel', {method:'POST'});
  const d = await r.json().catch(()=>({}));
  if(!r.ok){ setStatus(T('cancel_failed') + (d.error || r.status)); return; }
  clearTranscriptUI();
  setStatus(T('stopping'));
}

// ---------- summary template/length/language options ----------
let TPLS = [], LENS = [], SLANGS = [];

async function loadSettings(){
  try {
    const d = await (await fetch('/api/templates')).json();
    TPLS = d.templates || []; LENS = d.lengths || []; SLANGS = d.summary_langs || [];
    fillSel('#tplsel', TPLS, I18N.Ttpl);
    fillSel('#lensel', LENS, I18N.Tlen);
    fillSel('#langsum', [{id:'auto', label:'Auto (detect)'}, ...SLANGS],
            (id, label) => id === 'auto' ? I18N.Tsumlang_auto() : label);
    $('#tplsel').onchange = saveSettings;
    $('#lensel').onchange = saveSettings;
    $('#langsum').onchange = saveSettings;
    // restore the user's last choices: localStorage survives refreshes
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem('ma_settings') || '{}'); } catch(e){}
    if (TPLS.some(t => t.id === saved.template)) $('#tplsel').value = saved.template;
    if (LENS.some(l => l.id === saved.length)) $('#lensel').value = saved.length;
    const langOk = id => id === 'auto' || SLANGS.some(l => l.id === id);
    if (langOk(saved.language)) $('#langsum').value = saved.language;
    // a non-default choice already on the server (another device) wins
    try {
      const s = await (await fetch('/api/state')).json();
      if (s.template && s.template !== (d.defaults||{}).template && TPLS.some(t=>t.id===s.template))
        $('#tplsel').value = s.template;
      if (s.length && s.length !== (d.defaults||{}).length && LENS.some(l=>l.id===s.length))
        $('#lensel').value = s.length;
      if (s.summary_lang && s.summary_lang !== 'auto' && langOk(s.summary_lang))
        $('#langsum').value = s.summary_lang;
    } catch(e){}
    saveSettings();   // push the restored selection to the server
  } catch(e){}
}
function fillSel(sel, items, tfn){
  const el = $(sel); el.replaceChildren();
  for(const it of items){
    const o = document.createElement('option');
    o.value = it.id; o.textContent = tfn(it.id, it.label); el.appendChild(o);
  }
}
async function saveSettings(){
  const settings = {template: $('#tplsel').value, length: $('#lensel').value,
                    language: $('#langsum').value};
  try { localStorage.setItem('ma_settings', JSON.stringify(settings)); } catch(e){}
  await api('/api/settings', settings);
}

// ---------- live translation ----------
// per-device setting: each participant picks their own target language.
// The server keeps the live config (broadcast to everyone's SSE); localStorage
// only remembers THIS device's choice for the next session.
const transState = { cfg: null, targets: [], available: true, voice: false, seen: new Set() };

function transVoicePref(){ try { return localStorage.getItem('ma_trans_voice') === '1'; } catch(e){ return false; } }

function fillTransSelectors(){
  const srcSel = $('#trans-source'), tgtSel = $('#trans-target');
  const prevSrc = srcSel.value, prevTgt = tgtSel.value;
  srcSel.replaceChildren(); tgtSel.replaceChildren();
  const auto = document.createElement('option');
  auto.value = 'auto'; auto.textContent = T('trans_auto'); srcSel.appendChild(auto);
  for (const t of transState.targets){
    const o1 = document.createElement('option');
    o1.value = t.id; o1.textContent = I18N.Ttrans(t.id, t.name); srcSel.appendChild(o1);
    const o2 = document.createElement('option');
    o2.value = t.id; o2.textContent = I18N.Ttrans(t.id, t.name); tgtSel.appendChild(o2);
  }
  srcSel.value = prevSrc || 'auto';
  tgtSel.value = prevTgt || transDefaultTarget();
}

// sensible default target: the user's UI language when it's a translation
// target (UI English -> Spanish), else the first target (Chinese).
function transDefaultTarget(){
  const ui = I18N.lang === 'zh-TW' ? 'zh-TW' : I18N.lang;
  const ids = transState.targets.map(t => t.id);
  if (ui === 'en') return ids.includes('es') ? 'es' : ids[0];
  if (ids.includes(ui)) return ui;
  return ui.startsWith('zh') ? (ids.includes('zh') ? 'zh' : ids[0]) : ids[0];
}

async function loadTranslation(){
  try {
    const d = await (await fetch('/api/translate')).json();
    transState.targets = d.targets || [];
    transState.available = d.available !== false;
    fillTransSelectors();
    try { transState.saved = JSON.parse(localStorage.getItem('ma_trans') || 'null'); } catch(e){ transState.saved = null; }
    if (d.enabled && d.config){
      transState.cfg = {enabled: true, ...d.config};
      if (transState.targets.some(t => t.id === d.config.target)) $('#trans-target').value = d.config.target;
      $('#trans-source').value = d.config.source || 'auto';
      transState.seen = new Set();
      showTransUI(true);
    } else if (transState.saved && transState.saved.target &&
               transState.targets.some(t => t.id === transState.saved.target)){
      // remember this device's choice for language (not the on/off switch —
      // translation must never start by itself)
      $('#trans-target').value = transState.saved.target;
      $('#trans-source').value = transState.saved.source || 'auto';
      paintTransUI(false);
    }
    if ($('#translines').children.length) showTransUI(!!transState.cfg);
  } catch(e){}
}

async function toggleTranslation(){
  if (!transState.cfg){
    const target = $('#trans-target').value, source = $('#trans-source').value;
    const r = await fetch('/api/translate', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({enabled: true, source, target})});
    const d = await r.json().catch(()=>({}));
    if (!r.ok){ setStatus(T('trans_failed') + (d.error || r.status)); return; }
    transState.cfg = {enabled: true, source, target};
    transState.seen = new Set();
    try { localStorage.setItem('ma_trans', JSON.stringify({source, target})); } catch(e){}
    transState.saved = {source, target};
    showTransUI(true);
    enableDubIfVoice();
  } else {
    await api('/api/translate', {enabled: false});
    transState.cfg = null;
    showTransUI(false);
    stopTransVoice();
  }
  saveSettings();
}

function showTransUI(on){
  const box = $('#translines');
  box.style.display = on ? '' : 'none';
  if (on && !box.children.length){
    box.innerHTML = `<div class="empty" style="padding:24px 0;font-size:13px">${escapeHtml(T('trans_hint_after'))}</div>`;
  }
  paintTransUI(on);
}

function paintTransUI(on){
  $('#trans-btn').textContent = on ? T('trans_btn_stop') : T('trans_btn_start');
  const hint = $('#trans-hint');
  if (on){
    const t = transState.targets.find(x => x.id === transState.cfg.target);
    hint.textContent = T('trans_hint_live', {lang: I18N.Ttrans(transState.cfg.target, t ? t.name : transState.cfg.target)});
  } else {
    hint.textContent = T('trans_hint_off');
  }
  // optional spoken translation — only meaningful while translating
  const vb = $('#trans-voice-btn');
  vb.style.display = on ? '' : 'none';
  vb.textContent = transState.voice ? T('trans_voice_on') : T('trans_voice_off');
}

function onTranslationEvent(d){
  if (!transState.cfg || !d.text) return;
  if (transState.seen.has(d.t)) return;   // SSE replay on reconnect: no duplicates
  transState.seen.add(d.t);
  const box = $('#translines');
  const empty = box.querySelector('.empty'); if (empty) empty.remove();
  const div = document.createElement('div'); div.className = 'line';
  div.innerHTML = `<div class="who" style="color:var(--accent2)">${escapeHtml(T('trans_heading'))}</div>
    <div class="txt"><span class="ts">${fmt(d.t)}</span>${escapeHtml(d.text)}</div>`;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
  if (transState.voice) speakTranslation(d.text, d.target);
}

function onTranslationOff(d){
  if (transState.cfg){ transState.cfg = null; showTransUI(false); stopTransVoice(); }
  setStatus(d.reason === 'errors' ? T('trans_off_errors') : T('trans_off_backend') + (d.reason || ''));
}

// ---------- server-side dubbing (issue #3, translated voice from the server) ----------
const dub = { configured:false, on:false, q:[], playing:false, heard:new Set() };

async function loadDub(){
  try {
    const d = await (await fetch('/api/tts')).json();
    dub.configured = !!d.backend || (d.configured && d.configured !== 'off');
    dub.on = !!d.enabled;
  } catch(e){}
}

function onTtsReady(d){
  if (!d || !d.url || !dub.on || !transState.voice) return;
  if (dub.heard.has(d.url)) return;      // SSE replay on reconnect: no double play
  if (dub.heard.size > 2000) dub.heard.clear();
  dub.heard.add(d.url);
  dub.q.push(d.url);
  pumpDub();
}

function pumpDub(){
  if (dub.playing || !dub.q.length) return;
  dub.playing = true;
  const a = new Audio(dub.q.shift());
  a.onended = a.onerror = () => { dub.playing = false; pumpDub(); };
  a.play().catch(() => { dub.playing = false; dub.q.length = 0; });
}

function stopDub(){ dub.q.length = 0; dub.playing = false; }

async function enableDubIfVoice(){
  // translation just switched on with voice already preferred: ask the
  // server for dubbed audio if it has a TTS backend (silent otherwise)
  if (!dub.configured || !transState.voice) return;
  try {
    const r = await fetch('/api/tts', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({enabled: true})});
    const d = await r.json().catch(()=>({}));
    dub.on = r.ok && d.enabled === true;
  } catch(e){ dub.on = false; }
}

// ---------- voice profiles (issue #4: pre-enrolled voices + consent) ----------
let vrec = null, vchunks = [], vstream = null;

async function loadVoices(){
  try {
    const d = await (await fetch('/api/voices')).json();
    $('#voice-warn').style.display = d.embedder_available ? 'none' : '';
    renderVoices(d.profiles || []);
  } catch(e){ $('#voices-card').style.display = 'none'; }
}

function renderVoices(list){
  const box = $('#voices-list'); box.replaceChildren();
  if (!list.length){
    const e = document.createElement('div');
    e.className = 'empty'; e.style.cssText = 'padding:10px 0;font-size:12.5px';
    e.textContent = T('voices_empty'); box.appendChild(e); return;
  }
  for (const p of list){
    const row = document.createElement('div');
    row.style.cssText = 'display:flex;gap:12px;align-items:center;padding:4px 0;font-size:13px';
    const nm = document.createElement('b'); nm.textContent = p.name; nm.style.flex = '1';
    const lab = document.createElement('label'); lab.style.cssText = 'display:flex;gap:5px;align-items:center;color:var(--dim)';
    const cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = !!p.allow_live;
    cb.onchange = () => api('/api/voices/' + encodeURIComponent(p.name), {allow_live: cb.checked});
    lab.appendChild(cb); lab.appendChild(document.createTextNode(T('voice_allow_live')));
    const del = document.createElement('button'); del.className = 'ghost'; del.textContent = '✕'; del.title = T('voice_deleted');
    del.onclick = async () => {
      await fetch('/api/voices/' + encodeURIComponent(p.name), {method:'DELETE'});
      setStatus(T('voice_deleted')); loadVoices();
    };
    row.appendChild(nm); row.appendChild(lab); row.appendChild(del); box.appendChild(row);
  }
}

function requireVoiceConsent(){
  if (!$('#voice-consent').checked){ setStatus(T('voice_consent')); $('#voice-consent').focus(); return false; }
  if (!$('#voice-name').value.trim()){ $('#voice-name').focus(); return false; }
  return true;
}

async function toggleVoiceRec(){
  if (vrec){ vrec.stop(); return; }
  if (!requireVoiceConsent()) return;
  try { vstream = await navigator.mediaDevices.getUserMedia({audio: true}); }
  catch(e){ setStatus(T('voice_failed') + e.message); return; }
  vchunks = [];
  vrec = new MediaRecorder(vstream);
  vrec.ondataavailable = e => { if (e.data.size) vchunks.push(e.data); };
  vrec.onstop = async () => {
    if (vstream) vstream.getTracks().forEach(t => t.stop());
    vstream = null; vrec = null;
    $('#voice-rec-btn').textContent = T('voice_enroll');
    await uploadVoice(new Blob(vchunks, {type: 'audio/webm'}));
  };
  vrec.start();
  $('#voice-rec-btn').textContent = T('voice_enroll_stop');
}

async function uploadVoice(blob){
  const fd = new FormData();
  fd.append('name', $('#voice-name').value.trim());
  fd.append('consent', 'true');
  fd.append('file', blob, 'enrollment.webm');
  try {
    const r = await fetch('/api/voices', {method: 'POST', body: fd});
    const d = await r.json().catch(() => ({}));
    if (!r.ok){ setStatus(T('voice_failed') + (d.error || r.status)); return; }
    setStatus(T('voice_enrolled', {name: d.name}));
    loadVoices();
  } catch(e){ setStatus(T('voice_failed') + e.message); }
}

// ---------- spoken translation (browser speechSynthesis, fully local) ----------
function transVoiceLang(target){ return target === 'zh-TW' ? 'zh-TW' : (target === 'zh' ? 'zh-CN' : target); }

function speakTranslation(text, target){
  if (dub.on) return;   // the server already dubbed this sentence
  if (!('speechSynthesis' in window)) return;
  const u = new SpeechSynthesisUtterance(text);
  u.lang = transVoiceLang(target);
  const v = speechSynthesis.getVoices().find(v => v.lang && v.lang.toLowerCase().startsWith(u.lang.toLowerCase().slice(0,2)));
  if (v) u.voice = v;
  speechSynthesis.speak(u);
}

async function toggleTransVoice(){
  transState.voice = !transState.voice;
  try { localStorage.setItem('ma_trans_voice', transState.voice ? '1' : '0'); } catch(e){}
  if (!transState.voice){ stopTransVoice(); }
  else if ('speechSynthesis' in window) speechSynthesis.getVoices();  // warm voice list
  if (dub.configured){
    // ask the server to synthesize the translated speech for this session
    try {
      const r = await fetch('/api/tts', {method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({enabled: transState.voice})});
      const d = await r.json().catch(()=>({}));
      dub.on = r.ok && d.enabled === true;
    } catch(e){ dub.on = false; }
    if (!dub.on) stopDub();
  }
  paintTransUI(!!transState.cfg);
}

function stopTransVoice(){
  if ('speechSynthesis' in window) speechSynthesis.cancel();
  stopDub();
}

// ---------- sidebar: session list ----------
let SESSIONS = [];

async function loadSidebar(){
  try {
    const d = await (await fetch('/api/history')).json();
    SESSIONS = d.sessions || [];
    renderSidebar();
  } catch(e){}
}

function renderSidebar(){
  const list = $('#sidebar-list');
  const q = ($('#sess-filter').value || '').trim().toLowerCase();
  const shown = q ? SESSIONS.filter(s => (s.name || s.dir).toLowerCase().includes(q)) : SESSIONS;
  list.replaceChildren();
  if(!SESSIONS.length){
    list.innerHTML = `<div class="empty" style="padding:20px 0;font-size:13px">${escapeHtml(T('no_sessions'))}</div>`;
    return;
  }
  if(!shown.length){
    list.innerHTML = `<div class="empty" style="padding:20px 0;font-size:13px">${escapeHtml(T('no_match', {q}))}</div>`;
    return;
  }
  for(const s of shown){
    const item = document.createElement('div');
    item.className = 'session-item' + (s.dir === currentSession ? ' active' : '');
    const date = s.created_at ? new Date(s.created_at).toLocaleString([], {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'}) : '';
    item.innerHTML = `
      <div class="name">${escapeHtml(s.name || s.dir)}${s.current?`<span class="badge current">${escapeHtml(T('badge_current'))}</span>`:''}</div>
      <div class="meta"><span>${date}</span><span>${fmtDur(s.duration_s)}</span>${s.has_summary?`<span class="badge">${escapeHtml(T('badge_done'))}</span>`:''}</div>
      <div class="sess-actions">
        <button title="${escapeHtml(T('rename'))}" onclick="event.stopPropagation();renameSession('${jsq(s.dir)}','${jsq(s.name || s.dir)}')">✎</button>
        <button title="${escapeHtml(T('del'))}" onclick="event.stopPropagation();deleteSession('${jsq(s.dir)}','${jsq(s.name || s.dir)}')">🗑</button>
      </div>`;
    item.onclick = () => selectSession(s.dir, s.name);
    // keyboard access: focusable rows, Enter/Space opens like a click
    item.tabIndex = 0;
    item.setAttribute('role', 'button');
    item.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); item.click(); }
    });
    list.appendChild(item);
  }
}
// safe inline-JS string escaping (values are user-typed session names)
function jsq(s){ return String(s).replace(/\\/g,'\\\\').replace(/'/g,"\\'").replace(/"/g,'&quot;').replace(/\n/g,'\\n'); }

async function renameSession(dir, oldName){
  const n = prompt(T('rename_prompt'), oldName);
  if (n === null) return;
  const r = await fetch(`/history/${dir}/rename`, {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({name: n})});
  if (!r.ok){ const d = await r.json().catch(()=>({})); setStatus(T('rename_failed') + (d.error || r.status)); return; }
  loadSidebar();
}

async function deleteSession(dir, name){
  if (!confirm(T('confirm_delete', {name}))) return;
  const r = await fetch(`/history/${dir}`, {method:'DELETE'});
  if (!r.ok){ const d = await r.json().catch(()=>({})); setStatus(T('delete_failed') + (d.error || r.status)); return; }
  if (currentSession === dir) currentSession = null;
  loadSidebar();
}

// ---------- select a session ----------
function selectSession(dir, name){
  currentSession = dir;
  loadSidebar();          // re-render to move the active highlight
  viewSession(dir, name);
}

async function viewSession(dir, name){
  const d = await (await fetch(`/history/${dir}/view`)).json();
  if (d.error){ setStatus(T('open_failed') + d.error); return; }
  $('#m-title').textContent = d.name || dir;

  if (TPLS.length === 0) await loadSettings();

  buildDlBar('#m-dlbar', `/history/${dir}/download/`);
  // legacy/hidden template ids (e.g. old 'default' sessions) aren't in the
  // dropdown — align the stored setting with what the select actually shows
  if (!TPLS.some(t => t.id === d.template)) d.template = (TPLS[0]||{}).id;
  if (!LENS.some(l => l.id === d.length)) d.length = 'medium';
  window.viewSessionSettings = {template: d.template, length: d.length};
  $('#m-dlbar').insertAdjacentHTML('beforeend',
    `<span class="dl-group" style="gap:6px">
       <select id="m-tplsel" aria-label="${escapeHtml(T('tplsel_title'))}" onchange="window.viewSessionSettings.template=this.value"
         style="padding:8px;border-radius:8px;border:1px solid var(--line);background:var(--panel2);color:var(--fg);font-size:12.5px">
         ${TPLS.map(t=>`<option value="${t.id}" ${d.template===t.id?'selected':''}>${escapeHtml(I18N.Ttpl(t.id, t.label))}</option>`).join('')}
       </select>
       <select id="m-lensel" aria-label="${escapeHtml(T('lensel_title'))}" onchange="window.viewSessionSettings.length=this.value"
         style="padding:8px;border-radius:8px;border:1px solid var(--line);background:var(--panel2);color:var(--fg);font-size:12.5px">
         ${LENS.map(l=>`<option value="${l.id}" ${d.length===l.id?'selected':''}>${escapeHtml(I18N.Tlen(l.id, l.label))}</option>`).join('')}
       </select>
       <button onclick="regenerateHistory('${jsq(dir)}')">${escapeHtml(T('regenerate_short'))}</button>
       <button onclick="rediarizeHistory('${jsq(dir)}')" title="${escapeHtml(T('rediarize_title'))}">${escapeHtml(T('rediarize_short'))}</button>
     </span>`);

  const t = d.timings || {}, mods = d.models || {};
  // keep transcript text for the translate button; remove any old translation
  window._mTranscript = (d.segments || []).map(sg => `Speaker ${sg.speaker+1}: ${sg.text}`).join('\n');
  $('#m-trans-out') && $('#m-trans-out').remove();
  const bits = [];
  if(t.transcription_s) bits.push(T('t_transcription', {d: fmtDur(t.transcription_s)}));
  if(t.diarization_s)   bits.push(T('t_diarization',   {d: fmtDur(t.diarization_s)}));
  if(t.summary_s)       bits.push(T('t_summary',       {d: fmtDur(t.summary_s)}));
  let notes = '';
  if(bits.length || mods.asr || mods.summary){
    notes = `<div style="font-size:12.5px;color:var(--dim);margin-bottom:14px">` +
      (bits.length ? `⏱ ${bits.join(' · ')}` : '') +
      ((bits.length && (mods.asr||mods.summary)) ? ' &nbsp;·&nbsp; ' : '') +
      [mods.asr, mods.summary].filter(Boolean).map(escapeHtml).join(' · ') + `</div>`;
  }
  let html = notes;
  for(const sg of d.segments){
    html += `<div class="line"><div class="who" style="color:${colorFor(sg.speaker)}">${escapeHtml(T('speaker', {n: sg.speaker+1}))}</div>
      <div class="txt"><span class="ts">${fmt(sg.start)} → ${fmt(sg.end)}</span>${escapeHtml(sg.text)}</div></div>`;
  }
  if(d.summary){
    html += `<h2 style="margin-top:24px;font-size:13px;text-transform:uppercase;letter-spacing:1.2px;color:var(--dim)">${escapeHtml(T('summary_heading'))}</h2>
      <div class="md">${mdToHtml(d.summary)}</div>`;
  }
  $('#m-body').innerHTML = html || `<div class="empty">${escapeHtml(T('no_transcript_data'))}</div>`;
  if (transState.available && d.segments && d.segments.length && transState.targets.length){
    const ids = transState.targets.map(t => t.id);
    const dflt = ids.includes($('#trans-target') && $('#trans-target').value) ? $('#trans-target').value : transDefaultTarget();
    const opts = transState.targets.map(x =>
      `<option value="${x.id}" ${x.id===dflt?'selected':''}>${escapeHtml(I18N.Ttrans(x.id, x.name))}</option>`).join('');
    $('#m-body').insertAdjacentHTML('beforeend',
      `<div style="display:flex;gap:8px;align-items:center;margin-top:18px">
         <select id="m-trans-sel" style="padding:8px;border-radius:8px;border:1px solid var(--line);background:var(--panel2);color:var(--fg);font-size:12.5px">${opts}</select>
         <button id="m-trans-btn" onclick="translateFullTranscript('${jsq(dir)}')">${escapeHtml(T('trans_full_btn'))}</button>
       </div><div id="m-trans-out"></div>`);
  }
  const m = $('#modal');
  if (!m.open) m.showModal();
}

// ---------- tiny markdown renderer (headings, bold, lists, checkboxes) ----------
function mdToHtml(md){
  const out = []; let inUl = false;
  const inline = t => escapeHtml(t)
    .replace(/\*\*(.+?)\*\*/g, '<b>$1</b>')
    .replace(/`([^`]+)`/g, '<code>$1</code>');
  for (const raw of md.split('\n')){
    const ln = raw.replace(/\s+$/, '');
    let m;
    if ((m = ln.match(/^(#{1,4})\s+(.*)/))) {
      if (inUl){ out.push('</ul>'); inUl = false; }
      const lvl = m[1].length;
      out.push(`<h${lvl}>${inline(m[2])}</h${lvl}>`);
    } else if ((m = ln.match(/^\s*[-*]\s+\[([ xX])\]\s+(.*)/))) {
      if (!inUl){ out.push('<ul>'); inUl = true; }
      const done = m[1].toLowerCase() === 'x';
      out.push(`<li class="task" style="${done?'opacity:.55;text-decoration:line-through':''}">${done?'✅':'⬜'} ${inline(m[2])}</li>`);
    } else if ((m = ln.match(/^\s*[-*]\s+(.*)/))) {
      if (!inUl){ out.push('<ul>'); inUl = true; }
      out.push(`<li>${inline(m[1])}</li>`);
    } else if (/^\s*(---|———)\s*$/.test(ln)) {
      if (inUl){ out.push('</ul>'); inUl = false; }
      out.push('<hr>');
    } else if (ln.trim() === '') {
      if (inUl){ out.push('</ul>'); inUl = false; }
    } else {
      if (inUl){ out.push('</ul>'); inUl = false; }
      out.push(`<p>${inline(ln)}</p>`);
    }
  }
  if (inUl) out.push('</ul>');
  return out.join('\n');
}

let regenWatch = null;
async function regenerateHistory(dir){
  const settings = window.viewSessionSettings || {template:'default', length:'medium'};
  const r = await fetch(`/history/${dir}/regenerate`, {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify(settings)});
  const d = await r.json().catch(()=>({}));
  if(!r.ok){ setStatus(T('regen_failed') + (d.error || r.status)); return; }
  regenWatch = {dir};
  setStatus(T('regen_started'));
}
async function rediarizeHistory(dir){
  const r = await fetch(`/history/${dir}/rediarize`, {method:'POST'});
  const d = await r.json().catch(()=>({}));
  if(!r.ok){ setStatus(T('regen_failed') + (d.error || r.status)); return; }
  regenWatch = {dir};
  setStatus(T('rediarize_started'));
}
function onRegenDone(){
  if (!regenWatch) return;
  const dir = regenWatch.dir; regenWatch = null;
  viewSession(dir, '');
}
function closeModal(){ const m = $('#modal'); if (m.open) m.close(); }

// ---------- translate a finished session's transcript (modal) ----------
async function translateFullTranscript(dir){
  const btn = $('#m-trans-btn'), out = $('#m-trans-out'), sel = $('#m-trans-sel');
  if (!btn || !out) return;
  const target = sel ? sel.value : transDefaultTarget();
  btn.disabled = true;
  const orig = btn.textContent;
  btn.textContent = T('trans_full_busy');
  // transcript text without timestamps/speaker prefixes except speaker tag
  let text = (window._mTranscript || '').slice(0, 24000);
  const truncated = (window._mTranscript || '').length > 24000;
  try {
    const r = await fetch('/api/translate/text', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({text, target, source: 'auto'})});
    const d = await r.json().catch(()=>({}));
    if (!r.ok) throw new Error(d.error || r.status);
    out.innerHTML = `<h2 style="margin-top:24px;font-size:13px;text-transform:uppercase;letter-spacing:1.2px;color:var(--dim)">${escapeHtml(T('trans_heading'))}</h2>` +
      (truncated ? `<div style="font-size:12px;color:var(--amber);margin-bottom:8px">${escapeHtml(T('trans_full_truncated'))}</div>` : '') +
      `<div class="md" style="white-space:pre-wrap">${escapeHtml(d.translated || '')}</div>`;
  } catch(e){
    out.innerHTML = `<div style="color:var(--red);font-size:13px;margin-top:10px">${escapeHtml(T('trans_full_failed') + e.message)}</div>`;
  } finally {
    btn.disabled = false; btn.textContent = orig;
  }
}

// ---------- keyboard shortcuts ----------
document.addEventListener('keydown', (ev) => {
  // (native <dialog> already closes the modal on Escape)
  if (ev.key === '/' && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName)){
    ev.preventDefault(); $('#sess-filter').focus();
  }
});

// ---------- mic devices ----------
async function listMicDevices(){
  const sel = $('#micdev');
  try {
    let devs = await navigator.mediaDevices.enumerateDevices();
    let inputs = devs.filter(d => d.kind === 'audioinput');
    if (!inputs.length && !mediaStream){
      const tmp = await navigator.mediaDevices.getUserMedia({audio:true});
      tmp.getTracks().forEach(t=>t.stop());
      devs = await navigator.mediaDevices.enumerateDevices();
      inputs = devs.filter(d => d.kind === 'audioinput');
    }
    const prev = sel.value;
    sel.replaceChildren();
    if (!inputs.length){ sel.innerHTML = `<option value="">${escapeHtml(T('no_mic'))}</option>`; return; }
    for (const d of inputs){
      const o = document.createElement('option');
      o.value = d.deviceId;
      o.textContent = d.label || T('mic_fallback', {id: d.deviceId.slice(0,6)});
      sel.appendChild(o);
    }
    if (prev) sel.value = prev;   // keep the user's pick across devicechange
  } catch(e){ sel.innerHTML = `<option value="">${escapeHtml(T('mic_list_unavailable'))}</option>`; }
}

async function refreshPermBanner(){
  const b = $('#perm-banner');
  try {
    if (!navigator.permissions || !window.isSecureContext){ b.style.display='none'; return; }
    const st = await navigator.permissions.query({name:'microphone'});
    b.style.display = (st.state === 'granted') ? 'none' : '';
    st.onchange = () => { b.style.display = (st.state === 'granted') ? 'none' : ''; listMicDevices(); };
  } catch(e){ b.style.display='none'; }
}
async function grantMic(){
  try {
    const s = await navigator.mediaDevices.getUserMedia({audio:true});
    s.getTracks().forEach(t=>t.stop());
    listMicDevices(); refreshPermBanner();
    setStatus(T('mic_allowed'));
  } catch(e){ setStatus(T('mic_denied')+e.message); }
}

// ---------- mic capture ----------
let audioCtx=null, procNode=null, mediaStream=null, mixGain=null;
let sysStream=null, sysSrc=null;
let workletReady=null;   // cached addModule() result (true/false)

function ensureWorklet(ctx){
  if (workletReady === null){
    workletReady = ctx.audioWorklet
      ? ctx.audioWorklet.addModule('static/worklet-processor.js').then(()=>true).catch(()=>false)
      : Promise.resolve(false);
  }
  return workletReady;
}

async function makePipeline(){
  audioCtx = new AudioContext({sampleRate:16000});
  mixGain = audioCtx.createGain();
  const onChunk = (f32) => {
    if ((meterTick++ & 7) === 0){
      let sum=0; for(let i=0;i<f32.length;i+=16) sum += f32[i]*f32[i];
      const rms = Math.sqrt(sum/(f32.length/16));
      const bars='▁▂▃▄▅▆▇█';
      $('#meter').textContent = '🎚 '+bars[Math.min(7,Math.floor(rms*40))]+(rms<0.005?'  '+T('silent'):'');
    }
    const i16 = new Int16Array(f32.length);
    for(let i=0;i<f32.length;i++){ let v=Math.max(-1,Math.min(1,f32[i])); i16[i]=v<0?v*32768:v*32767; }
    fetch('/ingest',{method:'POST', body:i16.buffer}).catch(()=>{});
  };
  let meterTick = 0;
  if (await ensureWorklet(audioCtx)){
    // audio-thread capture: survives background-tab throttling, no main-thread jank
    procNode = new AudioWorkletNode(audioCtx, 'pcm-tee');
    procNode.port.onmessage = (ev) => onChunk(ev.data.pcm);
  } else {
    // fallback for engines without AudioWorklet (the legacy path, main thread)
    procNode = audioCtx.createScriptProcessor(4096, 1, 1);
    procNode.onaudioprocess = (ev) => onChunk(ev.inputBuffer.getChannelData(0));
  }
  mixGain.connect(procNode); procNode.connect(audioCtx.destination);
}

function attachMic(){
  const src = audioCtx.createMediaStreamSource(mediaStream);
  src.connect(mixGain);
}

async function attachSystemAudio(){
  try {
    const stream = await navigator.mediaDevices.getDisplayMedia({video:false, audio:true});
    if (stream.getAudioTracks().length) return setupSystemAudio(stream);
    stream.getTracks().forEach(t=>t.stop());
  } catch(e){}

  const stream = await navigator.mediaDevices.getDisplayMedia({video:true, audio:true});
  if (!stream.getAudioTracks().length){
    stream.getTracks().forEach(t=>t.stop());
    throw new Error(T('no_sys_audio'));
  }
  return setupSystemAudio(stream);
}

function setupSystemAudio(stream){
  sysSrc = audioCtx.createMediaStreamSource(stream);
  sysSrc.connect(mixGain);
  sysStream = stream;
  const track = stream.getAudioTracks()[0];
  track.onended = () => {
    try{ sysSrc.disconnect(); }catch(e){}
    sysStream=null; sysSrc=null; $('#addsysbtn').style.display='';
    setStatus(T('meeting_audio_stopped'));
  };
  return track.label || T('sys_audio_label');
}

async function startWithMic(){ await startCapture(false); }
async function startWithBoth(){ await startCapture(true); }

async function startCapture(withSystem){
  if (!navigator.mediaDevices || !window.isSecureContext){
    // build the exact URL this device should use — guessing the LAN IP is the
    // #1 pairing dead-end; 8766 only exists if the server got --https-port
    setStatus(T('mic_blocked_https').replace(/<[^>]*>/, location.hostname)
            .replace('8766', String((location.port && location.port !== '8765')
                                    ? location.port : '8766')));
    return;
  }
  setStatus(T('requesting_mic'));
  const start = await fetch('/start', {method:'POST'});
  if (!start.ok){
    // e.g. 409 'already live' — capturing twice would double-ingest audio
    const d = await start.json().catch(()=>({}));
    setStatus(T('start_failed') + (d.error || start.status));
    return;
  }
  const constraints = {audio:{echoCancellation:true, noiseSuppression:true}};
  const devId = $('#micdev').value;
  if (devId) constraints.audio.deviceId = {exact: devId};
  try { mediaStream = await navigator.mediaDevices.getUserMedia(constraints); }
  catch(err){
    try { mediaStream = await navigator.mediaDevices.getUserMedia({audio:true}); }
    catch(e2){
      api('/reset');   // never leave the server live with nothing streaming
      setStatus(T('mic_denied')+e2.message); return;
    }
  }
  await makePipeline(); attachMic();
  const devName = $('#micdev').selectedOptions[0];
  let label = T('recording_from', {dev: devName ? devName.textContent : T('from_mic')});
  if (withSystem){
    try {
      const sysLabel = await attachSystemAudio();
      label += ` + ${sysLabel}`;
      $('#addsysbtn').style.display='none';
    } catch(e){
      // mic capture is already rolling — offer to add the meeting audio again
      $('#addsysbtn').style.display='';
      setStatus(label + ' — ' + T('sys_audio_not_added') + e.message);
      return;
    }
  } else {
    $('#addsysbtn').style.display='';
  }
  setStatus(label);
}

async function addMeetingAudio(){
  if (!audioCtx){ setStatus(T('start_mic_first')); return; }
  try {
    const sysLabel = await attachSystemAudio();
    $('#addsysbtn').style.display='none';
    setStatus(T('added_both', {label: sysLabel}));
  } catch(e){ setStatus(T('add_audio_failed')+e.message); }
}

function stopMic(){
  if(mediaStream) mediaStream.getTracks().forEach(t=>t.stop());
  if(sysStream) sysStream.getTracks().forEach(t=>t.stop());
  if(procNode){ try{procNode.disconnect();}catch(e){} }
  if(audioCtx){ audioCtx.close().catch(()=>{}); }
  mediaStream=null; procNode=null; audioCtx=null; mixGain=null; sysStream=null; sysSrc=null;
  $('#meter').textContent=''; $('#addsysbtn').style.display='none';
}

function endMeeting(){ stopMic(); api('/end'); }
async function resetSession(){
  if(!confirm(T('confirm_discard'))) return;
  stopMic(); await api('/reset'); clearTranscriptUI();
}

// ---------- new session ----------
async function newSession(){
  // the prominent sidebar button must not nuke a recording without a word
  if (['live','loading'].includes(curStatus) && !confirm(T('confirm_discard'))) return;
  stopMic(); await api('/reset'); clearTranscriptUI();
  $('#sessname').value = '';
  currentSession = null;
  setStatus(T('new_session_ready'));
  loadSidebar();
}

// ---------- upload (own session; drag & drop + picker) ----------
function uploadFile(f){
  if (!f) return;
  if (curStatus === 'live' || curStatus === 'loading'){
    setStatus(T('upload_busy_rec'));
    return;
  }
  if (curStatus === 'finalizing'){
    setStatus(T('upload_busy_proc'));
    return;
  }
  // fresh session: clear whatever the view was showing
  clearTranscriptUI();
  currentSession = null;
  $('#sessname').value = '';

  const bar = $('#upprog'), fill = bar.firstElementChild;
  bar.style.display = ''; fill.style.width = '0';
  setStatus(T('uploading', {name: f.name, mb: (f.size/1e6).toFixed(1)}));
  const xhr = new XMLHttpRequest();
  const fd = new FormData(); fd.append('file', f);
  xhr.open('POST', '/upload');
  xhr.upload.onprogress = (e) => {
    if (!e.lengthComputable) return;
    const p = Math.round(e.loaded / e.total * 100);
    fill.style.width = p + '%';
    setStatus(T('uploading', {name: f.name, mb: (f.size/1e6).toFixed(1)}) + ` — ${p}%`);
  };
  xhr.onload = () => {
    let msg;
    try { const d = JSON.parse(xhr.responseText);
      msg = xhr.ok ? T('processing_file', {name: f.name}) : T('upload_failed') + (d.error || xhr.status);
    } catch(e){ msg = T('upload_failed_http', {code: xhr.status}); }
    setStatus(msg);
    setTimeout(() => { bar.style.display='none'; fill.style.width='0'; }, 1200);
  };
  xhr.onerror = () => { setStatus(T('upload_network_error')); bar.style.display='none'; };
  xhr.send(fd);
}

$('#upfile').addEventListener('change', (ev) => { uploadFile(ev.target.files[0]); ev.target.value=''; });

// drag & drop onto the dropzone
const dz = $('#dropzone');
for (const evt of ['dragenter','dragover'])
  dz.addEventListener(evt, e => { e.preventDefault(); dz.classList.add('drag'); });
for (const evt of ['dragleave','dragend','drop'])
  dz.addEventListener(evt, e => { e.preventDefault(); dz.classList.remove('drag'); });
dz.addEventListener('drop', e => {
  const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
  if (f) uploadFile(f);
});
// don't let a dropped file elsewhere in the page navigate away from the app
window.addEventListener('dragover', e => e.preventDefault());
window.addEventListener('drop', e => e.preventDefault());

// ---------- regenerate ----------
async function regenerateCurrent(){
  const note = $('#regen-note');
  note.textContent = T('regenerating');
  const r = await fetch('/regenerate', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({template:$('#tplsel').value, length:$('#lensel').value})});
  const d = await r.json().catch(()=>({}));
  if(!r.ok){ note.textContent = T('regen_failed') + (d.error || r.status); return; }
  note.textContent = T('regenerating_banner');
}

// ---------- session name ----------
function saveName(){ const n=$('#sessname').value.trim(); if(n) api('/api/session/name',{name:n}); }

// ---------- transcript rendering ----------
const COLORS = ['#5b8cff','#ff7a5c','#3ddc84','#e8c15a','#c792ea','#f07dc4'];
function colorFor(k){ return COLORS[k % COLORS.length]; }
function fmt(sec){ const h=Math.floor(sec/3600), m=Math.floor(sec%3600/60), s=sec%60;
  return `${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${s.toFixed(2).padStart(5,'0')}`; }
function fmtDur(s){ if(!s) return ''; const h=Math.floor(s/3600), m=Math.floor(s%3600/60);
  return (h?h+'h ':'')+m+'m '+(Math.round(s%60))+'s'; }
function escapeHtml(t){ return String(t ?? '').replace(/[<>"&]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }

function clearTranscriptUI(){
  $('#lines').innerHTML = `<div class="empty" id="empty">${escapeHtml(T('empty_transcript'))}</div>`;
  $('#lines').classList.remove('collapsed');
  $('#livetext').textContent='—';
  $('#dl-card').style.display='none';
  $('#collapse-btn').style.display='none';
  const box = $('#translines');
  if (box){ box.innerHTML = ''; if (!transState.cfg) box.style.display='none'; }
}

function toggleCollapse(){
  const lines = $('#lines');
  const btn = $('#collapse-btn');
  lines.classList.toggle('collapsed');
  btn.textContent = lines.classList.contains('collapsed') ? T('expand') : T('collapse');
}

// ---------- live utterances (streaming pipeline, issue #2) ----------
// committed ~0.5 s after end of speech, speaker labeled online; the final
// pass replaces the whole transcript with the accurate version afterwards.
function onUtterance(u){
  if (!u || !u.text) return;
  const box = $('#lines');
  const empty = $('#empty');
  if (empty) empty.remove();
  $('#collapse-btn').style.display = '';
  const spk = Math.max(0, u.speaker | 0);
  const div = document.createElement('div'); div.className = 'line';
  div.innerHTML = `<div class="who" style="color:${colorFor(spk)}">${escapeHtml(T('speaker', {n: spk+1}))}</div>
    <div class="txt"><span class="ts">${fmt(u.start)}</span>${escapeHtml(u.text)}</div>`;
  box.appendChild(div);
  if (!box.classList.contains('collapsed')) box.scrollTop = box.scrollHeight;
  $('#livetext').textContent = '—';   // utterance committed: clear the partial
}

function renderFinal(d){
  clearTranscriptUI();
  const box = $('#lines');
  d.segments.forEach(sg => {
    const div = document.createElement('div'); div.className='line';
    div.innerHTML = `<div class="who" style="color:${colorFor(sg.speaker)}">${escapeHtml(T('speaker', {n: sg.speaker+1}))}</div>
      <div class="txt"><span class="ts">${fmt(sg.start)} → ${fmt(sg.end)}</span>${escapeHtml(sg.text)}</div>`;
    box.appendChild(div);
  });
  buildDlBar('#dlbar', '/download/');
  $('#dl-card').style.display='';
  $('#collapse-btn').style.display='';
  setStatus(T('final_ready'));
}

function buildDlBar(sel, base){
  $(sel).innerHTML = `
    <div class="dl-group"><span class="lbl">${escapeHtml(T('dl_notes'))}</span>
      <a class="btn" href="${base}combined?format=md">${escapeHtml(T('dl_markdown'))}</a>
      <a class="btn" href="${base}combined?format=pdf">${escapeHtml(T('dl_pdf'))}</a></div>
    <div class="dl-group"><span class="lbl">${escapeHtml(T('dl_transcript'))}</span>
      <a class="btn" href="${base}transcript?format=md">${escapeHtml(T('dl_markdown'))}</a>
      <a class="btn" href="${base}transcript?format=pdf">${escapeHtml(T('dl_pdf'))}</a></div>
    <div class="dl-group"><span class="lbl">${escapeHtml(T('dl_summary'))}</span>
      <a class="btn" href="${base}summary?format=md">${escapeHtml(T('dl_markdown'))}</a>
      <a class="btn" href="${base}summary?format=pdf">${escapeHtml(T('dl_pdf'))}</a></div>
    <div class="dl-group"><span class="lbl">${escapeHtml(T('dl_other'))}</span>
      <a class="btn" href="${base}vtt">${escapeHtml(T('dl_vtt'))}</a>
      <a class="btn" href="${base}audio.wav">${escapeHtml(T('dl_wav'))}</a></div>`;
}

// ---------- polling state ----------
setInterval(async ()=>{ try {
    const s = await (await fetch('/api/state')).json();
    if(s.status !== curStatus){
      if(s.status === 'idle' && (curStatus==='finalizing'||curStatus==='loading')) clearTranscriptUI();
      curStatus = s.status; paintBanner();
      if(curStatus === 'done') loadSidebar();
    }
    $('#dur').textContent = s.duration ? fmt(s.duration) : '';
    if (s.models && $('#models-sub')){
      const sub = `${s.models.asr} + ${s.models.summary}`;
      const el = $('#models-sub');
      if (el.textContent !== sub){ el.textContent = sub; el.title = sub; }
    }
    // real-time mode pill (issues #1-#3): confirms the streaming lane is live
    const rp = $('#rt-pill');
    if (rp){
      const rt = s.realtime || {};
      if (rt.streaming){
        rp.textContent = T('rt_pill');
        rp.title = rt.dubbing ? T('rt_tip_full') : T('rt_tip_text');
        rp.style.display = '';
      } else rp.style.display = 'none';
    }
  } catch(e){} }, 2000);

// ---------- boot ----------
I18N.applyI18n();
I18N.initLangSelect();
connect();
listMicDevices();
refreshPermBanner();
loadSettings();
loadSidebar();
transState.voice = transVoicePref();
loadDub().then(()=>loadTranslation());
loadVoices();
$('#voice-file').addEventListener('change', ev => {
  const f = ev.target.files[0];
  if (f && requireVoiceConsent()) uploadVoice(f);
  ev.target.value = '';
});
if (navigator.mediaDevices && navigator.mediaDevices.addEventListener)
  navigator.mediaDevices.addEventListener('devicechange', listMicDevices);

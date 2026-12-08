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
/* Caption screen (projector /captions + phone /watch). Read-only: it
 * subscribes to /events filtered to its language and renders the last few
 * lines big. No controls to fumble with mid-service. */
import { escapeHtml, store, adoptTokenFromUrl, colorFor } from '../core/util.js';
import { DubPlayer, speakTranslation, stopSpeech } from '../core/dub.js';

const $ = s => document.querySelector(s);
const T = (k, v) => I18N.T(k, v);
const q = new URLSearchParams(location.search);

let to = q.get('to') || store.get('ma_watch_to') || null;   // 'src' = original text
const showSrc = q.get('src') === '1';
const wantDub = q.get('dub') === '1';
if (wantDub) store.set('ma_watch_dub', '1');
const dub = new DubPlayer({ onlyLang: to && to !== 'src' ? to : null });

let es = null, lines = [], srcText = '', hasTrans = false, paused = false, serverStatus = 'idle';

// ---------- language picker ----------
async function showPicker(){
  $('#screen').style.display = 'none';
  $('#pick').hidden = false;
  const grid = $('#pick-grid'); grid.replaceChildren();
  const loading = document.createElement('div');
  loading.className = 'hint'; loading.textContent = T('loading');
  let targets = [];
  try {
    const d = await (await fetch('/api/translate')).json();
    targets = d.targets || [];
  } catch(e){}
  const guess = (navigator.languages || [navigator.language || 'en']).map(s => s.toLowerCase());
  const pref = c => c === 'en' ? 0 : guess.some(g => g.startsWith(c.slice(0, 2))) ? -1 : -2;
  targets.sort((a, b) => pref(b.id) - pref(a.id));
  for (const t of targets){
    const b = document.createElement('button');
    b.className = 'primary';
    b.textContent = I18N.Ttrans(t.id, t.name);
    b.onclick = () => choose(t.id);
    grid.appendChild(b);
  }
  $('#pick-reload').onclick = (e) => { e.preventDefault(); store.set('ma_watch_to',''); location.href = location.pathname + (wantDub ? '?dub=1' : ''); };
}
function choose(lang){
  store.set('ma_watch_to', lang);
  to = lang;
  dub.onlyLang = lang;
  location.href = location.pathname + '?to=' + encodeURIComponent(lang) + (wantDub ? '&dub=1' : '');
}

// ---------- caption screen ----------
function showScreen(){
  $('#pick').hidden = true;
  $('#screen').style.display = 'flex';
  $('#cap-lang').textContent = to === 'src' ? T('cap_src') : I18N.Ttrans(to, to);
  connect();
  pollState(); setInterval(pollState, 4000);
}

function connect(){
  if (es) es.close();
  const p = [];
  if (to && to !== 'src') p.push('lang=' + encodeURIComponent(to));
  const tok = store.get('ma_join_token');
  if (tok) p.push('token=' + encodeURIComponent(tok));
  es = new EventSource('/events' + (p.length ? '?' + p.join('&') : ''));
  es.onopen = () => setDot();
  es.onerror = () => setDot();
  es.addEventListener('utterance_translated', e => onLine(JSON.parse(e.data), true));
  es.addEventListener('translation',          e => onLine(JSON.parse(e.data), true));
  es.addEventListener('utterance',            e => { if (!to || to === 'src' || showSrc) onUtteranceFallback(JSON.parse(e.data)); });
  es.addEventListener('live',                 e => { if (!to || to === 'src' || showSrc) setSrc(JSON.parse(e.data).text); });
  es.addEventListener('paused',               e => { paused = !!(JSON.parse(e.data) || {}).paused; paintPaused(); });
  es.addEventListener('translation_off',      e => {
    const d = JSON.parse(e.data);
    if (!d.target || d.target === to){
      hasTrans = false;
      setStatusText(T('cap_trans_off'));
    }
  });
  es.addEventListener('tts_ready',            e => dub.onReady(JSON.parse(e.data)));
  es.addEventListener('final',                () => { setStatusText(T('cap_ended')); });
}

function onLine(d, translated){
  if (!d || !d.text) return;
  if (translated && to && to !== 'src' && d.target && d.target !== to) return;
  hasTrans = true;
  lines.push({ text: d.text, speaker: d.speaker });
  if (lines.length > 3) lines = lines.slice(-3);
  render();
  // dubbed audio: server clips if the operator enabled dubbing, browser
  // voice as the fallback when the server has no TTS at all
  if (wantDub || store.get('ma_watch_dub') === '1'){
    if (!dub.on) dub.enableLocal(true);
    if (!dub.configured) speakTranslation(d.text, d.target || to);
  }
}

function onUtteranceFallback(u){
  if (!u || !u.text) return;
  if (to && to !== 'src' && hasTrans) return;   // translation mode: keep translation big
  lines.push({ text: u.text, speaker: u.speaker, dim: !!(to && to !== 'src') });
  if (lines.length > 3) lines = lines.slice(-3);
  render();
}

function setSrc(text){
  srcText = text || '';
  // source line: explicit (src=1), source-only mode, or the fallback strip
  // while no translation exists yet
  if (showSrc || !to || to === 'src' || !hasTrans) $('#cap-src').textContent = srcText;
}

function render(){
  const box = $('#cap-lines');
  box.replaceChildren();
  const cls = ['cur', 'prev1', 'prev2'];
  for (let i = 0; i < lines.length; i++){
    const ln = lines[lines.length - 1 - i];
    const div = document.createElement('div');
    div.className = 'cap-line ' + (cls[i] || 'prev2');
    let who = '';
    if (ln.speaker !== undefined && ln.speaker !== null && ln.speaker >= 0 && cls[i] === 'cur')
      who = `<span class="spk" style="color:${colorFor(ln.speaker)}">${escapeHtml(T('speaker_short', {n: ln.speaker + 1}))}</span>`;
    div.innerHTML = who + escapeHtml(ln.text);
    box.appendChild(div);
  }
}

function paintPaused(){
  $('#cap-paused').style.display = paused ? '' : 'none';
  setDot();
}

function setDot(){
  const dot = $('#cap-dot');
  dot.className = 'cap-dot' + (serverStatus === 'live' ? (paused ? ' paused' : ' on') :
                   serverStatus === 'error' ? ' off' : '');
}
function setStatusText(t){ $('#cap-phase').textContent = t; }

async function pollState(){
  try {
    const s = await (await fetch('/api/state')).json();
    serverStatus = s.status; paused = !!s.paused;
    setDot(); paintPaused();
    if (s.status === 'live') setStatusText(hasTrans ? T('cap_live') : T('cap_waiting'));
    else if (s.status === 'loading') setStatusText(T('cap_starting'));
    else if (s.status === 'done') setStatusText(T('cap_ended'));
    else if (s.status === 'error') setStatusText(T('cap_error'));
    else if (s.status === 'idle') setStatusText(T('cap_idle'));
  } catch(e){
    serverStatus = 'error';
    setStatusText(T('cap_offline'));   // server gone: big dim warning
    setDot();
  }
}

// ---------- keep the projector awake ----------
let wakeLock = null;
async function keepAwake(){
  try {
    if ('wakeLock' in navigator && document.visibilityState === 'visible')
      wakeLock = await navigator.wakeLock.request('screen');
  } catch(e){ /* not critical */ }
}
document.addEventListener('visibilitychange', keepAwake);

// ---------- boot ----------
async function boot(){
  await adoptTokenFromUrl();
  I18N.applyI18n();
  await dub.load();
  if (!to && q.get('join') !== '1') to = store.get('ma_watch_to');
  if (!to || q.get('join') === '1'){
    await showPicker();
  } else {
    showScreen();
    keepAwake();
  }
  // any tap lets dubbed audio start (browser autoplay policy)
  window.addEventListener('pointerdown', () => { if (wantDub || store.get('ma_watch_dub')==='1') dub.enableLocal(true); }, { once:true });
  // ?lang= deep links strip the query (i18n) — restore our own params silently
  if (to && location.search.indexOf('to=') < 0)
    history.replaceState(null, '', location.pathname + '?to=' + encodeURIComponent(to) + (showSrc ? '&src=1' : ''));
}
boot();

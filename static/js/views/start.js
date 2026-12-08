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
/* Start page: render the scenario cards from /api/scenarios and offer to
 * resume a session that is already running. */
import { escapeHtml } from '../core/util.js';

const $ = s => document.querySelector(s);
const T = (k, v) => I18N.T(k, v);

// localized label/hint for the built-ins; user scenarios ride their own text
function label(sc){
  const t = T('scn_' + sc.id);
  return t === 'scn_' + sc.id ? sc.label_en : t;
}
function hint(sc){
  const t = T('scn_' + sc.id + '_hint');
  return t === 'scn_' + sc.id + '_hint' ? sc.hint_en : t;
}

async function boot(){
  I18N.applyI18n();
  let scen = [];
  try {
    const d = await (await fetch('/api/scenarios')).json();
    scen = d.scenarios || [];
  } catch(e){}
  const grid = $('#grid');
  grid.replaceChildren();
  for (const sc of scen){
    const a = document.createElement('a');
    a.className = 'scard';
    a.href = '/?scenario=' + encodeURIComponent(sc.id);
    a.innerHTML = `<div class="ico">${escapeHtml(sc.icon)}</div><h2>${escapeHtml(label(sc))}</h2><p>${escapeHtml(hint(sc))}</p>`;
    grid.appendChild(a);
  }
  // a session already running on this server? offer to jump back into it
  try {
    const s = await (await fetch('/api/state')).json();
    if (['live', 'loading', 'finalizing'].includes(s.status)){
      $('#resume').style.display = '';
      $('#resume-txt').textContent = T('start_running');
    }
    if (s.models) $('#models').textContent = `${s.models.asr} + ${s.models.summary}`;
  } catch(e){}
}
boot();

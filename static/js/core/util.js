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
/* Small shared helpers: escaping, timestamps, speaker colors, prefs. */

export function escapeHtml(t){ return String(t ?? '').replace(/[<>"&]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }

// safe inline-JS string escaping (values are user-typed session names)
export function jsq(s){ return String(s).replace(/\\/g,'\\\\').replace(/'/g,"\\'").replace(/"/g,'&quot;').replace(/\n/g,'\\n'); }

export function fmt(sec){ const h=Math.floor(sec/3600), m=Math.floor(sec%3600/60), s=sec%60;
  return `${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${s.toFixed(2).padStart(5,'0')}`; }

export function fmtDur(s){ if(!s) return ''; const h=Math.floor(s/3600), m=Math.floor(s%3600/60);
  return (h?h+'h ':'')+m+'m '+(Math.round(s%60))+'s'; }

export const COLORS = ['#5b8cff','#ff7a5c','#3ddc84','#e8c15a','#c792ea','#f07dc4'];
export function colorFor(k){ return COLORS[Math.max(0,k|0) % COLORS.length]; }

// localStorage that never throws (private mode, quota, sandboxed frames)
export const store = {
  get(k){ try { return localStorage.getItem(k); } catch(e){ return null; } },
  set(k, v){ try { localStorage.setItem(k, v); } catch(e){} },
  json(k, dflt){ try { return JSON.parse(localStorage.getItem(k)) ?? dflt; } catch(e){ return dflt; } },
  setJson(k, v){ try { localStorage.setItem(k, JSON.stringify(v)); } catch(e){} } },
};

// token from a shared link (?token=…): exchanged for a cookie via /login once,
// afterwards every fetch/EventSource is authenticated without any URL param
export async function adoptTokenFromUrl(){
  const tok = new URLSearchParams(location.search).get('token');
  if (!tok) return;
  try { await fetch('/login', {method:'POST', headers:{'Content-Type':'application/json'},
                               body: JSON.stringify({token: tok})}); } catch(e){}
}

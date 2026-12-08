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
/* Dubbing playback: the server synthesizes clips for the languages it was
 * told to dub (POST /api/tts); each CLIENT decides whether to play them.
 * `onlyLang` pins a device to one language (phone join view). */

export class DubPlayer {
  constructor({ onlyLang = null } = {}){
    this.onlyLang = onlyLang;
    this.configured = false;   // server has a TTS backend at all
    this.on = false;           // this device wants dubbed voice
    this.q = []; this.playing = false;
    this.heard = new Set();    // SSE replay on reconnect: no double play
  }

  async load(){
    try {
      const d = await (await fetch('/api/tts')).json();
      this.configured = !!d.backend || (d.configured && d.configured !== 'off');
    } catch(e){}
  }

  enableLocal(on){ this.on = !!on; if (!on) this.stop(); }

  // ask the SERVER to synthesize one language's clips (needs an active
  // translation target for it); resolves to whether dubbing is running
  async requestServer(on, target){
    if (!this.configured) return false;
    try {
      const r = await fetch('/api/tts', {method:'POST',
        headers:{'Content-Type':'application/json'},
        body: JSON.stringify({enabled: !!on, ...(target ? {target} : {})})});
      return r.ok;
    } catch(e){ return false; }
  }

  onReady(d){
    if (!d || !d.url || !this.on) return;
    if (this.onlyLang && d.target && d.target !== this.onlyLang) return;
    if (this.heard.has(d.url)) return;
    if (this.heard.size > 2000) this.heard.clear();
    this.heard.add(d.url);
    this.q.push(d.url);
    this.pump();
  }

  pump(){
    if (this.playing || !this.q.length) return;
    this.playing = true;
    const a = new Audio(this.q.shift());
    a.onended = a.onerror = () => { this.playing = false; this.pump(); };
    a.play().catch(() => { this.playing = false; this.q.length = 0; });
  }

  stop(){ this.q.length = 0; this.playing = false; }
}

/* Browser speechSynthesis fallback (fully local, used when the server has
 * no TTS backend): speak each translated sentence in its own language. */
export function speakTranslation(text, target){
  if (!('speechSynthesis' in window)) return;
  const lang = target === 'zh-TW' ? 'zh-TW' : (target === 'zh' ? 'zh-CN' : target);
  const u = new SpeechSynthesisUtterance(text);
  u.lang = lang;
  const v = speechSynthesis.getVoices().find(v => v.lang &&
    v.lang.toLowerCase().startsWith(lang.toLowerCase().slice(0,2)));
  if (v) u.voice = v;
  speechSynthesis.speak(u);
}

export function stopSpeech(){ if ('speechSynthesis' in window) speechSynthesis.cancel(); }

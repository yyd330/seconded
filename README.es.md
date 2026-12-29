[English](README.md) · [简体中文](README.zh-CN.md) · [繁體中文](README.zh-TW.md) · **Español**


<div align="center">

# Seconded

**Cada decisión, respaldada.**
Un asistente de reuniones web totalmente local: subtítulos en vivo, transcripción con hablantes y resumen IA — sin ninguna nube en el pipeline.

[![Tests](https://github.com/yyd330/seconded/actions/workflows/tests.yml/badge.svg)](https://github.com/yyd330/seconded/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/yyd330/seconded)](https://github.com/yyd330/seconded/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.10%20%E2%80%93%203.13-blue)
![Platform](https://img.shields.io/badge/platform-macOS%20·%20Linux%20·%20Windows-lightgrey)

<sub>Esta traducción puede ir por detrás del inglés; la referencia es el [English](README.md).</sub>

![Seconded — grabar en directo o subir una grabación](docs/screenshot-main-es.png)

</div>

Captura audio desde cualquier dispositivo en el navegador (o sube una grabación),
mira **subtítulos en vivo** en una página web y recibe una **transcripción con
hablantes + resumen IA** en el idioma de la reunión. El ASR se ejecuta en tu máquina
(CPU, o la GPU de Apple Silicon cuando existe) y el resumen lo genera tu propio LLM
local — cualquier API compatible con OpenAI, o una que Seconded levanta por ti.

| | |
|:--|:--|
| 🎙 **Subtítulos en vivo** | transcripción real, no una vista previa: parciales en streaming + canal de confirmación Whisper |
| 🌐 **Traducción + voz doblada** | 19 idiomas destino, traducidos y vocalizados frase a frase en el mismo LLM local |
| 👥 **Separación de hablantes** | VAD silero + embeddings ECAPA-TDNN, número de hablantes estimado automáticamente |
| 🧾 **7 plantillas de resumen** | decisiones, responsables y acciones; regenera con otra plantilla en cualquier momento |
| 🔒 **Local por diseño** | sin llamadas a la nube; audio, transcripciones y resúmenes nunca salen de la máquina |
| 🖥 **Funciona en cualquier parte** | servidor macOS / Linux / Windows; cualquier navegador es cliente — sin instalación por dispositivo |

<div align="center">
<img src="docs/screenshot-summary-es.png" alt="Resumen renderizado con decisiones y elementos de acción" width="720">
</div>

---

**Contenido:** [Cómo funciona](#cómo-funciona) · [Inicio rápido](#inicio-rápido) · [Plataformas y navegadores](#plataformas-y-navegadores-compatibles) · [Flujo en vivo](#flujo-de-una-reunión-en-vivo) · [Banderas del servidor](#banderas-del-servidor-serverpy) · [Rendimiento](#rendimiento) · [Seguridad](#seguridad) · [Archivos](#archivos)

## Cómo funciona
- **Captura:** micrófono del navegador (`getUserMedia`) sobre HTTPS; opcionalmente *micrófono + audio del sistema* mezclados en el navegador mediante pantalla compartida (Chrome 141+). O sube cualquier archivo de audio/vídeo.
- **ASR (intercambiable):** de forma predeterminada **Qwen3-ASR 1.7B**, en la GPU de Apple Silicon (MPS) cuando está disponible y si no en CPU (~5 GB de RAM, multilingüe, marcas de tiempo por palabra con ForcedAligner) — nunca compite con una GPU dedicada. Backend alternativo: **faster-whisper** (cualquier modelo Whisper/CT2: `large-v3`, `distil-*`, repositorios cuantizados). La transcripción se ejecuta **de forma incremental durante la reunión** y los subtítulos en vivo son transcripción real (el canal de streaming confirma cada enunciado con un modelo Whisper de commit; el modo de respaldo usa bloques de ~45 s), así que tras una reunión larga solo esperas la cola restante + diariización + resumen, no toda la grabación.
- **Diariización de hablantes:** detección de actividad de voz silero + embeddings multilingües ECAPA-TDNN de SpeechBrain + agrupamiento con estimación automática del número de hablantes (no crítico; recurre a un solo hablante si falla).
- **Resumen (intercambiable):** cualquier **API local compatible con OpenAI** (LM Studio, llama.cpp, vLLM, `/v1` de Ollama, ...). Escrito en el idioma dominante de la reunión (más de 20 idiomas; ver *Idiomas* más abajo).
- **Traducción en directo (opcional):** pulsa **🌐 Iniciar traducción** durante una sesión en directo y cada bloque transcrito se traduce al idioma que *tú* elijas (19 idiomas; el idioma hablado se detecta solo o se fija a mano) usando el mismo LLM local — sin nube. Cada participante traduce en su propio dispositivo; el conmutador opcional **voz** lee las traducciones en alto con la síntesis de voz sin conexión del navegador. Las reuniones terminadas también pueden traducirse completas desde su vista de sesión.

## Plataformas y navegadores compatibles
| | Captura de micrófono | Audio del sistema (sonido de la reunión) | Subida de archivos |
|---|---|---|---|
| **macOS + Chrome 141+** | ✅ HTTPS | ✅ pantalla compartida con "compartir audio de pestaña/ordenador" | ✅ cualquier navegador |
| **Windows + Chrome/Edge** | ✅ HTTPS | ✅ pantalla completa (marca "compartir audio") | ✅ cualquier navegador |
| **Safari / Firefox (cualquier SO)** | ✅ HTTPS | ❌ no lo admite el navegador — usa el truco de BlackHole o sube archivos | ✅ cualquier navegador |
| **iPhone / iPad (Safari)** | ✅ HTTPS | ❌ — graba con Notas de voz y sube desde el teléfono | ✅ cualquier navegador |
| **Android** | ✅ Chrome/Firefox sobre HTTPS | ❌ — igual: grabar + subir | ✅ cualquier navegador |

Notas:
- Los navegadores solo permiten capturar el micrófono en un *contexto seguro* (HTTPS o `localhost`), así que el servidor sirve **HTTP sin más por defecto**: en la máquina donde corre, `http://localhost:8765` ya tiene micrófono. Para el micrófono en **otros** dispositivos, elige: ① **HTTPS** — dilo en el asistente o pasa `--https-port 8766`; el certificado se crea solo (mkcert u openssl si existen; si no, uno autofirmado puro en Python — Windows no instala nada) y un fallo HTTPS simplemente deja el servidor en HTTP. ② **Sin certificados** — en el cliente añade `http://<ip-del-servidor>:8765` a `chrome://flags/#unsafely-treat-insecure-origin-as-secure` y relanza el navegador (solo en LANs de confianza). Instala una vez desde `/rootca` el certificado que ofrece el servidor para borrar el aviso del navegador en cada dispositivo.
- "Audio del sistema" significa capturar lo que *oyes* en Zoom/Meet/etc. para que ambos lados de la conversación queden en una sola grabación. Solo Chrome reciente (141+) puede hacerlo en Mac; Safari y Firefox no pueden en ninguna plataforma.

## Archivos
- `cli.py` — el comando `seconded`: configuración guiada el primer arranque, perfiles (`~/.config/seconded/profiles/`), launch/stop/status, `doctor` (solo librería estándar, diagnostica incluso una instalación rota)
- `server.py` — servidor Flask: subtítulos SSE en vivo, ingesta de audio, subida de archivos (extracción de audio con ffmpeg), pipeline final, orquestación de traducción + doblaje en vivo, descargas por sesión (md/pdf/vtt/wav)
- `asr_engine.py` — backends ASR intercambiables: `qwen` (Qwen3-ASR + ForcedAligner) y `faster-whisper` (cualquier modelo Whisper/CT2), misma API, elegidos por variable de entorno o bandera
- `diarize.py` — diariización de hablantes (embeddings ECAPA-TDNN + agrupamiento sklearn; `--diar-backend resemblyzer` para una alternativa ligera centrada en inglés) + los extractores de voz por enunciado que comparte el canal en vivo
- `live.py` — pipeline en vivo por streaming: microsegmentación por energía (VAD), canal a dos velocidades (híbrido = parciales en streaming + confirmaciones Whisper), centroides de hablantes en línea, registro de enunciados
- `summarize.py` — generador de resúmenes para cualquier backend compatible con OpenAI: 7 plantillas visibles (+1 alias oculto heredado), detección de idioma y reglas de idioma de salida
- `report.py` — renderizado Markdown/PDF de transcripción + resumen (fuentes seguras para CJK)
- `tiers.py` — registro de paquetes de modelos por nivel de hardware + autodetección; también genera `NOTICES.md` (licencias de modelos)
- `translator.py` — traductor residente por streaming: contexto deslizante, decodificación en streaming, división por frases; opcionalmente levanta un `llama-server` para un GGUF en el espacio LLM
- `llm_setup.py` — el espacio LLM nunca queda fuera: adopta un servidor local en marcha o, si no hay ninguno, instala llama.cpp (release de GitHub, verificado con sha256) + el GGUF del nivel y ejecuta un `llama-server` residente (`--llm-install`, `SECONDED_LLM_INSTALL`)
- `tts.py` — backends TTS del servidor: voces offline sherpa-onnx, cualquier endpoint `/v1/audio/speech` compatible con OpenAI, tonos de prueba deterministas
- `voices.py` — perfiles de voz preinscritos + registros de consentimiento: clips de inscripción, coincidencia de embeddings, selección de voz de doblaje
- `static/index.html` — la interfaz web (tema oscuro): subtítulos en vivo, controles de captura, subidas, historial de sesiones, descargas
- `static/i18n.js` — traducciones de la interfaz (English / 简体中文 / 繁體中文 / Español)
- `tests/` — pruebas unitarias (sin modelos): `test_summarize.py`, `test_auth.py`, `test_session.py`, `test_live.py`, `test_translator.py`, `test_voices.py`, `test_tiers.py`, `test_llm_setup.py`, `test_asr_join.py`, `test_translate.py`, `test_report.py`, `test_cli.py`; `test_smoke.py` contra un servidor en marcha

## Inicio rápido
```bash
./seconded            # primera vez: crea el venv, instala dependencias y guía la
                      # configuración (detecta hardware, busca tu LLM local —si no hay
                      # ninguno ofrece instalar llama.cpp + un modelo para tu hardware—, puertos)
                      # Windows: .\seconded.ps1
# Después: seconded launch (-d en segundo plano) · status · stop · doctor · --reconfigure
```

El primer arranque descarga el paquete de modelos del nivel elegido desde Hugging Face — una sola vez, entre ~4 GB (minimum) y 16 GB+ (best), con progreso por archivo en la consola y en la línea de estado de la interfaz. Si la descarga se atasca en un equipo con conexión, `seconded doctor` dice por qué (proxy / espejo `HF_ENDPOINT`): [solución de problemas](docs/TROUBLESHOOTING.md#setup--startup).
Manual:
```bash
./setup.sh                        # venv + dependencias (primera ejecución: los modelos se descargan bajo demanda)
source .venv/bin/activate

# Prueba con un archivo de audio local (pipeline completo: pase final → diariización → resumen):
python server.py --file samples/sample_meeting_mixed.wav
# Los resultados se guardan en ~/.local/share/seconded/meetings/<marca-de-tiempo>/  (anulable con MEETINGS_OUTPUT_DIR)
#   transcript.txt  transcript.vtt  summary.md  audio.wav  meta.json

# Modo en vivo (lo que ejecuta el servicio systemd):
python server.py --https-port 8766
```
Requiere `ffmpeg` en el PATH para subir vídeo/audio (`.mkv`, `.mov`, `.mp3`, ...).

## Servicio permanente (systemd, opcional)
Ejecuta `seconded.service` como servicio de usuario de systemd para mantener el servidor siempre disponible en tu red local (plantilla con pasos de instalación al inicio del archivo):
```bash
systemctl --user status seconded     # estado
journalctl --user -u seconded -f     # registros
systemctl --user restart seconded    # tras cambiar el código
```
Activa el linger (`loginctl enable-linger $USER`) para que arranque con el sistema y se reinicie solo tras un fallo.

**macOS (launchd):** `com.seconded.server.plist` es el equivalente — sustituye `/PATH/TO/seconded`, cópialo a `~/Library/LaunchAgents/` y ejecuta `launchctl bootstrap gui/$HOME ~/Library/LaunchAgents/com.seconded.server.plist` (arranca al iniciar sesión, se relanza tras un fallo). `seconded stop` desmonta el agente y detiene el servidor en un paso.

## Flujo de una reunión en vivo
Abre **http://\<ip-del-servidor\>:8765/** en un navegador — Mac, teléfono o portátil (o la URL `https://…:8766/` si activaste HTTPS; el micrófono en un dispositivo que no sea *localhost* lo necesita).

### Una vez por dispositivo: elimina el aviso de "riesgo de seguridad" (solo con HTTPS activado)
El servidor crea su certificado solo: con mkcert instalado lo firma una CA local; si no, es autofirmado. `/rootca` sirve el que toca instalar; instálalo una vez y el navegador ya no mostrará avisos:
1. Abre `https://<ip>:8766/rootca` en el mismo navegador — descarga `seconded-rootCA.pem`.
2. Añádela a tu almacén de confianza:
   - **macOS:** doble clic → Acceso a llaveros → *Confiar* → *Confiar siempre*.
   - **Windows:** Certificados → *Entidades de certificación raíz de confianza* → Importar.
   - **Android/iOS:** instala el certificado y actívalo (Ajustes → Seguridad).
3. Recarga `https://<ip>:8766/` — el aviso desaparece.

(O simplemente acepta la advertencia de certificado autofirmado una vez por dispositivo; la captura de micrófono funciona igualmente.)

### Opciones de captura
- **🎙 Micrófono** — solo tu micrófono (micrófono de sala / teléfono). Un banner ofrece "**Permitir micrófono**" de entrada (los navegadores nunca conceden acceso automático); el medidor 🎚 confirma el nivel en vivo.
- **🎙+🔊 Micro y reunión** — captura *ambas* cosas, tu voz y el sonido de la reunión, en una sola grabación: elige Pantalla completa (marca *"compartir audio del ordenador/pestaña"*) o selecciona directamente la pestaña de Zoom. Mezclado en una sola señal — ambos lados de la conversación, sin configuración extra.
- **＋ Añadir audio de reunión** — añade audio del sistema/pestaña a una sesión de solo micrófono ya iniciada, en plena reunión.

### Solución para Safari/Firefox: BlackHole (macOS)
Si tu navegador no puede compartir audio del sistema, enruta micrófono + sonido del sistema a través de dispositivos virtuales de macOS para que una sola entrada ya contenga ambos — entonces basta con **🎙 Micrófono**:
1. Instala [BlackHole](https://github.com/ExistentialAudio/BlackHole): `brew install --cask blackhole-2ch`.
2. En **Configuración de Audio MIDI**: crea un *Dispositivo de salida múltiple* (Salida integrada + BlackHole 2ch) y ponlo como salida del sistema; luego un *Dispositivo agregado* con tu entrada de micrófono + la entrada BlackHole 2ch.
3. Elige el dispositivo agregado en el desplegable de micrófonos de la interfaz web y empieza con **🎙 Micrófono**.

> Mientras el dispositivo de salida múltiple esté activo te oirás por los altavoces (normal); usa auriculares si hay realimentación. Alternativa más simple: grabar aparte y subir después.

### Durante la reunión
1. Opcional: pon nombre a la sesión; elige tu dispositivo de entrada.
2. Empieza con uno de los botones de captura anteriores.
3. Al terminar, **Finalizar y resumir**: se transcribe la cola restante (la mayor parte ya se transcribió durante la reunión), diariización y luego el resumen del LLM.
4. Aparecen los botones de descarga — cada tipo de contenido (Notas / Transcripción / Resumen) en **Markdown o PDF**, además de VTT y Audio WAV.

### Idiomas
La propia interfaz web está disponible en **English, 简体中文, 繁體中文 y Español** — sigue automáticamente el idioma de tu navegador y se puede cambiar en cualquier momento con el selector 🌐 al pie de la barra lateral (la elección se recuerda por navegador).

La transcripción conserva el/los idioma(s) hablados — el backend ASR los detecta en cada pase, así que una reunión mixta inglés/chino sale con ambos en su lugar. El resumen se escribe en el idioma *dominante* del habla: se respeta el idioma detectado por el ASR cuando lo reconoce (más de 20 idiomas), con detección por sistema de escritura como respaldo. El chino cuenta con un esqueleto de secciones especialmente pulido; los demás idiomas reciben la misma estructura traducida.

## Subir una grabación
Sin captura en vivo: abre **http://\<ip-del-servidor\>:8765/** y suelta un archivo sobre la tarjeta "**Subir grabación**" (o haz clic para explorar).
Funciona con cualquier audio (`.mp3`, `.m4a`, `.wav`, `.webm`…) o vídeo (`.mkv`, `.avi`, `.mov`) — ffmpeg extrae la pista de audio y ejecuta el mismo pipeline. Flujo típico con teléfono: graba con Notas de voz durante la reunión y súbelo desde el mismo teléfono después.

## Sesiones e historial
La interfaz web mantiene una barra lateral de sesiones — el trabajo en curso arriba, todo lo completado debajo.
- Cada sesión terminada se guarda en `~/.local/share/seconded/meetings/<marca-de-tiempo>/` (configurable con `MEETINGS_OUTPUT_DIR`) con un `meta.json`, por lo que sobrevive a reinicios y puede volver a descargarse en cualquier momento.
- **Nueva sesión (descartar la actual)** abandona una sesión en curso sin el pase final; las sesiones completadas nunca se tocan.
- **Renombrar / eliminar:** cada fila del historial tiene ✎ (renombrar) y 🗑 (eliminar). Eliminar pide confirmación y borra permanentemente todos los archivos de esa sesión; la sesión activa no se puede eliminar.
- **Autonombrado:** si no escribiste un nombre de sesión, el servidor la nombra con la primera frase del resumen cuando este termina.
- **Detener y descartar:** mientras se procesa (el banner muestra *Procesando…*), aparece un botón rojo **✕ Detener y descartar** en el banner — interrumpe la ejecución en su siguiente punto de control sin guardar nada.
- Los informes (transcripción/resumen, MD o PDF) incluyen una nota al pie con los tiempos de procesamiento por etapa (transcripción / separación de hablantes / resumen) y los modelos utilizados.

## Plantillas de resumen
La tarjeta **Ajustes del resumen** elige la estructura del resumen — una por tipo de reunión:
- **Enfoque en acciones** (predeterminada) — decisiones, elementos de acción con responsables, bloqueos.
- **Resumen ejecutivo** — TL;DR para dirección: resultado, logros, riesgos, decisiones pendientes.
- **Acta detallada** — registro completo: temas, decisiones con justificación, temas aparcados.
- **Grupo de discusión** — club de lectura / grupo de estudio / mesa redonda: material, puntos clave, preguntas planteadas y cómo se resolvieron, contribuciones, conclusiones, seguimiento.
- **Conferencia / seminario web / charla** — principalmente un solo ponente: esquema de puntos clave, ejemplos, preguntas y respuestas, recursos mencionados.
- **Entrevista** — candidato / invitado / investigación de usuarios: temas y respuestas en los propios términos del entrevistado, citas destacadas, observaciones, seguimiento.
- **Retrospectiva / revisión** — qué funcionó, qué no, causas raíz, acciones de mejora vinculadas a los problemas que resuelven.

Puedes elegir la longitud del resumen (corta, media o larga) y el **idioma del resumen** (autodetección por defecto — el idioma de la reunión; o forzar English, 中文, 日本語…); cada sesión recuerda qué plantilla, longitud e idioma generaron su resumen.

Pulsa **↻ Regenerar resumen** en cualquier sesión terminada (actual o del historial) para volver a generarlo con otra plantilla — sin volver a transcribir.

## Banderas del servidor (`server.py`)
| Bandera | Comportamiento | Cuándo usarla |
|---|---|---|
| *(predeterminado)* | subtítulos en vivo + transcripción incremental durante la reunión | uso normal — la espera más corta después de la reunión |
| `--no-incremental` | sin trabajo durante la reunión; transcribe todo al terminar | CPU limitada durante la reunión |
| `--no-live` | sin subtítulos en vivo ni trabajo incremental; solo el pase final al terminar | ahorra toda la CPU durante la reunión |
| `--file X.wav` | ejecuta el pipeline sobre un archivo local y sale | pruebas |
| `--port N` | puerto HTTP | predeterminado: `8765` |
| `--https-port N` | sirve también HTTPS en N — **apagado por defecto**; solo lo piden los micrófonos de *otros* dispositivos (certificado automático; un fallo HTTPS sigue en HTTP) | p. ej. `8766`; registra la URL LAN |
| `--asr-backend qwen\|faster-whisper` | elige el backend ASR | predeterminado: `qwen` |
| `--asr-model ID` | id de repo HF o directorio local para el backend elegido | p. ej. `deepdml/faster-whisper-large-v3-turbo-ct2` |
| `--asr-aligner ID\|none` | backend qwen: alineador forzado para marcas de tiempo por palabra | `none` = sin marcas por palabra |
| `--asr-device cpu\|cuda\|mps` | dispositivo de ejecución ASR | predeterminado: `auto` — GPU de Apple Silicon (MPS) cuando existe, si no CPU |
| `--summary-url URL` | URL de chat-completions compatible con OpenAI | p. ej. `http://localhost:1234/v1/chat/completions` |
| `--summary-model NOMBRE` | nombre de modelo que espera el backend de resúmenes | cualquier modelo cargado |
| `--tier off\|auto\|minimum\|balanced\|best` | aplica el paquete de modelos de un nivel (ver *Niveles de modelos*) | predeterminado: `off` (modelos por bandera) |
| `--live-backend off\|auto\|hybrid\|sherpa\|whisper-live\|fake\|qwen\|faster-whisper` | canal de transcripción en vivo | predeterminado: `auto` = el mejor canal posible (`hybrid` → `whisper-live` → `sherpa`) |
| `--live-model DIR\|REPO` | modelo de streaming (parciales) para el canal en vivo | predeterminado: zipformer streaming zh-en |
| `--live-commit-model ID` | modelo faster-whisper que produce el texto **confirmado** del canal en vivo (lo que consume traducción/doblaje) | predeterminado: `Systran/faster-whisper-small`; los niveles lo escalan (base / small / large-v3-turbo) |
| `--tts-backend off\|auto\|sherpa\|http\|fake` | voz doblada en el servidor para las traducciones | predeterminado: `auto` = voz Kokoro zh+en (descarga única al primer uso) |
| `--tts-model DIR` / `--tts-url URL` | directorio sherpa / endpoint de voz compatible con OpenAI | según el backend elegido |
| `--llm-url URL` + `--llm-model NOMBRE` | espacio de traducción en su propio servidor compatible con OpenAI | usa el backend de resúmenes por defecto |
| `--llm-launch GGUF [--llm-port N]` | levanta un llama-server residente para el espacio de traducción | binario `llama-server` requerido (en PATH o autoinstalado) |
| `--llm-install auto\|off` | el espacio LLM nunca queda fuera: sin nada configurado y sin servidor local, adopta uno o instala llama.cpp + el GGUF del nivel | predeterminado: `auto`; `off` = exige tu propio endpoint |
| `--auth-token TOKEN` | exige este token en cada petición (ver *Seguridad*) | sin valor = sin autenticación (predeterminado) |
| `--diar-backend ecapa\|resemblyzer` | backend de embeddings de hablantes | predeterminado: `ecapa` (multilingüe; resemblyzer requiere instalación manual con git) |

Variables de entorno equivalentes (mismos valores predeterminados): `ASR_BACKEND`, `ASR_MODEL`, `ASR_ALIGNER`, `ASR_DEVICE`, `SUMMARY_API_URL`, `SUMMARY_MODEL`, `SUMMARY_TIMEOUT`, `SUMMARY_LOAD_WAIT`, `SUMMARY_RETRIES`, `SUMMARIZE_TIMEOUT`, `SUMMARIZE_MAX_TOKENS`, `SUMMARIZE_MAX_CHARS`, `SECONDED_TOKEN`, `SECONDED_TIER`, `SECONDED_LIVE_BACKEND`, `LIVE_ASR_MODEL`, `LIVE_COMMIT_MODEL`, `LIVE_ASR_LANGUAGE`, `SECONDED_TTS_BACKEND`, `SECONDED_TTS_MODEL`, `SECONDED_TTS_URL`, `SECONDED_TTS_VOICE`, `SECONDED_LLM_URL`, `SECONDED_LLM_MODEL`, `LLM_MODEL_PATH`, `LLM_PORT`, `SECONDED_LLM_INSTALL`, `TRANSLATE_TIMEOUT`, `TRANSLATE_MAX_TOKENS`, `TRANSLATE_MAX_CONCURRENCY`, `SECONDED_VOICES_DIR`, `SECONDED_VOICE_MATCH`, `DIAR_BACKEND`, `MEETINGS_OUTPUT_DIR`, `SECONDED_LLM_CTX`, `SECONDED_CACHE_DIR`.
(`LM_STUDIO_URL` / `LM_STUDIO_MODEL` / `LM_STUDIO_TIMEOUT` / `LM_STUDIO_BIN` siguen funcionando como alias heredados.)

### Elección de modelos — ejemplos
```bash
# Predeterminado: Qwen3-ASR 1.7B (dispositivo auto: GPU Apple Silicon / CPU) + LLM local en el puerto 8080
python server.py

# Whisper large-v3 vía faster-whisper, resumen con el 14B de LM Studio
python server.py --asr-backend faster-whisper --asr-model large-v3 \
    --summary-url http://localhost:1234/v1/chat/completions \
    --summary-model qwen3-14b

# Whisper cuantizado pequeño para una CPU modesta, sin marcas de tiempo
python server.py --asr-backend faster-whisper \
    --asr-model deepdml/faster-whisper-large-v3-turbo-ct2
```
Backends de resumen: apunta `--summary-url` a **cualquier** servidor compatible con OpenAI — LM Studio (`:1234`), llama.cpp server, vLLM, Ollama (`/v1`), etc. Cuando apunta a LM Studio (puerto 1234) el modelo fijado se carga automáticamente con `lms`; los demás backends deben tener el modelo ya residente (se lanza un error claro si no). Los modelos de razonamiento están soportados: se usa `reasoning_content` cuando `content` viene vacío. **Y sin nada configurado no se omite nada:** el servidor descubre y adopta cualquier LM Studio / Ollama / llama-server local en ejecución; si no encuentra nada, la primera vez instala llama.cpp + el GGUF del nivel de hardware (descarga única; `--llm-install off` lo desactiva) y mantiene un `llama-server` residente para el resumen y la traducción en vivo.

### Niveles de modelos

Tres paquetes de modelos escalados al hardware — ⚡ Minimum (~4 GB), ⚖️ Balanced (~7 GB, recomendado), 👑 Best (16 GB+/GPU) — registrados en `tiers.py` con su contabilidad de licencias (`NOTICES.md`, se regenera con `python tiers.py`). El arranque sondea RAM/GPU/núcleos y registra el nivel sugerido; `GET /api/tiers` sirve el registro completo.

```bash
python server.py --tier auto        # aplica el paquete detectado para esta máquina
python server.py --tier balanced    # o fija uno explícito (env SECONDED_TIER)
```

Los espacios que un nivel aplica: el ASR poselección (`Qwen3-ASR-0.6B` en Balanced, `1.7B` en Best), el **modelo de confirmación** del canal en vivo (whisper base / small / large-v3-turbo) y el **espacio LLM**: sin endpoint configurado ni descubierto, se autoinstalan el GGUF del nivel (`Qwen3.5-2B/4B/9B` Q4_K_M, Apache-2.0) y un runtime llama.cpp bajo MIT, y queda un `llama-server` residente al servicio del resumen y la traducción (progreso en `GET /api/state → models.llm_setup`; `--llm-install off` lo desactiva). Un `--asr-model` / `ASR_MODEL` o `--live-backend` explícito siempre gana.

### Modo en tiempo real — activado por defecto

Con los dos paquetes opcionales instalados (`sherpa-onnx` + `faster-whisper`), una reunión en vivo corre **en tiempo real de extremo a extremo** sin banderas. El canal a dos velocidades: un zipformer en streaming pinta **parciales** mientras se habla y un modelo Whisper multilingüe de confirmación (escalado por nivel, sobre MPS en Apple Silicon) **confirma** cada frase ~0,5–1 s después — solo el texto confirmado llega a subtítulos, traducción y doblaje (medido: **≈0,9 s** en Balanced; primera frase traducida + primer audio ≈2,5–3,5 s). Cadena de degradación: `hybrid` → `whisper-live` → `sherpa` → el clásico canal de bloques de ~45 s. Política de idioma: los clips largos dejan detectar el idioma a Whisper, los cortos reutilizan la última detección fiable, `LIVE_ASR_LANGUAGE` lo fija; fuera de zh+en los parciales se ocultan y solo se ven confirmaciones reales. `curl localhost:8765/api/live` muestra el canal y la latencia actuales.

### Voz doblada + perfiles de voz (consentimiento)

Las frases traducidas se **sintetizan en el servidor** por defecto (voz Kokoro int8 zh+en, descarga única) y llegan como clips WAV a quien pulse 🔊; la voz del navegador es la alternativa. **Regla estricta: el doblaje nunca clona una voz sobre la marcha** — solo perfiles *preinscritos con consentimiento explícito* (`voices.py`) pueden vincularse a un hablante; el resto usa la voz estándar. Los registros de consentimiento conviven con los embeddings en `~/.local/share/seconded/voices/`, nunca salen de la máquina.

(El detalle completo del canal en vivo a dos velocidades, el presupuesto de latencia y la API de perfiles de voz está en [English](README.md).)

## Rendimiento

Medido con los modelos predeterminados; dispositivo ASR `auto` (GPU de Apple Silicon donde existe, si no CPU).

| Paso | Velocidad |
|---|---|
| Transcripción (Qwen3-ASR 1.7B + alineador) | ~1,1× tiempo real en un CPU de 12 núcleos, **~5–6× tiempo real en la GPU de Apple Silicon (MPS, predeterminada allí)** — y se ejecuta **durante** la reunión en bloques de 45 s, así que después solo esperas la cola sin procesar |
| Diariización | ~1 s por minuto de audio |
| Resumen (modelo local clase 30B IQ4 en GPU) | ~10–30 s para una reunión típica; escala con la longitud |

Una reunión de 84 minutos necesitaba antes ~95 min de transcripción posterior; con la transcripción incremental, la misma reunión termina segundos después de que se transcribe el último bloque (más diariización y resumen). El audio largo se divide automáticamente en trozos de ≤45 s — Qwen3-ASR se degrada silenciosamente por encima de ~70 s por llamada, así que el backend qwen siempre divide la entrada larga en fronteras de baja energía y vuelve a unir las marcas de tiempo al tiempo global. faster-whisper gestiona audio largo de forma nativa (filtrado VAD, sin divisiones).

## Limitaciones conocidas
- Si las marcas de tiempo solo cubren parte de un bloque, la transcripción final conserva todo su texto con un único intervalo de tiempo. Los demás bloques conservan sus marcas de tiempo.
- Los subtítulos en vivo **son** transcripción real, nunca una vista previa: en el canal de bloqueo cada bloque se transcribe una vez y el pase final lo reutiliza; en el canal de streaming los confirma el modelo de commit (Whisper real, dimensionado por nivel) y los reemplaza el pase preciso posterior a la reunión.
- La calidad de la diariización depende de la separación del audio; el habla superpuesta puede etiquetarse mal. Las reuniones de un solo hablante son trivialmente correctas.
- El generador de resúmenes habla con el backend en `SUMMARY_API_URL` (ver *Elección de modelos* arriba); sin nada configurado se autoconfigura (adopta un servidor local o instala una vez llama.cpp + el GGUF del nivel) salvo `--llm-install off`.
- Los modelos se almacenan en caché en `~/.cache/huggingface/` tras la primera descarga; las piezas del LLM autoinstalado viven en `~/.cache/seconded/models/llm/` (GGUF) y `~/.cache/seconded/llama/` (runtime). La interceptación TLS corporativa («self-signed certificate in certificate chain») se confía automáticamente en el almacén de certificados del sistema; un `SSL_CERT_FILE` explícito siempre tiene prioridad.

## Seguridad

> [!IMPORTANT]
> Seconded funciona **sin autenticación de forma predeterminada** — en tu propia red local de confianza eso es justo lo deseado: abre la página y graba. Si otros pueden acceder a tu red, activa un token de acceso compartido antes de exponerlo.

```bash
python server.py --auth-token "$(openssl rand -hex 16)"   # o: export SECONDED_TOKEN=***
```

Con un token definido, cada petición lo necesita: los navegadores ven una página de inicio de sesión con estilo (la cookie dura 30 días); los scripts pueden pasar `X-Seconded-Token: ***`, `Authorization: Bearer *** o `?token=*** (para SSE). Los tokens incorrectos devuelven 401; las comparaciones son de tiempo constante. Para systemd, añade `Environment=SECONDED_TOKEN=...` a la unidad del servicio.

> [!WARNING]
> El servidor escucha en `0.0.0.0` (necesario para otros dispositivos de tu red local). Incluso con token, prefiere un túnel (WireGuard, Tailscale) antes que reenviar puertos a internet. La CA raíz autofirmada se genera por instalación y nunca sale de tu máquina.

## Ayuda y documentación
[Solución de problemas (en inglés)](docs/TROUBLESHOOTING.md) · [Contribuir (en inglés)](.github/CONTRIBUTING.md) ·
[Novedades (en inglés)](CHANGELOG.md) · [Política de seguridad](SECURITY.md) ·
[Reportar un error](https://github.com/yyd330/seconded/issues/new?template=bug_report.yml)

## Licencia
Seconded se licencia bajo la **Licencia MIT** (ver [LICENSE](LICENSE)). Eres libre de usar, copiar, modificar, fusionar, publicar, distribuir, sublicenciar y/o vender copias del Software — incluido el uso comercial — siempre que se mantengan incluidos el aviso de copyright original y este aviso de permiso. Los archivos `samples/*.wav` incluidos son audio sintético (síntesis de voz) generado para este repositorio y se distribuyen bajo los mismos términos.

[English](README.md) · [简体中文](README.zh-CN.md) · **繁體中文** · [Español](README.es.md)


<div align="center">

# Seconded

**每個決定，都有人附議。**
完全本地化的網頁版會議助理：即時字幕、依說話者區分的轉錄文字與 AI 摘要 — 全程沒有任何雲端服務。

[![Tests](https://github.com/yyd330/seconded/actions/workflows/tests.yml/badge.svg)](https://github.com/yyd330/seconded/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/yyd330/seconded)](https://github.com/yyd330/seconded/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.10%20%E2%80%93%203.13-blue)
![Platform](https://img.shields.io/badge/platform-macOS%20·%20Linux%20·%20Windows-lightgrey)

<sub>翻譯可能落後於英文版；最新安裝與參數說明以 [English](README.md) 為準。</sub>

![Seconded — 即時錄音或上傳錄音](docs/screenshot-main-zh-TW.png)

</div>

在瀏覽器中從任何裝置擷取音訊（或上傳錄音），在網頁上觀看**即時字幕**，然後收到
**依說話者區分的轉錄文字 + AI 摘要**，語言與會議語言一致。語音辨識在您的機器上執行
（CPU，有 Apple Silicon GPU 時自動啟用），摘要由您自己的本地大型語言模型產生 — 任何
OpenAI 相容 API，也可由 Seconded 自動為您啟動一個。

| | |
|:--|:--|
| 🎙 **即時字幕** | 真實轉寫而非預覽 — 串流部分結果 + Whisper 定稿通道 |
| 🌐 **即時翻譯 + 配音** | 19 種目標語言，在同一個本地大模型上逐句翻譯並合成語音 |
| 👥 **說話者分離** | silero VAD + ECAPA-TDNN 聲紋嵌入，自動估計說話者數量 |
| 🧾 **7 種摘要範本** | 決議、負責人與行動項目；隨時換範本重新產生，無需重新轉錄 |
| 🔒 **生而本地** | 無雲端呼叫；音訊、轉錄與摘要永不離開本機 |
| 🖥 **隨處執行** | macOS / Linux / Windows 伺服器；任何瀏覽器都是客戶端 — 無需逐裝置安裝 |

<div align="center">
<img src="docs/screenshot-summary-zh-TW.png" alt="渲染後的摘要，包含決議與行動項目" width="720">
</div>

---

**目錄：** [運作原理](#運作原理) · [快速開始](#快速開始) · [平台與瀏覽器](#平台與瀏覽器支援) · [即時會議流程](#即時會議流程) · [伺服器參數](#伺服器參數serverpy) · [效能](#效能) · [安全性](#安全性) · [檔案說明](#檔案說明)

## 運作原理
- **擷取：** 透過 HTTPS 使用瀏覽器麥克風（`getUserMedia`）；亦可透過螢幕分享在瀏覽器內混合*麥克風 + 系統音訊*（Chrome 141+）。或上傳任何音訊/視訊檔案。
- **語音辨識（可插拔）：** 預設 **Qwen3-ASR 1.7B**，有 Apple Silicon GPU（MPS）時自動使用，否則執行於 CPU（約 5 GB 記憶體，多語言，透過 ForcedAligner 提供單字級時間戳）— 不佔用獨立顯示卡。備選後端：**faster-whisper**（任何 Whisper/CT2 模型：`large-v3`、`distil-*`、量化倉庫）。轉寫在**會議進行中增量執行**，即時字幕就是真實轉錄（串流通道用 Whisper 提交模型逐句定稿；退回模式約 45 秒一塊），因此長會結束後只需等待剩餘尾部 + 說話者分離 + 摘要，不必重轉整場錄音。
- **說話者分離：** silero 語音活動偵測 + SpeechBrain ECAPA-TDNN 多語言聲紋嵌入 + 自動估計說話者數量的聚類（非致命；失敗時回退為單一說話者）。
- **摘要（可插拔）：** 任何 **OpenAI 相容本地 API**（LM Studio、llama.cpp、vLLM、Ollama 的 `/v1` 等）。以會議的主導語言撰寫（20+ 種語言；見下文*語言*）。
- **即時翻譯（選配）：** 在實況會議中點擊 **🌐 開始翻譯**，每個轉錄完成的語音區塊都會被翻譯到*您*選擇的語言（19 種目標語言；發言語種自動辨識或手動指定），使用同一個本地大模型後端 — 不經過雲端。每位與會者都在自己的裝置上翻譯；可選的**朗讀**開關會用瀏覽器的離線語音合成把譯文讀出來。已結束的會議也可以在會話檢視中整體翻譯。

## 平台與瀏覽器支援
| | 麥克風擷取 | 系統音訊（會議聲音） | 上傳檔案 |
|---|---|---|---|
| **macOS + Chrome 141+** | ✅ HTTPS | ✅ 螢幕分享並勾選「分享分頁/電腦音訊」 | ✅ 任何瀏覽器 |
| **Windows + Chrome/Edge** | ✅ HTTPS | ✅ 分享整個螢幕（勾選「分享音訊」） | ✅ 任何瀏覽器 |
| **Safari / Firefox（任何系統）** | ✅ HTTPS | ❌ 瀏覽器不支援 — 使用 BlackHole 方案或上傳 | ✅ 任何瀏覽器 |
| **iPhone / iPad（Safari）** | ✅ HTTPS | ❌ — 用語音備忘錄錄音，然後從手機上傳 | ✅ 任何瀏覽器 |
| **Android** | ✅ Chrome/Firefox（HTTPS） | ❌ — 同上：錄音 + 上傳 | ✅ 任何瀏覽器 |

說明：
- 瀏覽器只在**安全內容**（HTTPS 或 `localhost`）中開放麥克風，因此伺服器**預設只提供純 HTTP**：執行伺服器的那台電腦直接開啟 `http://localhost:8765`，麥克風也能用。要在**其他裝置**上使用麥克風，二選一：① 啟用 HTTPS（精靈中選擇，或 `--https-port 8766`）— 憑證自動產生（有 mkcert/openssl 就用，否則使用內建的純 Python 自簽憑證，Windows 免安裝任何東西），HTTPS 出錯只會自動退回純 HTTP，絕不影響啟動；② 完全不裝憑證 — 在用戶端瀏覽器把 `http://<伺服器IP>:8765` 加入 `chrome://flags/#unsafely-treat-insecure-origin-as-secure` 後重啟瀏覽器（僅建議在可信區域網路使用）。每台裝置透過 `/rootca` 安裝一次憑證，即可徹底消除瀏覽器警告。
- 「系統音訊」指擷取您在 Zoom/Meet 等會議中*聽到*的聲音，讓對話雙方進入同一段錄音。只有較新的 Chrome（141+）能在 Mac 上實現；Safari 和 Firefox 在任何平台都不行。

## 檔案說明
- `cli.py` — `seconded` 命令：首次執行的引導設定、設定檔（`~/.config/seconded/profiles/`）、launch/stop/status、`doctor`（僅使用標準函式庫，損壞的安裝也能自我診斷）
- `server.py` — Flask 伺服器：SSE 即時字幕、音訊串流接收、檔案上傳（ffmpeg 擷取音訊）、最終處理管線、即時翻譯 + 配音編排、依工作階段下載（md/pdf/vtt/wav）
- `asr_engine.py` — 可插拔 ASR 後端：`qwen`（Qwen3-ASR + ForcedAligner）與 `faster-whisper`（任何 Whisper/CT2 模型），API 相同，透過環境變數或命令列參數選擇
- `diarize.py` — 說話者分離（ECAPA-TDNN 嵌入 + sklearn 聚類；可用 `--diar-backend resemblyzer` 切換為更輕量的英語後備方案）+ 串流通道共用的單句聲紋嵌入器
- `live.py` — 串流即時管線：能量 VAD 微切分、雙速即時通道（hybrid = 串流部分結果 + Whisper 提交定稿）、線上說話者質心、語句紀錄
- `summarize.py` — 面向任何 OpenAI 相容後端的摘要器：7 種使用者範本（另有 1 個隱藏的舊版別名）、語言偵測與輸出語言規則
- `report.py` — 轉錄 + 摘要的 Markdown/PDF 渲染（CJK 字型安全）
- `tiers.py` — 依硬體級別組織的模型包註冊表 + 硬體自動偵測；同時產生 `NOTICES.md`（模型授權）
- `translator.py` — 常駐串流翻譯器：滾動上下文、串流解碼、斷句；可為 LLM 槽位的 GGUF 拉起常駐 `llama-server`
- `llm_setup.py` — LLM 槽位絕不缺席：優先接管已在執行的本機伺服器，否則自動安裝 llama.cpp（GitHub release，sha256 驗證）+ 級別 GGUF 並執行常駐 `llama-server`（`--llm-install`、`SECONDED_LLM_INSTALL`）
- `tts.py` — 伺服器端 TTS 後端：sherpa-onnx 離線音色、任何 OpenAI 相容 `/v1/audio/speech` 端點、確定性測試音
- `voices.py` — 預先錄製的聲音設定檔 + 知情同意紀錄：樣本錄音、聲紋比對、配音音色選擇
- `static/index.html` — 網頁介面（深色主題）：即時字幕、擷取控制、上傳、工作階段歷史、下載
- `static/i18n.js` — 介面翻譯（英文 / 简体中文 / 繁體中文 / Español）
- `tests/` — 單元測試（無需模型）：`test_summarize.py`、`test_auth.py`、`test_session.py`、`test_live.py`、`test_translator.py`、`test_voices.py`、`test_tiers.py`、`test_llm_setup.py`、`test_asr_join.py`、`test_translate.py`、`test_report.py`、`test_cli.py`；`test_smoke.py` 針對執行中的伺服器

## 快速開始
```bash
./seconded                        # 首次執行：自動建立 venv + 安裝相依套件，然後進入互動式引導設定
                                  # （偵測硬體、自動尋找本地大型語言模型——找不到時可代為安裝 llama.cpp + 適合硬體的模型、設定通訊埠），隨後啟動服務
# Windows: .\seconded.ps1
# 常用指令：seconded launch -d（背景執行）· status · stop · doctor（自我診斷）· --reconfigure
```

首次啟動會從 Hugging Face 下載所選級別的模型束 — 一次性，約 4 GB（minimum）到 16 GB+（best）不等，終端機與介面狀態列都會顯示進度。若已連線的機器上下載卡住，`seconded doctor` 會指出原因（代理 / `HF_ENDPOINT` 鏡像），見[疑難排解指南](docs/TROUBLESHOOTING.md#setup--startup)。
手動方式：
```bash
./setup.sh                        # 建立 venv + 安裝相依套件（首次執行：模型依需求下載）
source .venv/bin/activate

# 用本地音訊檔案測試（完整管線：最終轉錄 → 說話者分離 → 摘要）：
python server.py --file samples/sample_meeting_mixed.wav
# 產物位於 ~/.local/share/seconded/meetings/<時間戳>/（可用 MEETINGS_OUTPUT_DIR 覆寫）
#   transcript.txt  transcript.vtt  summary.md  audio.wav  meta.json

# 即時模式（systemd 服務的執行方式）：
python server.py --https-port 8766
```
上傳視訊/音訊（`.mkv`、`.mov`、`.mp3` 等）需要 PATH 中安裝 `ffmpeg`。

## 常駐服務（systemd，選配）
將 `seconded.service` 設定為 systemd 使用者服務，讓伺服器在區域網路內隨時可用（安裝步驟見檔案頂端註解）：
```bash
systemctl --user status seconded     # 檢視狀態
journalctl --user -u seconded -f     # 記錄
systemctl --user restart seconded    # 修改程式碼後重新啟動
```
啟用 linger（`loginctl enable-linger $USER`）可在開機時自動啟動、當機後自動重啟。

**macOS（launchd）：** `com.seconded.server.plist` 是對應用 — 替換 `/PATH/TO/seconded` 後複製到 `~/Library/LaunchAgents/`，再 `launchctl bootstrap gui/$HOME ~/Library/LaunchAgents/com.seconded.server.plist`（登入即啟動、當機自動重啟）。`seconded stop` 會同時卸載該 agent 並停止服務。

## 即時會議流程
在瀏覽器中開啟 **http://\<伺服器IP\>:8765/** — Mac、手機或筆電皆可（啟用了 HTTPS 就用 `https://…:8766/`；**非** localhost 裝置要用麥克風必須走 HTTPS）。

### 每台裝置一次性操作：消除「安全性風險」警告（僅限啟用了 HTTPS 時）
伺服器自動產生憑證：裝了 mkcert 時由其本地 CA 簽發，否則為自簽憑證。`/rootca` 會提供需要安裝的那一張；安裝一次後瀏覽器不再顯示警告：
1. 在同一瀏覽器開啟 `https://<ip>:8766/rootca` — 下載 `seconded-rootCA.pem`。
2. 加入受信任的憑證儲存區：
   - **macOS：** 雙擊 → 鑰匙串存取 → *信任* → *一律信任*。
   - **Windows：** 憑證 → *受信任的根憑證授權單位* → 匯入。
   - **Android/iOS：** 安裝憑證後啟用（設定 → 安全性）。
3. 重新載入 `https://<ip>:8766/` — 警告消失。

（也可以每台裝置手動接受一次自簽名警告；麥克風擷取不受影響。）

### 擷取選項
- **🎙 麥克風** — 僅使用您的麥克風（會議室麥克風 / 手機）。頁面頂部會提示「**允許麥克風**」（瀏覽器從不自動授權）；🎚 音量表確認即時音量。
- **🎙+🔊 麥克風＋會議音訊** — 在一次錄音中同時擷取*您的聲音*和*會議的聲音*：選擇整個螢幕（勾選*「分享電腦/分頁音訊」*）或直接選擇 Zoom 分頁。混合為單一音訊串流 — 對話雙方盡在掌握，無需額外設定。
- **＋ 新增會議音訊** — 在僅麥克風的工作階段進行中，隨時加入系統/分頁音訊。

### Safari/Firefox 替代方案：BlackHole（macOS）
如果您的瀏覽器無法分享系統音訊，可透過 macOS 虛擬裝置把麥克風和系統聲音路由到同一輸入 — 之後只需普通的 **🎙 麥克風**：
1. 安裝 [BlackHole](https://github.com/ExistentialAudio/BlackHole)：`brew install --cask blackhole-2ch`。
2. 在**音訊 MIDI 設定**中：建立*多輸出裝置*（內建輸出 + BlackHole 2ch）並設為系統輸出；再建立*聚合裝置*，包含麥克風輸入 + BlackHole 2ch 輸入。
3. 在網頁介面的麥克風下拉式選單中選擇聚合裝置，用 **🎙 麥克風** 開始。

> 多輸出裝置啟用期間您會從揚聲器聽到自己的聲音（正常現象）；如有回聲請使用耳機。最簡單的替代方案：分開錄音，會後上傳。

### 進行會議
1. 可選：設定工作階段名稱；選擇輸入裝置。
2. 用上述任一擷取按鈕開始。
3. 結束後點擊**結束並產生摘要**：轉錄剩餘尾部（大部分已於會議中增量轉錄）、說話者分離，然後是大型語言模型摘要。
4. 出現下載按鈕 — 每類內容（筆記 / 字幕 / 摘要）均可下載 **Markdown 或 PDF**，另有 VTT 與音訊 WAV。

### 語言
網頁介面本身支援**英文、简体中文、繁體中文和 Español** — 自動跟隨瀏覽器語言，也可隨時透過側邊欄底部的 🌐 選擇器切換（每個瀏覽器記住您的選擇）。

轉錄文字保留實際使用的語言 — ASR 後端逐段偵測，因此中英混合的會議兩種語言都會原樣保留。摘要以*主導*口語語言撰寫：優先採用 ASR 偵測到的語言（20+ 種），無法辨識時依文字系統回退偵測。中文有專門打磨過的章節骨架；其他語言獲得同樣結構的翻譯版本。

## 上傳錄音
無需即時擷取：開啟 **http://\<伺服器IP\>:8765/**，把檔案拖到**「上傳錄音」**卡片上（或點擊選擇）。
支援任何音訊（`.mp3`、`.m4a`、`.wav`、`.webm`…）或視訊（`.mkv`、`.avi`、`.mov`）— ffmpeg 擷取音訊軌道後執行同一管線。典型手機工作流：會議中用語音備忘錄錄音，會後從同一支手機上傳。

## 工作階段與歷史
網頁介面在側邊欄保留工作階段清單 — 目前進行中的在最上方，已完成的在下方。
- 每個已完成的工作階段保存在 `~/.local/share/seconded/meetings/<時間戳>/`（可透過 `MEETINGS_OUTPUT_DIR` 設定），含 `meta.json`，重新啟動後依然可查、可隨時重新下載。
- **新建工作階段（放棄目前）** 會放棄進行中的工作階段且不執行最終轉錄；已完成的工作階段永不受影響。
- **重新命名 / 刪除：** 每筆歷史都有 ✎（重新命名）和 🗑（刪除）。刪除需要確認，並永久移除該工作階段的所有檔案；目前活動中的工作階段無法刪除。
- **自動命名：** 如果您沒有輸入工作階段名稱，伺服器會在摘要完成後用摘要的第一句話命名。
- **停止並放棄：** 處理期間（橫幅顯示*處理中…*），橫幅中會出現紅色 **✕ 停止並放棄** 按鈕 — 在下一個檢查點中止本次執行，不儲存任何內容。
- 報告（轉錄/摘要，MD 或 PDF）頁尾附有各階段處理時間（轉錄 / 說話者分離 / 摘要）和所用模型的說明。

## 摘要範本
**摘要設定**卡片決定摘要的結構 — 每種會議類型一個範本：
- **行動導向**（預設）— 決議、負責人的行動項目、阻礙。
- **高管簡報** — 針對領導層的 TL;DR：結果、成績、風險、待決策事項。
- **詳細會議紀錄** — 完整記錄：議題、附理由的決議、待議清單。
- **討論小組** — 讀書會 / 學習小組 / 圓桌：討論材料、要點、提出的問題及走向、發言貢獻、收穫、後續事項。
- **講座 / 網路研討會 / 演講** — 以單人為主：要點大綱、範例、問答、提及的資源。
- **訪談** — 候選人 / 來賓 / 使用者研究：依受訪者自己的表述整理話題與回答、金句、觀察、後續事項。
- **回顧 / 複盤** — 哪些做得好、哪些不好、根本原因、與問題對應的改進行動項目。

可選擇摘要長度（簡短、中等、詳盡）與**摘要語言**（預設自動偵測 — 使用會議自身的語言；也可強制 English、中文、日本語…）；每個工作階段都會記住其摘要由哪個範本、長度與語言設定產生。

對任何已完成的工作階段（目前工作階段或歷史記錄中）點擊 **↻ 重新產生摘要**，即可換用其他範本重跑 — 無需重新轉錄。

## 伺服器參數（`server.py`）
| 參數 | 行為 | 適用場景 |
|---|---|---|
| *（預設）* | 即時字幕 + 會議中增量轉錄 | 一般使用 — 會後等待最短 |
| `--no-incremental` | 會議中不做任何處理；結束後一次轉錄全部 | 會議期間 CPU 吃緊 |
| `--no-live` | 無即時字幕、無增量轉錄；僅在結束時執行最終轉錄 | 會議期間節省全部 CPU |
| `--file X.wav` | 對本地檔案執行管線後結束 | 測試 |
| `--port N` | HTTP 連接埠 | 預設：`8765` |
| `--https-port N` | 同時在 N 連接埠提供 HTTPS（**預設關閉**；僅其他裝置使用麥克風時必須）— 憑證自動產生，HTTPS 失敗自動退回純 HTTP | 例如 `8766`；紀錄會印出區域網路 URL |
| `--asr-backend qwen\|faster-whisper` | 選擇 ASR 後端 | 預設：`qwen` |
| `--asr-model ID` | 所選後端的 HF 倉庫 id 或本地目錄 | 例如 `deepdml/faster-whisper-large-v3-turbo-ct2` |
| `--asr-aligner ID\|none` | qwen 後端：用於單字時間戳的強制對齊器 | `none` = 無單字時間戳 |
| `--asr-device cpu\|cuda\|mps` | ASR 執行裝置 | 預設：`auto` — 有 Apple Silicon GPU（MPS）就用，否則 CPU |
| `--summary-url URL` | OpenAI 相容 chat-completions 網址 | 例如 `http://localhost:1234/v1/chat/completions` |
| `--summary-model NAME` | 摘要後端期望的模型名 | 任何已載入模型 |
| `--tier off\|auto\|minimum\|balanced\|best` | 套用硬體級別的模型包（見*模型級別*） | 預設：`off`（依參數逐一指定模型） |
| `--live-backend off\|auto\|hybrid\|sherpa\|whisper-live\|fake\|qwen\|faster-whisper` | 即時字幕通道 | 預設：`auto` = 本機可執行的最佳通道（`hybrid` → `whisper-live` → `sherpa`） |
| `--live-model DIR\|REPO` | 即時通道的串流（部分結果）模型 | 預設：串流 zipformer 中英雙語 |
| `--live-commit-model ID` | 產出**定稿**即時文字（翻譯／配音所依據）的 faster-whisper 模型 | 預設：`Systran/faster-whisper-small`；級別自動縮放（base / small / large-v3-turbo） |
| `--tts-backend off\|auto\|sherpa\|http\|fake` | 譯文的伺服器端配音 | 預設：`auto` = Kokoro 中英音色（首次使用一次性下載） |
| `--tts-model DIR` / `--tts-url URL` | sherpa TTS 模型目錄 / OpenAI 相容語音端點 | 依所選後端 |
| `--llm-url URL` + `--llm-model NAME` | 翻譯槽位使用獨立的 OpenAI 相容伺服器 | 預設與摘要後端相同 |
| `--llm-launch GGUF [--llm-port N]` | 為翻譯槽位啟動常駐 llama-server | 需要 `llama-server` 執行檔（PATH 或自動安裝） |
| `--llm-install auto\|off` | LLM 槽位絕不缺席：什麼都沒設定且本機連接埠無伺服器時，先接管本機伺服器，否則自動安裝 llama.cpp + 級別 GGUF 並執行 | 預設：`auto`；`off` = 必須自備端點 |
| `--auth-token TOKEN` | 每個請求都需要此令牌（見*安全性*） | 未設定 = 無認證（預設） |
| `--diar-backend ecapa\|resemblyzer` | 說話者聲紋嵌入後端 | 預設：`ecapa`（多語言；resemblyzer 需手動 git 安裝） |

等效環境變數（預設值相同）：`ASR_BACKEND`、`ASR_MODEL`、`ASR_ALIGNER`、`ASR_DEVICE`、`SUMMARY_API_URL`、`SUMMARY_MODEL`、`SUMMARY_TIMEOUT`、`SUMMARY_LOAD_WAIT`、`SUMMARY_RETRIES`、`SUMMARIZE_TIMEOUT`、`SUMMARIZE_MAX_TOKENS`、`SUMMARIZE_MAX_CHARS`、`SECONDED_TOKEN`、`SECONDED_TIER`、`SECONDED_LIVE_BACKEND`、`LIVE_ASR_MODEL`、`LIVE_COMMIT_MODEL`、`LIVE_ASR_LANGUAGE`、`SECONDED_TTS_BACKEND`、`SECONDED_TTS_MODEL`、`SECONDED_TTS_URL`、`SECONDED_TTS_VOICE`、`SECONDED_LLM_URL`、`SECONDED_LLM_MODEL`、`LLM_MODEL_PATH`、`LLM_PORT`、`SECONDED_LLM_INSTALL`、`TRANSLATE_TIMEOUT`、`TRANSLATE_MAX_TOKENS`、`TRANSLATE_MAX_CONCURRENCY`、`SECONDED_VOICES_DIR`、`SECONDED_VOICE_MATCH`、`DIAR_BACKEND`、`MEETINGS_OUTPUT_DIR`、`SECONDED_LLM_CTX`、`SECONDED_CACHE_DIR`。
（`LM_STUDIO_URL` / `LM_STUDIO_MODEL` / `LM_STUDIO_TIMEOUT` / `LM_STUDIO_BIN` 仍作為舊版別名可用。）

### 模型選擇 — 範例
```bash
# 預設：Qwen3-ASR 1.7B（裝置自動：Apple Silicon GPU / CPU）+ 8080 連接埠的本地大型語言模型
python server.py

# 透過 faster-whisper 使用 Whisper large-v3，摘要用 LM Studio 的 14B
python server.py --asr-backend faster-whisper --asr-model large-v3 \
    --summary-url http://localhost:1234/v1/chat/completions \
    --summary-model qwen3-14b

# 效能較弱的 CPU 使用小型量化 whisper，關閉時間戳
python server.py --asr-backend faster-whisper \
    --asr-model deepdml/faster-whisper-large-v3-turbo-ct2
```
摘要後端：將 `--summary-url` 指向**任何** OpenAI 相容伺服器 — LM Studio（`:1234`）、llama.cpp server、vLLM、Ollama（`/v1`）等。指向 LM Studio（1234 連接埠）時會透過 `lms` 自動載入指定模型；其他後端需確保模型已常駐（未載入時會給出清晰錯誤訊息）。支援推理模型：`content` 為空時使用 `reasoning_content`。**什麼都沒設定也絕不跳過：**伺服器會先在本機埠探索並接管已執行的 LM Studio / Ollama / llama-server；真的找不到時，首次啟動會自動安裝 llama.cpp + 適用硬體級別的 GGUF（一次性下載，`--llm-install off` 可關閉），並常駐一個 `llama-server` 供摘要與即時翻譯使用。

### 模型級別

三個依硬體縮放的模型包 — ⚡ Minimum（~4 GB）、⚖️ Balanced（~7 GB，建議）、👑 Best（16 GB+/GPU）— 註冊於 `tiers.py`，並附授權台帳（`NOTICES.md`，用 `python tiers.py` 重新產生）。啟動時探測記憶體/GPU/核心數並給出建議級別；`GET /api/tiers` 回傳完整註冊表。

```bash
python server.py --tier auto        # 套用為本機偵測到的級別
python server.py --tier balanced    # 或顯式指定（env SECONDED_TIER）
```

級別套用的槽位：會後 ASR（Balanced 用 `Qwen3-ASR-0.6B`，Best 用 `1.7B`）、即時通道的**提交模型**（whisper base / small / large-v3-turbo），以及 **LLM 槽位** — 沒有已設定或可接管的端點時，自動安裝級別的 GGUF（`Qwen3.5-2B/4B/9B` Q4_K_M，Apache-2.0）+ MIT 授權的 llama.cpp 執行期，並常駐 `llama-server` 服務摘要與翻譯（進度見 `GET /api/state → models.llm_setup`；`--llm-install off` 關閉）。顯式的 `--asr-model` / `ASR_MODEL` 或 `--live-backend` 永遠優先。

### 即時模式 — 預設開啟

安裝好 `sherpa-onnx` + `faster-whisper` 兩個選用包後，即時會議**端到端全即時**，無需任何參數。雙速通道：串流 zipformer 邊說邊出**部分結果**，多語言 Whisper 提交模型（依級別縮放，Apple Silicon 上走 MPS）在每句話結束後 ~0.5–1 秒**定稿** — 只有定稿文字會進入字幕、翻譯與配音（實測 Balanced ≈0.9 s；首句譯文 + 首段配音 ≈2.5–3.5 s）。退化鏈：`hybrid` → `whisper-live` → `sherpa` → 經典 ~45 秒塊模式；語言策略：長音訊由 Whisper 偵測語言，短片段沿用最近的可信偵測結果，`LIVE_ASR_LANGUAGE` 可硬指定；中英之外的會議會自動隱藏串流部分結果、只顯示定稿行。`curl localhost:8765/api/live` 檢視目前通道與提交延遲。

### 配音朗讀 + 聲音設定檔（知情同意）

譯文預設在**伺服器端**合成（Kokoro 中英 int8 音色，首次使用一次性下載），以短 WAV 推給按下 🔊 的客戶端；瀏覽器內建語音是後備。**硬性規則：配音從不現場複製聲音** — 只有*預先錄製並明確同意*的聲音設定檔（`voices.py`）才能綁定到會話說話者，未錄入者永遠使用內建音色。錄音同意檔與聲紋並存於 `~/.local/share/seconded/voices/`，永不聯網。

（雙速即時通道、翻譯延遲預算、聲音設定檔 API 的完整說明見 [English](README.md)。）

## 效能

預設模型實測；ASR 裝置為 `auto`（Apple Silicon 上預設走 GPU，否則 CPU）。

| 步驟 | 速度 |
|---|---|
| 轉錄（Qwen3-ASR 1.7B + 對齊器） | 12 核 CPU 約 1.1 倍即時；**Apple Silicon GPU（MPS，該平台預設）約 5–6 倍即時** — 且在會議**進行中**按 45 秒塊增量執行，會後僅需等待未處理的尾部 |
| 說話者分離 | 每分鐘音訊約 1 秒 |
| 摘要（GPU 上本地 30B 級 IQ4 模型） | 典型會議約 10–30 秒；隨長度增長 |

一場 84 分鐘的會議先前需要約 95 分鐘的會後轉錄；啟用增量轉錄後，同一場會議在最後一塊轉錄完成後數秒即結束（另加說話者分離與摘要）。長音訊自動切分為 ≤45 秒片段 — Qwen3-ASR 單次呼叫超過約 70 秒會靜默退化，因此 qwen 後端總是在低能量邊界切分長音訊，並把單字時間戳合併回全域時間。faster-whisper 原生支援長音訊（VAD 過濾，無需切分）。

## 已知限制
- 如果逐詞時間戳記只涵蓋某段音訊的一部分，最終轉錄會保留這段的全文，並標示整段的起訖時間。其他段落的時間戳記不受影響。
- 即時字幕**就是**正式轉錄，絕非低品質預覽：退回塊模式下每塊僅轉寫一次並由最終管線重複使用；串流通道由即時提交模型（真正的 Whisper，依級別縮放）逐句定稿，最終由會後精確轉錄取代。
- 說話者分離品質取決於音訊分離程度；重疊發言可能標錯。單一說話者會議天然準確。
- 摘要器透過 `SUMMARY_API_URL` 指向的後端運作（見上文*模型選擇*）；什麼都沒設定時會自動拉起（接管本機伺服器，或首次安裝 llama.cpp + 級別 GGUF），除非 `--llm-install off`。
- 模型首次下載後快取於 `~/.cache/huggingface/`；自動安裝的 LLM 元件位於 `~/.cache/seconded/models/llm/`（GGUF）與 `~/.cache/seconded/llama/`（執行期）。企業網路重新簽署 HTTPS 造成的憑證錯誤（self-signed certificate in certificate chain）會自動改走作業系統憑證庫信任；顯式設定 `SSL_CERT_FILE` 始終優先。

## 安全性

> [!IMPORTANT]
> Seconded 預設**不啟用認證** — 在您自己的可信區域網路裡這正是設計初衷：開啟頁面就能錄音。如果您的網路可被他人存取，請先啟用共用存取令牌再對外暴露。

```bash
python server.py --auth-token "$(openssl rand -hex 16)"   # 或：export SECONDED_TOKEN=***
```

設定令牌後，每個請求都必須攜帶：瀏覽器會看到樣式化的登入頁（cookie 保持 30 天）；腳本可傳 `X-Seconded-Token: ***`、`Authorization: Bearer *** 或 `?token=***（用於 SSE）。錯誤令牌回傳 401；比較採用固定時間演算法。systemd 可在服務單元中加入 `Environment=SECONDED_TOKEN=...`。

> [!WARNING]
> 伺服器綁定 `0.0.0.0`（區域網路其他裝置需要）。即使有令牌，也建議使用隧道（WireGuard、Tailscale）而不是對網際網路連接埠轉送。自簽名根 CA 每次安裝獨立產生，永不離開您的裝置。

## 說明與文件
[疑難排解（英文）](docs/TROUBLESHOOTING.md) · [貢獻指南（英文）](.github/CONTRIBUTING.md) ·
[更新日誌（英文）](CHANGELOG.md) · [安全性政策](SECURITY.md) ·
[回報 Bug](https://github.com/yyd330/seconded/issues/new?template=bug_report.yml)

## 授權條款
Seconded 採用 **MIT 授權條款**（見 [LICENSE](LICENSE)）。您可以自由使用、複製、修改、合併、發佈、分發、再授權及/或銷售本軟體的副本 — 包括商業用途 — 只需保留原始版權聲明和本許可聲明。倉庫自帶的 `samples/*.wav` 是為本專案產生的合成（文字轉語音）音訊，採用相同條款分發。

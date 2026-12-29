[English](README.md) · **简体中文** · [繁體中文](README.zh-TW.md) · [Español](README.es.md)


<div align="center">

# Seconded

**每个决定，都有人附议。**
完全本地化的网页版会议助手：实时字幕、按说话人区分的转写文本和 AI 摘要 — 全流程没有任何云端调用。

[![Tests](https://github.com/yyd330/seconded/actions/workflows/tests.yml/badge.svg)](https://github.com/yyd330/seconded/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/yyd330/seconded)](https://github.com/yyd330/seconded/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.10%20%E2%80%93%203.13-blue)
![Platform](https://img.shields.io/badge/platform-macOS%20·%20Linux%20·%20Windows-lightgrey)

<sub>翻译可能滞后于英文版；安装与参数说明以 [English](README.md) 为准。</sub>

![Seconded — 实时录音或上传录音](docs/screenshot-main-zh-CN.png)

</div>

在浏览器中从任意设备采集音频（或上传录音），在网页上观看**实时字幕**，然后收到
**按说话人区分的转写文本 + AI 摘要**，语言与会议语言一致。语音识别在你的机器上运行
（CPU，有 Apple Silicon GPU 时自动启用），摘要由你自己的本地大模型生成 — 任何
OpenAI 兼容 API，也可由 Seconded 自动为你拉起一个。

| | |
|:--|:--|
| 🎙 **实时字幕** | 真实转写而非预览 — 流式部分结果 + Whisper 定稿通道 |
| 🌐 **实时翻译 + 配音** | 19 种目标语言，在同一个本地大模型上逐句翻译并合成语音 |
| 👥 **说话人分离** | silero VAD + ECAPA-TDNN 声纹嵌入，自动估计说话人数量 |
| 🧾 **7 种摘要模板** | 决议、负责人与行动项；随时换模板重新生成，无需重新转写 |
| 🔒 **生而本地** | 零云端调用；音频、转写与摘要永不离开本机 |
| 🖥 **随处运行** | macOS / Linux / Windows 服务器；任何浏览器都是客户端 — 无需逐设备安装 |

<div align="center">
<img src="docs/screenshot-summary-zh-CN.png" alt="渲染后的摘要，包含决议与行动项" width="720">
</div>

---

**目录：** [工作原理](#工作原理) · [快速开始](#快速开始) · [平台与浏览器](#平台与浏览器支持) · [实时会议流程](#实时会议流程) · [服务器参数](#服务器参数serverpy) · [性能](#性能) · [安全](#安全) · [文件说明](#文件说明)

## 工作原理
- **采集：** 通过 HTTPS 使用浏览器麦克风（`getUserMedia`）；还可通过屏幕共享在浏览器内混合*麦克风 + 系统音频*（Chrome 141+）。或上传任意音频/视频文件。
- **语音识别（可插拔）：** 默认 **Qwen3-ASR 1.7B**，在 Apple Silicon GPU（MPS）可用时自动使用，否则运行于 CPU（约 5 GB 内存，多语言，通过 ForcedAligner 提供单词级时间戳）— 不占用独立显卡。备选后端：**faster-whisper**（任意 Whisper/CT2 模型：`large-v3`、`distil-*`、量化仓库）。转写在**会议进行中增量执行**，实时字幕就是真实转写（流式通道用 Whisper 提交模型逐句定稿；回退模式约 45 秒一块），因此长会结束后只需等待剩余尾部 + 说话人分离 + 摘要，而不必重转整场录音。
- **说话人分离：** silero 语音活动检测 + SpeechBrain ECAPA-TDNN 多语言声纹嵌入 + 自动估计说话人数量的聚类（非致命；失败时回退为单一说话人）。
- **摘要（可插拔）：** 任何 **OpenAI 兼容本地 API**（LM Studio、llama.cpp、vLLM、Ollama 的 `/v1` 等）。以会议的主导语言撰写（20+ 种语言；见下文*语言*）。
- **实时翻译（可选）：** 在实况会议中点击 **🌐 开始翻译**，每个转写完成的语音块都会被翻译到*你*选择的语言（19 种目标语言；发言语言自动检测或手动指定），使用同一个本地大模型后端 — 不经过云端。每位参会者都在自己的设备上翻译；可选的**朗读**开关用浏览器离线语音合成把译文读出来。已结束的会议也可以在会话视图中整体翻译。

## 平台与浏览器支持
| | 麦克风采集 | 系统音频（会议声音） | 上传文件 |
|---|---|---|---|
| **macOS + Chrome 141+** | ✅ HTTPS | ✅ 屏幕共享并勾选“共享标签页/电脑音频” | ✅ 任意浏览器 |
| **Windows + Chrome/Edge** | ✅ HTTPS | ✅ 共享整个屏幕（勾选“共享音频”） | ✅ 任意浏览器 |
| **Safari / Firefox（任意系统）** | ✅ HTTPS | ❌ 浏览器不支持 — 使用 BlackHole 方案或上传 | ✅ 任意浏览器 |
| **iPhone / iPad（Safari）** | ✅ HTTPS | ❌ — 用语音备忘录录音，然后从手机上传 | ✅ 任意浏览器 |
| **Android** | ✅ Chrome/Firefox（HTTPS） | ❌ — 同上：录音 + 上传 | ✅ 任意浏览器 |

说明：
- 浏览器只在**安全上下文**（HTTPS 或 `localhost`）中开放麦克风，因此服务器**默认只提供纯 HTTP**：运行服务器的那台电脑直接打开 `http://localhost:8765`，麦克风也能用。要在**其他设备**上用麦克风，二选一：① 启用 HTTPS（向导中选择，或 `--https-port 8766`）— 证书自动生成（有 mkcert/openssl 就用，否则用内置的纯 Python 自签名证书，Windows 无需安装任何东西），HTTPS 出错只会自动退回纯 HTTP，绝不影响启动；② 完全不装证书 — 在客户端浏览器把 `http://<服务器IP>:8765` 加入 `chrome://flags/#unsafely-treat-insecure-origin-as-secure` 后重启浏览器（仅建议在可信局域网使用）。每台设备通过 `/rootca` 安装一次证书，即可彻底消除浏览器警告。
- “系统音频”指采集你在 Zoom/Meet 等会议中*听到*的声音，让对话双方进入同一段录音。只有较新的 Chrome（141+）能在 Mac 上实现；Safari 和 Firefox 在任何平台都不行。

## 文件说明
- `cli.py` — `seconded` 命令：首次运行的引导设置、配置档（`~/.config/seconded/profiles/`）、launch/stop/status、`doctor`（仅用标准库，损坏的安装也能自检）
- `server.py` — Flask 服务器：SSE 实时字幕、音频流接收、文件上传（ffmpeg 提取音频）、最终处理管线、实时翻译 + 配音编排、按会话下载（md/pdf/vtt/wav）
- `asr_engine.py` — 可插拔 ASR 后端：`qwen`（Qwen3-ASR + ForcedAligner）和 `faster-whisper`（任意 Whisper/CT2 模型），API 相同，通过环境变量或命令行参数选择
- `diarize.py` — 说话人分离（ECAPA-TDNN 嵌入 + sklearn 聚类；可用 `--diar-backend resemblyzer` 切换为更轻量的英语向后备方案）+ 实时通道共用的单句声纹嵌入器
- `live.py` — 流式实时管线：能量 VAD 微切分、双速实时通道（hybrid = 流式部分结果 + Whisper 提交定稿）、在线说话人质心、话语日志
- `summarize.py` — 面向任意 OpenAI 兼容后端的摘要器：7 种用户模板（另有 1 个隐藏的旧版别名）、语言检测与输出语言规则
- `report.py` — 转写 + 摘要的 Markdown/PDF 渲染（CJK 字体安全）
- `tiers.py` — 按硬件档位组织的模型束注册表 + 硬件自动检测；同时生成 `NOTICES.md`（模型许可）
- `translator.py` — 常驻流式翻译器：滚动上下文、流式解码、断句；可选为 LLM 槽位的 GGUF 拉起常驻 `llama-server`
- `llm_setup.py` — LLM 槽位绝不缺席：优先接管已在运行的本地服务器，否则自动安装 llama.cpp（GitHub release，sha256 校验）+ 档位 GGUF 并运行常驻 `llama-server`（`--llm-install`、`SECONDED_LLM_INSTALL`）
- `tts.py` — 服务端 TTS 后端：sherpa-onnx 离线音色、任意 OpenAI 兼容 `/v1/audio/speech` 端点、确定性测试音
- `voices.py` — 预先录制的声音档案 + 知情同意记录：采样录音、声纹匹配、配音音色选择
- `static/index.html` — 网页界面（深色主题）：实时字幕、采集控制、上传、会话历史、下载
- `static/i18n.js` — 界面翻译（英语 / 简体中文 / 繁體中文 / Español）
- `tests/` — 单元测试（无需模型）：`test_summarize.py`、`test_auth.py`、`test_session.py`、`test_live.py`、`test_translator.py`、`test_voices.py`、`test_tiers.py`、`test_llm_setup.py`、`test_asr_join.py`、`test_translate.py`、`test_report.py`、`test_cli.py`；`test_smoke.py` 针对运行中的服务器

## 快速开始
```bash
./seconded                        # 首次运行：自动建 venv + 安装依赖，然后进入交互式引导设置
                                  # （检测硬件、自动发现本地大模型——找不到时可代为安装 llama.cpp + 适配硬件的模型、设置端口），随后启动服务
# Windows: .\seconded.ps1
# 常用命令：seconded launch -d（后台运行）· status · stop · doctor（自检）· --reconfigure（重新设置）
```

首次启动会从 Hugging Face 下载所选档位的模型束 — 一次性，约 4 GB（minimum）到 16 GB+（best）不等，控制台与界面状态栏都会显示进度。若已联网的机器上下载卡住，`seconded doctor` 会指出原因（代理 / `HF_ENDPOINT` 镜像），见[排障指南](docs/TROUBLESHOOTING.md#setup--startup)。
手动方式：
```bash
./setup.sh                        # 创建 venv + 安装依赖（首次运行：模型按需下载）
source .venv/bin/activate

# 用本地音频文件测试（完整管线：最终转写 → 说话人分离 → 摘要）：
python server.py --file samples/sample_meeting_mixed.wav
# 产物位于 ~/.local/share/seconded/meetings/<时间戳>/（可用 MEETINGS_OUTPUT_DIR 覆盖）
#   transcript.txt  transcript.vtt  summary.md  audio.wav  meta.json

# 实时模式（systemd 服务的运行方式）：
python server.py --https-port 8766
```
上传视频/音频（`.mkv`、`.mov`、`.mp3` 等）需要 PATH 中安装 `ffmpeg`。

## 常驻服务（systemd，可选）
将 `seconded.service` 配置为 systemd 用户服务，让服务器在局域网内始终可用（安装步骤见文件顶部注释）：
```bash
systemctl --user status seconded     # 查看状态
journalctl --user -u seconded -f     # 日志
systemctl --user restart seconded    # 修改代码后重启
```
启用 linger（`loginctl enable-linger $USER`）可在开机时自动启动、崩溃后自动重启。

**macOS（launchd）：** `com.seconded.server.plist` 是对应物 — 替换 `/PATH/TO/seconded` 后复制到 `~/Library/LaunchAgents/`，再 `launchctl bootstrap gui/$HOME ~/Library/LaunchAgents/com.seconded.server.plist`（登录即启动、崩溃自动重启）。`seconded stop` 会同时卸载该 agent 并停止服务。

## 实时会议流程
在浏览器中打开 **http://\<服务器IP\>:8765/** — Mac、手机或笔记本均可（启用了 HTTPS 就用 `https://…:8766/`；**非** localhost 设备要用麦克风必须走 HTTPS）。

### 每台设备一次性操作：消除“安全风险”警告（仅限启用了 HTTPS 时）
服务器自动生成证书：装了 mkcert 时由其本地 CA 签发，否则为自签名。`/rootca` 会提供需要安装的那一张；安装一次后浏览器不再显示警告：
1. 在同一浏览器打开 `https://<ip>:8766/rootca` — 下载 `seconded-rootCA.pem`。
2. 添加到受信任的证书存储：
   - **macOS：** 双击 → 钥匙串访问 → *信任* → *始终信任*。
   - **Windows：** 证书 → *受信任的根证书颁发机构* → 导入。
   - **Android/iOS：** 安装证书后启用（设置 → 安全）。
3. 重新加载 `https://<ip>:8766/` — 警告消失。

（也可以每台设备手动接受一次自签名警告；麦克风采集不受影响。）

### 采集选项
- **🎙 麦克风** — 仅使用你的麦克风（会议室麦克风 / 手机）。页面顶部会提示“**允许麦克风**”（浏览器从不自动授权）；🎚 电平表确认实时音量。
- **🎙+🔊 麦克风＋会议音频** — 在一次录音中同时采集*你的声音*和*会议的声音*：选择整个屏幕（勾选*“共享电脑/标签页音频”*）或直接选择 Zoom 标签页。混合为单一音频流 — 对话双方尽在掌握，无需额外设置。
- **＋ 添加会议音频** — 在仅麦克风的会话进行中，随时加入系统/标签页音频。

### Safari/Firefox 替代方案：BlackHole（macOS）
如果你的浏览器无法共享系统音频，可通过 macOS 虚拟设备把麦克风和系统声音路由到同一输入 — 之后只需普通的 **🎙 麦克风**：
1. 安装 [BlackHole](https://github.com/ExistentialAudio/BlackHole)：`brew install --cask blackhole-2ch`。
2. 在**音频 MIDI 设置**中：创建*多输出设备*（内置输出 + BlackHole 2ch）并设为系统输出；再创建*聚合设备*，包含麦克风输入 + BlackHole 2ch 输入。
3. 在网页界面的麦克风下拉框中选择聚合设备，用 **🎙 麦克风** 开始。

> 多输出设备启用期间你会从扬声器听到自己的声音（正常现象）；如有回声请使用耳机。最简单的替代方案：分开录音，会后上传。

### 进行会议
1. 可选：设置会话名称；选择输入设备。
2. 用上述任一采集按钮开始。
3. 结束后点击**结束并生成摘要**：转写剩余尾部（大部分已在会议中增量转写）、说话人分离，然后是大模型摘要。
4. 出现下载按钮 — 每类内容（笔记 / 字幕 / 摘要）均可下载 **Markdown 或 PDF**，另有 VTT 和音频 WAV。

### 语言
网页界面本身支持**英语、简体中文、繁體中文和 Español** — 自动跟随浏览器语言，也可随时通过侧边栏底部的 🌐 选择器切换（每个浏览器记住你的选择）。

转写文本保留实际使用的语言 — ASR 后端逐段检测，因此中英混合的会议两种语言都会原样保留。摘要以*主导*口语语言撰写：优先采用 ASR 检测到的语言（20+ 种），无法识别时按文字系统回退检测。中文有专门打磨过的章节骨架；其他语言获得同样结构的翻译版本。

## 上传录音
无需实时采集：打开 **http://\<服务器IP\>:8765/**，把文件拖到**“上传录音”**卡片上（或点击选择）。
支持任意音频（`.mp3`、`.m4a`、`.wav`、`.webm`…）或视频（`.mkv`、`.avi`、`.mov`）— ffmpeg 提取音频轨道后运行同一管线。典型手机工作流：会议中用语音备忘录录音，会后从同一部手机上传。

## 会话与历史
网页界面在侧边栏保留会话列表 — 当前进行中的在最上方，已完成的在下方。
- 每个已完成的会话保存在 `~/.local/share/seconded/meetings/<时间戳>/`（可通过 `MEETINGS_OUTPUT_DIR` 配置），含 `meta.json`，重启后依然可查、可随时重新下载。
- **新建会话（放弃当前）** 会放弃进行中的会话且不执行最终转写；已完成的会话永不受影响。
- **重命名 / 删除：** 每条历史都有 ✎（重命名）和 🗑（删除）。删除需要确认，并永久移除该会话的所有文件；当前活动会话无法删除。
- **自动命名：** 如果你没有输入会话名称，服务器会在摘要完成后用摘要的第一句话命名。
- **停止并放弃：** 处理期间（横幅显示*处理中…*），横幅中会出现红色 **✕ 停止并放弃** 按钮 — 在下一个检查点中止本次运行，不保存任何内容。
- 报告（转写/摘要，MD 或 PDF）页脚附有各阶段处理时间（转写 / 说话人分离 / 摘要）和所用模型的说明。

## 摘要模板
**摘要设置**卡片决定摘要的结构 — 每种会议类型一个模板：
- **行动导向**（默认）— 决议、带负责人的行动项、阻碍。
- **高管简报** — 面向领导层的 TL;DR：结果、成绩、风险、待决策事项。
- **详细会议纪要** — 完整记录：议题、附理由的决议、待议清单。
- **讨论小组** — 读书会 / 学习小组 / 圆桌：讨论材料、要点、提出的问题及走向、发言贡献、收获、后续事项。
- **讲座 / 网络研讨会 / 演讲** — 以单人为主：要点大纲、示例、问答、提及的资源。
- **访谈** — 候选人 / 嘉宾 / 用户调研：按受访者自己的表述整理话题与回答、金句、观察、后续事项。
- **回顾 / 复盘** — 哪些做得好、哪些不好、根本原因、与问题对应的改进行动项。

可选择摘要长度（简短、中等、详尽）与**摘要语言**（默认自动检测 — 使用会议自身的语言；也可强制 English、中文、日本語…）；每个会话都会记住其摘要由哪个模板、长度与语言设置生成。

对任何已完成的会话（当前会话或历史记录中）点击 **↻ 重新生成摘要**，即可换用其他模板重跑 — 无需重新转写。

## 服务器参数（`server.py`）
| 参数 | 行为 | 适用场景 |
|---|---|---|
| *（默认）* | 实时字幕 + 会议中增量转写 | 常规使用 — 会后等待最短 |
| `--no-incremental` | 会议中不做任何处理；结束后一次性转写全部 | 会议期间 CPU 紧张 |
| `--no-live` | 无实时字幕、无增量转写；仅在结束时执行最终转写 | 会议期间节省全部 CPU |
| `--file X.wav` | 对本地文件运行管线后退出 | 测试 |
| `--port N` | HTTP 端口 | 默认：`8765` |
| `--https-port N` | 同时在 N 端口提供 HTTPS（**默认关闭**；仅其他设备用麦克风时必须）— 证书自动生成，HTTPS 失败自动退回纯 HTTP | 例如 `8766`；日志会打印局域网 URL |
| `--asr-backend qwen\|faster-whisper` | 选择 ASR 后端 | 默认：`qwen` |
| `--asr-model ID` | 所选后端的 HF 仓库 id 或本地目录 | 例如 `deepdml/faster-whisper-large-v3-turbo-ct2` |
| `--asr-aligner ID\|none` | qwen 后端：用于单词时间戳的强制对齐器 | `none` = 无单词时间戳 |
| `--asr-device cpu\|cuda\|mps` | ASR 执行设备 | 默认：`auto` — 有 Apple Silicon GPU（MPS）就用，否则 CPU |
| `--summary-url URL` | OpenAI 兼容 chat-completions 地址 | 例如 `http://localhost:1234/v1/chat/completions` |
| `--summary-model NAME` | 摘要后端期望的模型名 | 任意已加载模型 |
| `--tier off\|auto\|minimum\|balanced\|best` | 应用硬件档位的模型束（见*模型档位*） | 默认：`off`（按参数逐个指定模型） |
| `--live-backend off\|auto\|hybrid\|sherpa\|whisper-live\|fake\|qwen\|faster-whisper` | 实时字幕通道 | 默认：`auto` = 本机可运行的最佳通道（`hybrid` → `whisper-live` → `sherpa`） |
| `--live-model DIR\|REPO` | 实时通道的流式（部分结果）模型 | 默认：流式 zipformer 中英双语 |
| `--live-commit-model ID` | 产出**定稿**实时文本（翻译/配音所依赖）的 faster-whisper 模型 | 默认：`Systran/faster-whisper-small`；档位自动缩放（base / small / large-v3-turbo） |
| `--tts-backend off\|auto\|sherpa\|http\|fake` | 译文的服务端配音 | 默认：`auto` = Kokoro 中英音色（首次使用一次性下载） |
| `--tts-model DIR` / `--tts-url URL` | sherpa TTS 模型目录 / OpenAI 兼容语音端点 | 按所选后端 |
| `--llm-url URL` + `--llm-model NAME` | 翻译槽位使用独立的 OpenAI 兼容服务器 | 默认与摘要后端相同 |
| `--llm-launch GGUF [--llm-port N]` | 为翻译槽位启动常驻 llama-server | 需要 `llama-server` 二进制（PATH 或自动安装） |
| `--llm-install auto\|off` | LLM 槽位绝不缺席：什么都没配置且本地端口无服务器时，先接管本地服务器，否则自动安装 llama.cpp + 档位 GGUF 并运行 | 默认：`auto`；`off` = 必须自备端点 |
| `--auth-token TOKEN` | 每个请求都需要此令牌（见*安全*） | 不设置 = 无认证（默认） |
| `--diar-backend ecapa\|resemblyzer` | 说话人声纹嵌入后端 | 默认：`ecapa`（多语言；resemblyzer 需手动 git 安装） |

等效环境变量（默认值相同）：`ASR_BACKEND`、`ASR_MODEL`、`ASR_ALIGNER`、`ASR_DEVICE`、`SUMMARY_API_URL`、`SUMMARY_MODEL`、`SUMMARY_TIMEOUT`、`SUMMARY_LOAD_WAIT`、`SUMMARY_RETRIES`、`SUMMARIZE_TIMEOUT`、`SUMMARIZE_MAX_TOKENS`、`SUMMARIZE_MAX_CHARS`、`SECONDED_TOKEN`、`SECONDED_TIER`、`SECONDED_LIVE_BACKEND`、`LIVE_ASR_MODEL`、`LIVE_COMMIT_MODEL`、`LIVE_ASR_LANGUAGE`、`SECONDED_TTS_BACKEND`、`SECONDED_TTS_MODEL`、`SECONDED_TTS_URL`、`SECONDED_TTS_VOICE`、`SECONDED_LLM_URL`、`SECONDED_LLM_MODEL`、`LLM_MODEL_PATH`、`LLM_PORT`、`SECONDED_LLM_INSTALL`、`TRANSLATE_TIMEOUT`、`TRANSLATE_MAX_TOKENS`、`TRANSLATE_MAX_CONCURRENCY`、`SECONDED_VOICES_DIR`、`SECONDED_VOICE_MATCH`、`DIAR_BACKEND`、`MEETINGS_OUTPUT_DIR`、`SECONDED_LLM_CTX`、`SECONDED_CACHE_DIR`。
（`LM_STUDIO_URL` / `LM_STUDIO_MODEL` / `LM_STUDIO_TIMEOUT` / `LM_STUDIO_BIN` 仍作为旧版别名可用。）

### 模型选择 — 示例
```bash
# 默认：Qwen3-ASR 1.7B（设备自动：Apple Silicon GPU / CPU）+ 8080 端口的本地大模型
python server.py

# 通过 faster-whisper 使用 Whisper large-v3，摘要用 LM Studio 的 14B
python server.py --asr-backend faster-whisper --asr-model large-v3 \
    --summary-url http://localhost:1234/v1/chat/completions \
    --summary-model qwen3-14b

# 性能较弱的 CPU 使用小型量化 whisper，关闭时间戳
python server.py --asr-backend faster-whisper \
    --asr-model deepdml/faster-whisper-large-v3-turbo-ct2
```
摘要后端：将 `--summary-url` 指向**任意** OpenAI 兼容服务器 — LM Studio（`:1234`）、llama.cpp server、vLLM、Ollama（`/v1`）等。指向 LM Studio（1234 端口）时会通过 `lms` 自动加载指定模型；其他后端需保证模型已常驻（未加载时会给出清晰报错）。支持推理模型：`content` 为空时使用 `reasoning_content`。**什么都没配置也绝不跳过：**服务器会先在本地端口发现并接管已运行的 LM Studio / Ollama / llama-server；实在找不到时，首次启动会自动安装 llama.cpp + 适配硬件档位的 GGUF（一次性下载，`--llm-install off` 可关闭），并常驻一个 `llama-server` 供摘要与实时翻译使用。

### 模型档位

三个按硬件缩放的模型束 — ⚡ Minimum（~4 GB）、⚖️ Balanced（~7 GB，推荐）、👑 Best（16 GB+/GPU）— 注册于 `tiers.py`，并带许可台账（`NOTICES.md`，用 `python tiers.py` 重新生成）。启动时探测内存/GPU/核数并给出建议档位；`GET /api/tiers` 返回完整注册表。

```bash
python server.py --tier auto        # 应用为本机探测到的档位
python server.py --tier balanced    # 或显式指定（env SECONDED_TIER）
```

档位应用的插槽：会后 ASR（Balanced 用 `Qwen3-ASR-0.6B`，Best 用 `1.7B`）、实时通道的**提交模型**（whisper base / small / large-v3-turbo），以及 **LLM 槽位** — 没有已配置或可接管的端点时，自动安装档位的 GGUF（`Qwen3.5-2B/4B/9B` Q4_K_M，Apache-2.0）+ MIT 许可的 llama.cpp 运行时，并常驻 `llama-server` 服务摘要与翻译（进度见 `GET /api/state → models.llm_setup`；`--llm-install off` 关闭）。显式的 `--asr-model` / `ASR_MODEL` 或 `--live-backend` 永远优先。

### 实时模式 — 默认开启

装上 `sherpa-onnx` + `faster-whisper` 两个可选包后，实时会议**端到端全实时**，无需任何参数。双速通道：流式 zipformer 边说边出**部分结果**，多语言 Whisper 提交模型（随档位缩放，Apple Silicon 上走 MPS）在每句话结束后 ~0.5–1 秒**定稿** — 定稿文本才进入字幕、翻译与配音（实测 Balanced ≈0.9 s；首句译文 + 首段配音 ≈2.5–3.5 s）。退化链：`hybrid` → `whisper-live` → `sherpa` → 经典 ~45 秒块模式；语言策略：长音频由 Whisper 检测语言，短片段沿用最近的可信检测结果，`LIVE_ASR_LANGUAGE` 可硬指定；中英之外的会议会自动隐藏流式部分结果、只显示定稿行。`curl localhost:8765/api/live` 查看当前通道与提交延迟。

### 配音朗读 + 声音档案（知情同意）

译文默认在**服务器端**合成（Kokoro 中英 int8 音色，首次使用一次性下载），以短 WAV 推给按下 🔊 的客户端；浏览器内置语音是回退。**硬性规则：配音从不现场克隆声音** — 只有*预先录制并明确同意*的声音档案（`voices.py`）才能绑定到会话说话人，未录入者永远使用内置音色。录音同意文件与声纹并存于 `~/.local/share/seconded/voices/`，从不联网。

（双速实时通道、翻译时延预算、声音档案 API 的完整说明见 [English](README.md)。）

## 性能

默认模型实测；ASR 设备为 `auto`（Apple Silicon 上默认走 GPU，否则 CPU）。

| 步骤 | 速度 |
|---|---|
| 转写（Qwen3-ASR 1.7B + 对齐器） | 12 核 CPU 约 1.1 倍实时；**Apple Silicon GPU（MPS，该平台默认）约 5–6 倍实时** — 且在会议**进行中**按 45 秒块增量执行，会后只需等待未处理的尾部 |
| 说话人分离 | 每分钟音频约 1 秒 |
| 摘要（GPU 上本地 30B 级 IQ4 模型） | 典型会议约 10–30 秒；随长度增长 |

一场 84 分钟的会议此前需要约 95 分钟的会后转写；启用增量转写后，同一场会议在最后一块转写完成后几秒即结束（另加说话人分离与摘要）。长音频自动切分为 ≤45 秒片段 — Qwen3-ASR 单次调用超过约 70 秒会静默退化，因此 qwen 后端总是在低能量边界切分长音频，并把单词时间戳合并回全局时间。faster-whisper 原生支持长音频（VAD 过滤，无需切分）。

## 已知限制
- 如果词级时间戳只覆盖了某段音频的一部分，最终转写会保留这段的全文，并标注整段的起止时间。其他段落的时间戳不受影响。
- 实时字幕**就是**正式转写，绝非低质量预览：回退块模式下每块只转写一次并被最终管线复用；流式通道由实时提交模型（真正的 Whisper，随档位缩放）逐句定稿，最终由会后精确转写替换。
- 说话人分离质量取决于音频分离程度；重叠发言可能标错。单人会议天然准确。
- 摘要器通过 `SUMMARY_API_URL` 指向的后端工作（见上文*模型选择*）；什么都没配置时会自动拉起（接管本地服务器，或首次安装 llama.cpp + 档位 GGUF），除非 `--llm-install off`。
- 模型首次下载后缓存在 `~/.cache/huggingface/`；自动安装的 LLM 组件位于 `~/.cache/seconded/models/llm/`（GGUF）与 `~/.cache/seconded/llama/`（运行时）。企业网络重新签署 HTTPS 导致的证书错误（self-signed certificate in certificate chain）会自动改走操作系统证书库信任；显式设置 `SSL_CERT_FILE` 始终优先。

## 安全

> [!IMPORTANT]
> Seconded 默认**不启用认证** — 在你自己的可信局域网里这正是设计初衷：打开页面就能录音。如果你的网络可被他人访问，请先启用共享访问令牌再对外暴露。

```bash
python server.py --auth-token "$(openssl rand -hex 16)"   # 或：export SECONDED_TOKEN=***
```

设置令牌后，每个请求都必须携带：浏览器会看到样式化的登录页（cookie 保持 30 天）；脚本可传 `X-Seconded-Token: ***`、`Authorization: Bearer *** 或 `?token=***（用于 SSE）。错误令牌返回 401；比较采用恒定时间算法。systemd 可在服务单元中添加 `Environment=SECONDED_TOKEN=...`。

> [!WARNING]
> 服务器绑定 `0.0.0.0`（局域网其他设备需要）。即使有令牌，也建议用隧道（WireGuard、Tailscale）而不是向互联网端口转发。自签名根 CA 每次安装独立生成，永不离开你的机器。

## 帮助与文档
[疑难排查（英文）](docs/TROUBLESHOOTING.md) · [贡献指南（英文）](.github/CONTRIBUTING.md) ·
[更新日志（英文）](CHANGELOG.md) · [安全策略](SECURITY.md) ·
[报告 Bug](https://github.com/yyd330/seconded/issues/new?template=bug_report.yml)

## 许可证
Seconded 采用 **MIT 许可证**（见 [LICENSE](LICENSE)）。你可以自由使用、复制、修改、合并、发布、分发、再许可和/或销售本软件的副本 — 包括商业用途 — 只需保留原始版权声明和本许可声明。仓库自带的 `samples/*.wav` 是为本项目生成的合成（文本转语音）音频，采用相同条款分发。

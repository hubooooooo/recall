#!/usr/bin/env bash
# Install Recall's local tools on this Mac without Homebrew or admin rights.
# Safe to re-run: every step is skipped when already done. Validated in V2–V4
# (docs/第二大脑-验证报告.md).
#
#   bash scripts/recall_setup.sh                       # default: API-first setup, no local models
#   bash scripts/recall_setup.sh --with-local-whisper  # + whisper.cpp: free local transcription
#   bash scripts/recall_setup.sh --with-local-models   # + whisper.cpp and Ollama (optional channels)
#
# Default installs into ~/RecallData (override with RECALL_DATA_ROOT, in the environment or .env):
#   bin/ffmpeg        PyPI imageio-ffmpeg prebuilt arm64 binary
# and into the project .venv: requirements.txt + requirements-brain.txt + Playwright Chromium.
#
# --with-local-whisper additionally installs:
#   bin/whisper-cli   whisper.cpp built from source with Metal (needs Xcode command line tools)
#   models/           ggml-large-v3-turbo-q5_0.bin (574 MB)
# --with-local-models (or RECALL_WITH_LOCAL_MODELS=1) installs that and:
#   bin/ollama        official GitHub release; bge-m3 (1.2 GB) in ollama-models/
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA="${RECALL_DATA_ROOT:-$(sed -n 's/^RECALL_DATA_ROOT=//p' "$ROOT/.env" 2>/dev/null | tail -1 || true)}"
DATA="${DATA:-$HOME/RecallData}"
DATA="${DATA/#\~/$HOME}"
BIN="$DATA/bin"
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
mkdir -p "$BIN" "$DATA/opt" "$DATA/models" "$DATA/tmp"
step() { printf '\n== %s\n' "$*"; }

LOCAL_WHISPER=0
LOCAL_MODELS=0
[ "${RECALL_WITH_LOCAL_MODELS:-}" = "1" ] && LOCAL_MODELS=1
for arg in "$@"; do
  case "$arg" in
    --with-local-whisper) LOCAL_WHISPER=1 ;;
    --with-local-models) LOCAL_MODELS=1 ;;
    *) echo "未知参数：$arg（可用：--with-local-whisper、--with-local-models）" >&2; exit 2 ;;
  esac
done
[ "$LOCAL_MODELS" = 1 ] && LOCAL_WHISPER=1

step "Python 环境（.venv）"
if [ ! -x "$ROOT/.venv/bin/python" ]; then "$UV" venv "$ROOT/.venv" -p 3.12; fi
"$UV" pip install -q -p "$ROOT/.venv" -r "$ROOT/requirements.txt" -r "$ROOT/requirements-brain.txt" -c "$ROOT/requirements.lock"
"$ROOT/.venv/bin/python" -m playwright install chromium

step "ffmpeg（独立工具环境）"
if [ ! -x "$BIN/ffmpeg" ]; then
  [ -x "$DATA/tools-venv/bin/python" ] || "$UV" venv "$DATA/tools-venv" -p 3.12 -q
  "$UV" pip install -q -p "$DATA/tools-venv" imageio-ffmpeg
  ln -sf "$("$DATA/tools-venv/bin/python" -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')" "$BIN/ffmpeg"
fi
"$BIN/ffmpeg" -version | head -1

if [ "$LOCAL_WHISPER" = 1 ]; then
  step "whisper.cpp（Metal，可选的本地转写）"
  if [ ! -x "$BIN/whisper-cli" ]; then
    [ -x "$BIN/cmake" ] || {
      [ -x "$DATA/tools-venv/bin/python" ] || "$UV" venv "$DATA/tools-venv" -p 3.12 -q
      "$UV" pip install -q -p "$DATA/tools-venv" cmake
      ln -sf "$DATA/tools-venv/bin/cmake" "$BIN/cmake"
    }
    [ -d "$DATA/opt/whisper.cpp" ] || git clone -q --depth 1 https://github.com/ggml-org/whisper.cpp "$DATA/opt/whisper.cpp"
    (cd "$DATA/opt/whisper.cpp" && PATH="$BIN:$PATH" cmake -B build -DGGML_METAL=ON -DWHISPER_BUILD_TESTS=OFF \
       -DCMAKE_BUILD_TYPE=Release >/dev/null && PATH="$BIN:$PATH" cmake --build build -j 8 --target whisper-cli >/dev/null)
    ln -sf "$DATA/opt/whisper.cpp/build/bin/whisper-cli" "$BIN/whisper-cli"
  fi
  MODEL="$DATA/models/ggml-large-v3-turbo-q5_0.bin"
  if [ ! -s "$MODEL" ]; then
    curl -fL --retry 3 -o "$MODEL.part" https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin
    mv "$MODEL.part" "$MODEL"
  fi
  ls -la "$MODEL" | awk '{print "模型", $5, "bytes"}'
fi

if [ "$LOCAL_MODELS" = 1 ]; then
  step "Ollama + bge-m3（可选的本地向量）"
  if [ ! -x "$BIN/ollama" ]; then
    curl -fL --retry 3 -o "$DATA/opt/ollama-darwin.tgz" https://github.com/ollama/ollama/releases/latest/download/ollama-darwin.tgz
    mkdir -p "$DATA/opt/ollama" && tar -xzf "$DATA/opt/ollama-darwin.tgz" -C "$DATA/opt/ollama" && rm "$DATA/opt/ollama-darwin.tgz"
    ln -sf "$DATA/opt/ollama/ollama" "$BIN/ollama"
  fi
  export OLLAMA_MODELS="$DATA/ollama-models" OLLAMA_HOST=127.0.0.1:11434
  if ! curl -s --noproxy '*' http://127.0.0.1:11434/api/version >/dev/null; then
    nohup "$BIN/ollama" serve >"$DATA/ollama.log" 2>&1 &
    sleep 3
  fi
  for i in 1 2 3; do "$BIN/ollama" pull bge-m3 && break; sleep 5; done   # the CDN sometimes drops; pull resumes
fi

step "完成"
if [ "$LOCAL_MODELS" = 1 ]; then
  echo "本地模型已就绪。下一步：编辑 .env（模型走中转站或本机通道均可），然后 python scripts/recall_pair.py --init、python scripts/recall_login.py、python scripts/recall_doctor.py"
else
  echo "下一步：编辑 .env，配置中转站的地址和 key（LLM_CONFIG_FILE、RELAY_API_KEY，语音转写填 RECALL_STT_*），"
  echo "然后 python scripts/recall_pair.py --init、python scripts/recall_login.py、python scripts/recall_doctor.py"
  [ "$LOCAL_WHISPER" = 1 ] && echo "本地转写已就绪：没有字幕的视频先在本机转写，云端转写兜底。" \
    || echo "本地转写是可选的（不花 API 费用）：bash scripts/recall_setup.sh --with-local-whisper；要连本地向量一起装用 --with-local-models"
fi

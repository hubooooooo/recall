#!/usr/bin/env bash
# Install Recall's local tools on this Mac without Homebrew or admin rights.
# Safe to re-run: every step is skipped when already done. Validated in V2–V4
# (docs/第二大脑-验证报告.md).
#
#   bash scripts/recall_setup.sh
#
# Installs into ~/RecallData (override with RECALL_DATA_ROOT):
#   bin/ffmpeg        PyPI imageio-ffmpeg prebuilt arm64 binary
#   bin/whisper-cli   whisper.cpp built from source with Metal (needs Xcode command line tools)
#   bin/ollama        official GitHub release; models in ollama-models/
#   models/           ggml-large-v3-turbo-q5_0.bin (574 MB), bge-m3 via Ollama (1.2 GB)
# and into the project .venv: requirements.txt + requirements-brain.txt + Playwright Chromium.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA="${RECALL_DATA_ROOT:-$HOME/RecallData}"
BIN="$DATA/bin"
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
mkdir -p "$BIN" "$DATA/opt" "$DATA/models" "$DATA/tmp"
step() { printf '\n== %s\n' "$*"; }

step "Python 环境（.venv）"
if [ ! -x "$ROOT/.venv/bin/python" ]; then "$UV" venv "$ROOT/.venv" -p 3.12; fi
"$UV" pip install -q -p "$ROOT/.venv" -r "$ROOT/requirements.txt" -r "$ROOT/requirements-brain.txt" -c "$ROOT/requirements.lock"
"$ROOT/.venv/bin/python" -m playwright install chromium

step "ffmpeg 和 cmake（独立工具环境）"
if [ ! -x "$BIN/ffmpeg" ] || [ ! -x "$BIN/cmake" ]; then
  [ -x "$DATA/tools-venv/bin/python" ] || "$UV" venv "$DATA/tools-venv" -p 3.12 -q
  "$UV" pip install -q -p "$DATA/tools-venv" imageio-ffmpeg cmake
  ln -sf "$("$DATA/tools-venv/bin/python" -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')" "$BIN/ffmpeg"
  ln -sf "$DATA/tools-venv/bin/cmake" "$BIN/cmake"
fi
"$BIN/ffmpeg" -version | head -1

step "whisper.cpp（Metal）"
if [ ! -x "$BIN/whisper-cli" ]; then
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

step "Ollama + bge-m3"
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

step "完成"
echo "下一步：python scripts/recall_pair.py --init，然后 python scripts/recall_login.py，最后 python scripts/recall_doctor.py"

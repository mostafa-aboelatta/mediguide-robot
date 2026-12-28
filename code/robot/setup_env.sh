#!/bin/bash
# One-time set-up on the Jetson: MediGuide's own Python 3.11, apart from everything else.
#
# Everything goes into ~/mediguide: the uv tool (bin/), Python 3.11 (python/), its packages
# (.venv/) and uv's download cache (.cache/). No sudo, no apt, the system's Python 2.7/3.6 and
# ROS are not touched. To undo it all: rm -rf ~/mediguide/bin ~/mediguide/python ~/mediguide/.venv ~/mediguide/.cache
#
#     bash ~/mediguide/robot/setup_env.sh          (again after requirements-jetson.txt changes)
set -e
HOME_DIR="$HOME/mediguide"
UV_VERSION=0.13.14
export UV_PYTHON_INSTALL_DIR="$HOME_DIR/python" UV_CACHE_DIR="$HOME_DIR/.cache/uv"
UV="$HOME_DIR/bin/uv"

if [ ! -x "$UV" ]; then
    echo "== getting uv $UV_VERSION (one file, about 18 MB)"
    url="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-aarch64-unknown-linux-musl.tar.gz"
    tmp=$(mktemp -d)
    curl -fsSL -o "$tmp/uv.tgz" "$url"
    curl -fsSL -o "$tmp/uv.tgz.sha256" "$url.sha256"
    echo "$(cut -d' ' -f1 "$tmp/uv.tgz.sha256")  $tmp/uv.tgz" | sha256sum -c -   # stop if the download is not the real one
    tar -xzf "$tmp/uv.tgz" -C "$tmp"
    mkdir -p "$HOME_DIR/bin"
    cp "$tmp/uv-aarch64-unknown-linux-musl/uv" "$UV"
    rm -rf "$tmp"
fi

echo "== Python 3.11 (same as the laptop)"
"$UV" python install --no-bin 3.11     # no shortcut in ~/.local/bin
[ -x "$HOME_DIR/.venv/bin/python" ] || "$UV" venv --python 3.11 "$HOME_DIR/.venv"

echo "== packages"
# --no-build: only ready-made packages, nothing is compiled on the Jetson.
"$UV" pip install --python "$HOME_DIR/.venv/bin/python" --no-build -r "$HOME_DIR/robot/requirements-jetson.txt"
"$HOME_DIR/.venv/bin/python" --version
echo "== done: $HOME_DIR/.venv"

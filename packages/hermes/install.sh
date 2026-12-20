#!/bin/sh
# Hermes 1.0.8 requires an editable install under Python 3.14.
set -eu
root=${1:?Specify a dedicated Hermes install directory}
revision=a6a705983d77be85fa50121eb5f7768f4f6c321d
mkdir -p "$root/source"
curl -fsSL --retry 3 "https://codeload.github.com/NousResearch/hermes-agent/tar.gz/$revision" -o "$root/source.tar.gz"
tar -xzf "$root/source.tar.gz" --strip-components=1 -C "$root/source"
rm "$root/source.tar.gz"
uv venv --python 3.14 "$root/runtime"
uv pip install --python "$root/runtime/bin/python" -e "$root/source"

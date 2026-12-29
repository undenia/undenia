#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Install Open WebUI in an environment of its own, beside the undenia package.
#
#   e2e/install_open_webui.sh lowest|tested|latest DEST_DIR
#
# Prints the path of the open-webui command. lowest and tested come from
# e2e/open-webui-versions.txt; latest is the newest release on PyPI. torch is left
# out: Open WebUI needs it only to compute embeddings itself. Needs uv.
set -euo pipefail

which=${1:?usage: install_open_webui.sh lowest|tested|latest DEST_DIR}
dest=${2:?usage: install_open_webui.sh lowest|tested|latest DEST_DIR}
here=$(cd "$(dirname "$0")" && pwd)

case "$which" in
  lowest | tested) spec="open-webui==$(awk -v n="$which" '$1 == n { print $2 }' "$here/open-webui-versions.txt")" ;;
  latest) spec="open-webui" ;;
  *)
    echo "unknown version set: $which" >&2
    exit 2
    ;;
esac

uv venv -q --clear --python 3.12 "$dest"
echo 'torch ; sys_platform == "never"' >"$dest/without-torch.txt"
uv pip install -q --python "$dest/bin/python" --override "$dest/without-torch.txt" \
  "$spec" "$here/../../../sdks/python"
"$dest/bin/python" -c 'from importlib.metadata import version; print("open-webui", version("open-webui"))' >&2
echo "$dest/bin/open-webui"

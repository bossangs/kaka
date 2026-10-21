#!/bin/sh
# Requires Python 3 standard library and curl >= 7.76. No PHP required.
set -eu
umask 077
if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then
  echo '用法：sh examples/signed-request.sh METHOD /api/v1/path [请求体JSON文件]' >&2
  exit 2
fi
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
CFG=$(mktemp)
trap 'rm -f "$CFG"' EXIT HUP INT TERM
python3 "$SCRIPT_DIR/make_curl_config.py" "$@" > "$CFG"
# --disable must be first: ignore user curlrc which could enable redirects.
curl --disable --config "$CFG"
printf '\n'

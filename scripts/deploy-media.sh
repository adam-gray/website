#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

usage() {
    echo "usage: $0 user@host:/path/to/website" >&2
    echo "   or: VPS_TARGET=user@host:/path/to/website $0" >&2
    echo
    echo "Syncs ./media/ to the VPS website checkout. The nginx container" >&2
    echo "bind-mounts ./media at /usr/share/nginx/html/media, so copied files" >&2
    echo "are served immediately without restarting Docker." >&2
}

target="${1:-${VPS_TARGET:-}}"
if [ -z "$target" ]; then
    usage
    exit 2
fi
case "$target" in
    *:*) ;;
    *)
        echo "error: target must look like user@host:/path/to/website" >&2
        usage
        exit 2
        ;;
esac

if [ ! -d media/photos ]; then
    echo "error: media/photos not found; run scripts/build-gallery.py first" >&2
    exit 1
fi

remote_host="${target%%:*}"
remote_dir="${target#*:}"
remote_dir="${remote_dir%/}"

if command -v rsync >/dev/null 2>&1; then
    rsync -avz --delete --exclude '.DS_Store' media/ "${remote_host}:${remote_dir}/media/"
    echo "synced media/ to ${remote_host}:${remote_dir}/media/"
else
    echo "rsync not found; falling back to scp (existing extra remote files will not be removed)"
    ssh "$remote_host" "mkdir -p '${remote_dir}/media'"
    scp -r media/. "${remote_host}:${remote_dir}/media/"
    echo "copied media/ to ${remote_host}:${remote_dir}/media/"
fi

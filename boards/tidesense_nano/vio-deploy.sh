#!/bin/sh
set -eu

archive=$1
install=$2
stage=$3
format=$4
trap 'rm -rf -- "$stage"' EXIT
mountpoint -q "${install%/*}"
exec 9>/run/tide-configurator-nano-vio.lock
flock -x 9
for proc in /proc/[0-9]*; do
    if [ "$(readlink "$proc/exe" 2>/dev/null)" = "$install/bin/openvins_mono_fp32_live" ]; then
        echo 'Stop OpenVINS before deploying' >&2
        exit 1
    fi
done
case "$format" in
    tar) tar -xf "$archive" -C "$stage" ;;
    gz) tar -xzf "$archive" -C "$stage" ;;
    *) exit 2 ;;
esac
candidate=$stage/${install##*/}
[ -x "$candidate/run-board.sh" ] && [ -x "$candidate/bin/openvins_mono_fp32_live" ] &&
    [ -x "$candidate/live/bin/openvins-camera-worker" ] && [ -x "$candidate/ros2/pose-publisher" ]
(cd "$candidate" && sha256sum -c SHA256SUMS >/dev/null)
backup=
if [ -e "$install" ]; then
    backup=$(mktemp -d "${install}.backup.XXXXXXXX")
    rmdir "$backup"
    mv -- "$install" "$backup"
fi
if ! mv -- "$candidate" "$install"; then
    if [ -n "$backup" ]; then mv -- "$backup" "$install"; fi
    echo 'OpenVINS installation failed' >&2
    exit 1
fi
if [ -n "$backup" ]; then printf 'backup %s\n' "$backup"; fi

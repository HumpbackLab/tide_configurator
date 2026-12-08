#!/bin/sh
set -eu

install=$1
stage=$2
config=$install/config
exec 9>/run/tide-configurator-nano-vio.lock
flock -x 9
for proc in /proc/[0-9]*; do
    if [ "$(readlink "$proc/exe" 2>/dev/null)" = "$install/bin/openvins_mono_fp32_live" ]; then
        echo 'Stop OpenVINS and calibration recording first' >&2
        exit 1
    fi
done
test -x "$install/run-board.sh"
test -f "$config/estimator_config.yaml"
test -f "$stage/kalibr_imucam_chain.yaml"
test -f "$stage/kalibr_imu_chain.yaml"
cp "$config/estimator_config.yaml" "$stage/"
backup=$(mktemp -d "$install/.config-backup.XXXXXXXX")
rmdir "$backup"
mv "$config" "$backup"
if ! mv "$stage" "$config"; then
    mv "$backup" "$config"
    exit 1
fi
printf 'backup %s\n' "$backup"

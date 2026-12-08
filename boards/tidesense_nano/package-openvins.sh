#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 4 ]]; then
    echo "Usage: $0 CV610_BUNDLE ROS2_RUNTIME NANO_CALIBRATION OUTPUT.tar.gz" >&2
    exit 2
fi
bundle=$(realpath "$1")
ros2=$(realpath "$2")
config=$(realpath "$3")
output=$(realpath -m "$4")
work=$(mktemp -d "$(dirname "$output")/.nano-openvins.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT

release=$work/openvins
mkdir -p "$release/bin" "$release/config" "$release/live/bin" "$release/live/lib"
install -m 0755 "$bundle/run-board.sh" "$release/"
install -m 0755 "$bundle/bin/openvins_mono_fp32_live" "$release/bin/"
install -m 0755 "$bundle/live/bin/openvins-camera-worker" "$release/live/bin/"
cp -aL "$bundle/live/lib/tidesense-nano" "$release/live/lib/"
cp -aL "$bundle/live/"{libexec,share} "$release/live/"
cp -aL "$ros2" "$release/ros2"
install -m 0644 "$config/"{estimator_config,kalibr_imucam_chain,kalibr_imu_chain}.yaml "$release/config/"
if [[ -f "$config/camera.conf" ]]; then
    install -m 0644 "$config/camera.conf" "$release/config/"
fi
(
    cd "$release"
    find . -type f -print0 | sort -z | xargs -0 sha256sum > "$work/SHA256SUMS"
)
mv -- "$work/SHA256SUMS" "$release/SHA256SUMS"
tar -czf "$work/package.tar.gz" -C "$work" openvins
mv -- "$work/package.tar.gz" "$output"

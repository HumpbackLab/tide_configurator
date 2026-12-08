#!/bin/sh
set -eu

operation=$1
run=$2
install=${run%/*}
binary=$install/bin/openvins_mono_fp32_live
pidfile=/run/tide-configurator-nano-vio.pid

matches() {
    [ "$(readlink "/proc/$1/exe" 2>/dev/null)" = "$binary" ]
}

find_process() {
    if [ ! -x "$binary" ]; then echo stopped; return; fi
    if [ -r "$pidfile" ]; then
        read -r pid <"$pidfile" || pid=
        case "$pid" in ''|*[!0-9]*) ;; *)
            if matches "$pid"; then printf 'running %s\n' "$pid"; return; fi ;;
        esac
    fi
    for proc in /proc/[0-9]*; do
        pid=${proc##*/}
        if matches "$pid"; then printf 'external %s\n' "$pid"; return; fi
    done
    printf 'stopped\n'
}

if [ "$operation" = status ]; then find_process; exit; fi
exec 9>/run/tide-configurator-nano-vio.lock
flock -x 9
current=$(find_process)
case "$operation" in
    stop)
        if [ "$current" != stopped ]; then
            pid=${current#* }
            if matches "$pid"; then kill -TERM "$pid" 2>/dev/null || true; fi
            count=0
            while matches "$pid" && [ "$count" -lt 100 ]; do
                sleep 0.1
                count=$((count + 1))
            done
            if matches "$pid"; then echo "OpenVINS did not stop: $pid" >&2; exit 1; fi
        fi
        rm -f "$pidfile"
        echo stopped
        exit
        ;;
    start) ;;
    *) exit 2 ;;
esac

if [ "$current" != stopped ]; then echo "OpenVINS is already running: $current" >&2; exit 1; fi
config=$3
output=$4
camera_settings=$5
device_address=$6
host_address=$7
ROS_DOMAIN_ID=$8
if ! mountpoint -q "${install%/*}"; then
    echo "Mount the Nano SD card at ${install%/*}" >&2
    exit 1
fi
if [ ! -x "$run" ] || [ ! -x "$binary" ]; then
    echo "OpenVINS is not installed: $run" >&2
    exit 1
fi
[ -r "$config" ] || { echo "OpenVINS calibration is missing: $config" >&2; exit 1; }
if [ ! -r "${config%/*}/kalibr_imucam_chain.yaml" ] || [ ! -r "${config%/*}/kalibr_imu_chain.yaml" ]; then
    echo 'Apply the Nano camera and IMU calibration before starting OpenVINS' >&2
    exit 1
fi
case "$device_address$host_address" in
    *[!0-9a-fA-F.:]*) echo 'Invalid DDS address' >&2; exit 1 ;;
esac
mkdir -p "$output"
cat >"$output/cyclonedds.xml" <<EOF
<CycloneDDS><Domain>
  <Internal><MultipleReceiveThreads>false</MultipleReceiveThreads></Internal>
  <General>
    <Interfaces><NetworkInterface address="$device_address"/></Interfaces>
    <AllowMulticast>false</AllowMulticast>
    <MaxMessageSize>1400B</MaxMessageSize><FragmentSize>1200B</FragmentSize>
  </General>
  <Discovery><ParticipantIndex>auto</ParticipantIndex>
    <Peers><Peer Address="$host_address"/></Peers>
  </Discovery>
</Domain></CycloneDDS>
EOF
export ROS_DOMAIN_ID CYCLONEDDS_URI="file://$output/cyclonedds.xml"
export OPENVINS_ROS2=1 OPENVINS_BACKEND=mixed OPENVINS_CONFIG_DIR="${config%/*}"
unset OPENVINS_CAMERA_CONFIG
if [ -f "$camera_settings" ]; then export OPENVINS_CAMERA_CONFIG="$camera_settings"; fi
nohup setsid sh "$run" live configurator 0 >"$output/vio.log" 2>&1 </dev/null 9>&- &
pid=$!
printf '%s\n' "$pid" >"$pidfile"
sleep 1
if matches "$pid"; then printf 'running %s\n' "$pid"; exit 0; fi
rm -f "$pidfile"
tail -n 10 "$output/vio.log" "$output/configurator-live.log" >&2 || true
echo 'OpenVINS exited during startup' >&2
exit 1

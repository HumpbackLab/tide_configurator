#!/bin/sh
set -eu

action=$1
run=$2
folder=$3
id=$4
install=${run%/*}
binary=$install/bin/openvins_mono_fp32_live
pidfile=/run/tide-nano-capture-$id.pid
log=$folder.log

matches() {
    [ "$(readlink "/proc/$1/exe" 2>/dev/null)" = "$binary" ] || return 1
    tr '\000' '\n' <"/proc/$1/cmdline" | grep -Fxq -- "$folder"
}

case "$action" in
    start)
        seconds=$5
        settings=$6
        mountpoint -q "${install%/*}" || { echo 'Mount the Nano SD card first' >&2; exit 1; }
        if [ ! -x "$run" ] || [ ! -x "$binary" ]; then
            echo 'Install the Nano OpenVINS package first' >&2
            exit 1
        fi
        if ! grep -q -- '--record' "$run"; then echo 'Update the Nano OpenVINS package to record calibration data' >&2; exit 1; fi
        exec 9>/run/tide-configurator-nano-vio.lock
        flock -x 9
        mkdir -p "${folder%/*}"
        test ! -e "$folder"
        unset OPENVINS_CAMERA_CONFIG
        if [ -f "$settings" ]; then export OPENVINS_CAMERA_CONFIG="$settings"; fi
        nohup setsid sh "$run" record "$folder" "$seconds" "$id" >"$log" 2>&1 </dev/null 9>&- &
        pid=$!
        printf '%s\n' "$pid" >"$pidfile"
        for _ in 1 2 3 4 5 6 7 8 9 10; do
            if matches "$pid"; then exit 0; fi
            if [ ! -d "/proc/$pid" ]; then break; fi
            sleep 0.1
        done
        rm -f "$pidfile"
        tail -n 8 "$log" >&2
        echo 'Nano capture failed to start' >&2
        exit 1
        ;;
    status|stop)
        pid=$(cat "$pidfile" 2>/dev/null || true)
        case "$pid" in ''|*[!0-9]*) pid=0 ;; esac
        if [ "$action" = stop ]; then
            if matches "$pid"; then kill -TERM "$pid" 2>/dev/null || true; fi
        elif matches "$pid" || { [ ! -d "$folder" ] && [ -d "/proc/$pid" ]; }; then
            printf 'recording\n'
            if [ -f "$folder/progress" ]; then cat "$folder/progress"; else echo '0 0'; fi
        elif [ -f "$folder/COMPLETE" ]; then
            rm -f "$pidfile"
            printf 'complete\n'
            cat "$folder/progress"
        else
            rm -f "$pidfile"
            printf 'failed\n'
            tail -n 1 "$log" 2>/dev/null || true
        fi
        ;;
    *) exit 2 ;;
esac

#!/bin/sh
# One IIO stream per SSH channel. A heartbeat also bounds cleanup after a lost link.
set -eu
case "$1" in
    gyro) channel=in_anglvel ;;
    accel) channel=in_accel ;;
    *) exit 2 ;;
esac
fail() { echo "$*" >&2; exit 1; }
for device in /sys/bus/iio/devices/iio:device*; do
    [ "$(cat "$device/name")" = "lsm6dso_$1" ] || continue
    cd "$device"
    exec 9<"/dev/${device##*/}"
    flock -n 9 || fail "$1 正被其他程序占用"
    [ "$(cat buffer/enable)" = 0 ] || fail "$1 缓冲区正在使用"
    clock=$(cat current_timestamp_clock)
    rate=$(cat sampling_frequency)
    length=$(cat buffer/length)
    watermark=$(cat buffer/watermark)
    scale=$(cat "${channel}_scale")
    changed=
    reader=
    cleanup() {
        set +e
        if [ -n "$reader" ]; then
            kill "$reader" 2>/dev/null
            wait "$reader" 2>/dev/null
        fi
        echo 0 >buffer/enable
        for path in $changed; do echo 0 >"$path"; done
        echo "$watermark" >buffer/watermark
        echo "$length" >buffer/length
        echo "$rate" >sampling_frequency
        echo "$clock" >current_timestamp_clock
    }
    trap cleanup EXIT
    trap 'exit 1' HUP INT TERM
    echo monotonic >current_timestamp_clock
    echo 208 >sampling_frequency
    index=0
    for axis in "${channel}_x" "${channel}_y" "${channel}_z" in_timestamp; do
        path=scan_elements/$axis
        type='le:s16/16>>0'
        if [ "$index" = 3 ]; then type='le:s64/64>>0'; fi
        [ "$(cat "${path}_index")" = "$index" ] && [ "$(cat "${path}_type")" = "$type" ] ||
            fail "不支持的 IIO 布局 $axis"
        if [ "$(cat "${path}_en")" = 0 ]; then
            changed="$changed ${path}_en"
            echo 1 >"${path}_en"
        fi
        index=$((index + 1))
    done
    echo 512 >buffer/length
    echo 1 >buffer/watermark
    echo 1 >buffer/enable
    echo "$scale"
    cat <&9 &
    reader=$!
    while read -r -t 12 heartbeat && [ "$heartbeat" = keep ]; do
        kill -0 "$reader" || fail "$1 采集已中断"
    done
    exit 0
done
fail "找不到 LSM6DSO $1"

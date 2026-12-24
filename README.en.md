# TideConfigurator

[简体中文](README.md) | English

TideConfigurator is a TideSense configuration tool that runs on your computer.
Stereo TideSense (SG2002) supports preview, recording, calibration, and SchurVINS management.
TideSense Nano (Hi3516CV610) supports monocular preview, camera and IMU recording, calibration, and OpenVINS management.

## Features

- Preview stereo images live, record datasets, and download recordings.
- Keep previewing the available camera if one side stops producing frames, with the missing side marked. Recording requires both cameras.
- Set the device's automatic exposure limit for the next preview, recording, or VIO session.
- Display an AprilGrid calibration target in the browser and use its measured dimensions to calibrate wide-angle or fisheye cameras and the IMU.
- Inspect calibration results, download reports and `schurvins.yaml`, or apply the configuration directly to the device.
- Upload a SchurVINS release package, start and stop VIO, and view the SHA-256 of the current configuration.
- Share ROS 2 pose, stereo JPEG and serial MAVLink settings between manual VIO and boot.
- View the live ROS 2 3D trajectory, stereo images, tracking status, and device CPU usage on the VIO page.
- Preview [simulated stereo events](#simulated-stereo-event-preview) at 50 or 210 fps.

## Requirements

- Computer: Linux, Python 3.10+, and Node.js 22.12+. Live VIO trajectories also require ROS 2 and `rclpy`; calibration requires Podman.
- Device: SSH enabled. Stereo preview and recording require a recent `tidesense_record`.
  For stereo preview and recording downloads, the browser must be able to reach the device.
- Deploy VIO with the matching release package. The stereo board uses SchurVINS and the Nano uses ARMv7 OpenVINS.

TideConfigurator includes its own calibration code and does not require the SG2002 SDK at runtime.
Device program paths are configured in [`boards/tidesense/board.conf`](boards/tidesense/board.conf).

## Install and start

Run these commands from the TideConfigurator project root:

```sh
python3 -m pip install -r requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
./run.sh
```

`run.sh` uses `python3` from the current `PATH`. If you want a virtual environment, create and activate
one wherever you prefer, then install the dependencies into your chosen Python environment.

On first connection, TideConfigurator saves the SSH host key in `~/.ssh/known_hosts`.
If the key changes, the connection is rejected and the new fingerprint is shown.
After verifying that the device was reflashed or replaced, check the address in **Connect device**,
select **Forget SSH key**, then reconnect manually. This also removes the command-line SSH
entry for that address and port.

On startup, the interface uses the browser’s preferred language. Chinese locales use Simplified Chinese. All other locales, including unknown ones, use English. Select **中文** or **English** in the upper right to switch languages while keeping your connection and form entries. Reloading the page restores the browser language preference.

Open <http://127.0.0.1:8765>, select the board type, and enter the device's SSH address and credentials.
Node.js is only used to build the frontend. A frontend build is optional when using the frontend
development server or running only the API. Before running calibration for the first time, run:

```sh
./calibration/environment/build.sh
```

## TideSense Nano

Select **TideSense Nano** in the connection dialog. The default address is `192.168.123.98`.
An SSH-enabled Nano firmware can report its kernel version, available space on the SD card, and missing LSM6DSO devices. Hover over the image sync status to check the OV9281 kernel driver binding.

Nano preview and recording share `/usr/bin/tidesense_record` built from `scripts/dataset`. Install a version that supports the `start` and `stop` commands.
After installing the board package, start preview from the setup panel on either the Camera Calibration or Dataset Capture page. Disconnecting the device or starting VIO closes the preview. Preview
uses the existing SSH session and MJPEG protocol.

Settings lets you cap exposure (10–50000 µs, default 500 µs), rotate the image by 180°, and reboot the Nano. The SD card stores the settings in `/mnt/sdcard/openvins/config/camera.conf`. The single camera uses `left_inverted=1` for rotation. Changes take effect on the next capture session. If preview is active, disconnect, reconnect, and start preview again. Use a calibration that matches the image orientation.

- `--session --socket PATH --http-token TOKEN --width 640 --height 400` starts a session.
- `--relay PATH` forwards newline-delimited JSON commands. `status` returns `ok`, `state: "preview"`,
  and `preview_port`. Once a frame arrives, status also includes `sequence`, `width`, `height`, and
  `camera_mask: 1`. `close` stops the session and releases the camera.
- The device serves the single-camera MJPEG stream at `GET /<TOKEN>/stream.mjpg`.
  TideConfigurator relays it to the browser on the same origin.

Use the Nano VIO page to deploy, start, and stop live OpenVINS and subscribe to the native ROS 2 pose and tracking topics. Starting VIO closes camera preview. The Nano kernel needs LSM6DSO IIO and IMU-triggered FSIN support.

Build the live `bundle/` and `ros2/` runtime following the Nano SDK's OpenVINS README. Pass `-` to package the recorder and estimator defaults before the first calibration. To deploy an existing calibration, pass the extracted OpenVINS calibration directory instead. It may also include `estimator_config.yaml` and `camera.conf`.

```sh
bash boards/tidesense_nano/package-openvins.sh /path/to/bundle /path/to/ros2 \
    - /path/to/nano-openvins.tar.gz
```

At boot, `S93sdcard` mounts the Nano's SD card at `/mnt/sdcard`. TideConfigurator deploys OpenVINS to `/mnt/sdcard/openvins`. The recorder reports the available preview and recording resolutions. Select the OV9281's native 640×400 mode for calibration with live OpenVINS. On the calibration page, measure the AprilGrid span and record the camera and IMU while moving the board through different viewpoints. As on TideSense, start the preview, check the image, then start recording. Stop manually or wait for the timer to expire. Preview runs at about 2 fps during capture and returns to about 5 fps after capture. TideConfigurator detects the mounted SD card and saves images and IMU samples under `tide-configurator/`, using a separate directory for each calibration recording. Retrieve the session and provide measured LSM6DSO IMU-noise parameters to run monocular Kalibr calibration and camera–IMU calibration.

Review the reports and download `openvins-calibration.zip`, or stop VIO and apply the result from the calibration history. The archive contains the OpenVINS camera and IMU chains along with any camera settings used to capture the session. Releases and VIO logs go under `openvins/` on the SD card. Load the host's ROS 2 environment to view the live trajectory.

### Stationary IMU calibration (Allan deviation)

1. Connect the Nano and stop VIO and recording. Let the board reach a stable temperature on a vibration-free surface. Start sampling on the IMU Calibration tab. This closes preview and reserves the LSM6DSO gyroscope and accelerometer. No camera or SD card is needed.
2. A one-minute check can verify the curves. For calibration, [Kalibr recommends 15–24 hours of stationary data](https://github.com/ethz-asl/kalibr/wiki/IMU-Noise-Model). The default is 900 minutes. The first two seconds are discarded. Cancel before ten seconds of data or finish early for analysis afterwards. You can close the browser. Keep the computer awake, the service running and SSH connected.
3. Review both log-log plots, measured rates and axis fits. Download CSV curves or a JSON report. When all four parameters are available and neither motion nor clipping is detected, download `imu.yaml` or use the result in the current camera calibration form. Check the device identity before using a result. This does not change board settings.

Each stream uses its own IIO scale and median sample period. Overlapping Allan deviation windows never span gaps exceeding 20% of the median interval and each averaging time has at least ten disjoint pairs. Fits use `N/√τ` for white noise and `K√(τ/3)` for bias random walk. Kalibr receives the maximum estimate across XYZ for each coefficient. Short recordings may not resolve the random walk. This estimates noise only. Static offsets, scale factors and mounting orientation require separate calibration.

After at least one stationary hour, a sensor with three valid white-noise fits and no motion or clipping can use an effective bias walk for unresolved axes. The estimator uses at least five points in the last half-decade with τ ≥ 1 s and requires positive `K² = median(3 × (ADEV² − N²/τ) / τ)`. Thermal drift and other slow changes can contribute. The report and YAML flag provisional models. The [LSM6DSO example](calibration/lsm6dso.yaml) uses a 65-minute recording from one Nano and includes a 10× multiplier on all four noise coefficients for VIO. The Allan page exports unscaled values.

Raw data use about 24 MB/hour under `data/imu-allan/<run ID>/` on the computer. Each 16-byte scan in `gyro.bin` and `accel.bin` contains three little-endian signed 16-bit axes, two padding bytes and a little-endian signed 64-bit monotonic timestamp in nanoseconds. `scales.json` stores the multipliers for rad/s and m/s².

## Stereo usage

1. Connect to the device and start preview. Record and download data on the data recording page, or start calibration from an existing recording.
2. For calibration, display the AprilGrid on screen. Measure the **distance between the outer edges** of the leftmost and rightmost black squares with a ruler and enter it on the page. Keep the displayed target size unchanged during recording, and move the device to capture images at different distances and angles.
3. Import measured IMU noise parameters, select a wide-angle or fisheye lens model, and start calibration. When it finishes, download the results or apply `schurvins.yaml` to the device.
4. On the VIO deployment page, upload a SchurVINS release package using native ROS 2 DDS. Start VIO to view its live trajectory and CPU usage.

Stereo calibration takes the per-axis median of Kalibr’s optimized bias curves at valid IMU sample times. `dataset-imu.yaml` records accelerometer (m/s²) and gyroscope (rad/s) measurement biases and the sample count. In `schurvins.yaml`, `accel_offset` and `gyro_offset` already include the correction sign and axis transforms. VIO estimates residual bias. Do not subtract these biases again at capture time. For older results without biases, rerun calibration on the original recording. Check stationary and rotating trajectories on the same device.

SchurVINS uses native ROS 2 DDS by default and publishes `/tidesense/pose` and `/tidesense/tracking`.
The configurator subscribes directly on the computer; the device and computer must use the same ROS domain
and be able to discover each other. The browser receives trajectories over a local WebSocket, without
connecting directly to ROS 2. CPU usage is read from the device's `/proc/stat` and updated once per second.

With ROS 2 VIO messages enabled, updated stereo firmware uses multicast discovery on the USB network
and sends poses and images over unicast. Once VIO starts at boot, subscribers can connect without
running TideConfigurator or specifying a DDS peer IP. Match the `ROS_DOMAIN_ID` used when saving
the settings (default 0).

TideConfigurator selects the host interface from the SSH connection. It defaults to Cyclone DDS
and preserves explicit `RMW_IMPLEMENTATION` and `CYCLONEDDS_URI` settings. On older kernels without
IPv4 multicast, the launcher uses the saved unicast addresses. Nano continues to use unicast discovery.

Use Settings to select UVC, VIO, or None for the next boot. UVC defaults
to 640×400 at 40 fps and uses the right sensor as the sync master.
The Settings page can reboot the connected device and automatically reconnect.
To free the cameras for preview, recording, or manual VIO, stop the current UVC
session from the same page and wait for the USB network to reconnect.

Choose outputs on the VIO page. Save VIO Configuration writes them to the device without starting VIO.
Start VIO also saves before launching. Select VIO in Settings → Startup to run it at boot.
Both starts read `/mnt/data/tide-configurator/startup.conf`, including existing boot output settings.
An unconfigured device sends only ROS 2 poses and tracking status.

Stereo devices require updated copies of `/etc/init.d/S99z_tidesense_startup` and `/usr/bin/start-vio.sh`.
Both the manual `start-vio` command and the boot `start` command use the same launcher.

- Turning off ROS 2 VIO messages also clears and disables stereo images. The live trajectory and image previews require ROS 2.
- Serial MAVLink can run alone or alongside ROS 2. Deploy SchurVINS with `output_frame` support before selecting FRD or FLU.
- ROS 2 and MAVLink share one mounting rotation and output frame. Choose FRD (forward, right, down, recommended for PX4) or FLU (forward, left, up). ROS 2 uses `odom_frd` or `odom_flu` respectively. Local X follows the horizontal projection of the first valid vehicle heading and stays fixed. The configurator preserves `/mnt/data/tide-configurator/mavlink.yaml`.
- The initial selection is FLU. Choose where the lenses point and which way the long edge with the USB port and SD card slot faces. Left and right refer to the vehicle's own sides. The board drawing shows the lens face. These two selections cover 24 mounting orientations. You can also enter roll, pitch and yaw in degrees. Mounting angles always use vehicle FRD and stay fixed when switching the output frame.
- With the default image orientation and the lenses facing forward, the connector edge pointing up, right, down or left corresponds to a roll of 0°, 90°, 180° or −90° respectively. For downward-facing lenses with the connector edge toward the nose, use `[0, -90, 0]`. The configurator accounts for image inversion. After changing inversion, use a matching calibration and check the mounting directions again.
- Saving or starting VIO writes the mounting angles and output frame to the device for future starts. The browser keeps pending edits to these fields per device across reloads and discards them if the device settings for either field change.
- Connect U10 (`/dev/ttyS1`) and match the baud rate and system ID to PX4.

With `SCHUR_PREDICTION=0`, both outputs use the visual correction rate (approximately 20 Hz).
MAVLink 2 `ODOMETRY` velocity fields are NaN. Every received ROS 2 pose is written with its original timestamp
to `data/vio-trajectories/<session-id>.jsonl` on the computer, with no point limit. The VIO page can download
the full record for the current session. The browser draws the trajectory incrementally in chunks, retaining
all received points, and displays position XYZ in meters and Roll/Pitch/Yaw in degrees, converted from the
quaternion using the ZYX Euler convention. On manual starts, the device's `poses.csv` retains the estimator's visual correction
poses; the computer's JSONL file records the ROS 2 messages actually received.

When ROS 2 stereo images are enabled, the configurator passes `SCHUR_JPEG_QUALITY=49` to the device and publishes
`/tidesense/cam0/image_raw/compressed` and `/tidesense/cam1/image_raw/compressed` as JPEG
`CompressedImage` messages.
The default is 49 rather than 50 because the SG2002 encoder reserves 50 for a custom quantization table.
JPEG publishing has no rate limiter or drop queue, so a slow subscriber backpressures capture and VIO.

The stereo preview requires ROS 2 `sensor_msgs` on the computer. The VIO page shows the latest
image from each camera alongside the trajectory as frames arrive. Each view clears after two seconds
without a new frame. The trajectory returns to full width when neither camera is streaming.
Leaving the VIO page releases the image subscriptions while trajectory logging continues.

Before using live VIO trajectories, load your ROS 2 environment yourself (for example,
`source /opt/ros/<distro>/setup.bash`) and ensure that the current Python can import `rclpy`.
`run.sh` inherits your ROS domain, DDS implementation, and DDS configuration.
If host ROS 2 is unavailable, device-side VIO can still start; the page displays the trajectory subscription error.
Other features do not require a ROS 2 environment.
When started manually on the device, the native DDS version of SchurVINS publishes ROS 2 messages by
default; set `SCHUR_ROS=0` to disable publishing.

Calibration uses the `scale-misalignment` IMU model. Recordings and calibration results are saved in
the project's `data/` directory by default.
On the stereo board, camera settings are saved to `/mnt/data/tide-configurator/camera.conf`.
For example, `exposure_max_us=1200` caps exposure for preview, recording, and VIO at 1200 µs.
`left_inverted=1` and `right_inverted=1` independently rotate each OV9281 sensor image by 180°.
Inversion defaults to off. Changes take effect the next time capture starts.
VIO calibration must match the image orientation. The board configuration specifies the file path.

### Simulated stereo event preview

Choose 50 fps (auto exposure and light phase locking) or 210 fps (fixed exposure) in startup settings. Start the preview immediately or save the profile as the startup default.

## Board configuration

`boards/<board-type>/board.conf` defines the device address, camera count, and device-side program paths.
`boards/tidesense/` contains the stereo VIO scripts, and `boards/tidesense_nano/` contains the Nano profile.

Available environment variables:

| Variable | Purpose | Default |
| --- | --- | --- |
| `TIDE_PORT` | Local web server port | `8765` |
| `TIDE_WORKSPACE` | Local data directory | `./data` |
| `KALIBR_IMAGE` | Calibration container image | `localhost/tidesense-calibration:noetic` |
| `TIDE_FRONTEND_DIST` | Built frontend directory | `./frontend/dist` |

## Development

Run the backend with `./run.sh` and the frontend development server with `npm --prefix frontend run dev`.
Install the development dependencies and run the tests:

```sh
python3 -m pip install -r requirements-dev.txt
python3 -m pytest tests -q
```

## License

[GNU GPLv3](LICENSE) (`GPL-3.0-only`).

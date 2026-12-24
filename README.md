# TideConfigurator

简体中文 | [English](README.en.md)

TideConfigurator 是运行在电脑上的 TideSense 配置工具。SG2002 双目版支持预览、录制、标定和 SchurVINS 管理。Hi3516CV610 Nano 支持单目预览、图像与 IMU 录制、标定和 OpenVINS 管理。

## 功能

- 实时预览双目图像，录制和取回数据集。
- 预览时单侧相机无图，继续显示另一侧并标明缺失相机；左右图像齐全后才允许录制。
- 在「设置」调整最大曝光时间，并独立设置左目、右目倒置。
- 在网页显示 AprilGrid 标定板，使用实测尺寸标定广角或鱼眼镜头及 IMU。
- 查看标定结果，下载报告和 `schurvins.yaml`，或直接将配置应用到设备。
- 上传 SchurVINS 发布包，启动、停止 VIO，并查看当前配置的 SHA-256。
- 手动启动和开机启动共用一份 VIO 输出配置，可选择发送 ROS 2 位姿、双目 JPEG 图像和串口 MAVLink。
- 在 VIO 页面查看 ROS 2 实时三维轨迹、双目画面、跟踪状态和设备 CPU 占用率。
- 在「设置」选择开机启动 UVC、VIO 或 None，并保存到设备。默认启动 640×400 @40 fps 的 UVC。
- 支持 50 fps 和 210 fps [双目模拟事件预览](#双目模拟事件预览)。
- 在 640×400 @50 fps 防频闪档使用双目同步自动曝光，可选灯光锁相以减轻室内灯光引起的明暗波动。
- 测量灯光频率和亮度波形，模拟不同帧率与曝光设置下的画面亮度波动。

## 准备

- 电脑：Linux、Python 3.10+、Node.js 22.12+；VIO 实时轨迹还需要 ROS 2 和 `rclpy`；运行标定还需要 Podman。
- 设备：已启用 SSH。双目版的预览和录制需要新版 `tidesense_record`，浏览器需能直接访问设备的预览和下载服务。
- 部署 VIO 使用对应板型的发布包。双目版使用 SchurVINS，Nano 使用 ARMv7 OpenVINS。

TideConfigurator 自带标定代码，运行时不需要 SG2002 SDK。设备程序路径在 [`boards/tidesense/board.conf`](boards/tidesense/board.conf) 中配置。

## 安装与启动

在项目根目录执行：

```sh
python3 -m pip install -r requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
./run.sh
```

`run.sh` 使用当前 `PATH` 中的 `python3`。如需虚拟环境，自行创建并激活，位置不限；依赖安装到所选 Python 环境即可。

首次连接时，配置器将设备的 SSH 主机密钥保存到本机的 `~/.ssh/known_hosts`。指纹变化时，配置器会拒绝连接并显示新指纹。核实设备身份，确认已刷机或更换设备后，在「连接设备」窗口核对地址，点击「删除旧指纹」，再手动连接。此操作也会清除命令行 SSH 对该地址和端口的记录。

页面启动时会读取浏览器的首选语言。中文环境显示简体中文，其他语言或无法识别的语言显示英文。点击右上角的「English」或「中文」即可切换界面语言，当前连接和表单内容会保留。刷新页面后再次跟随浏览器首选语言。

打开 <http://127.0.0.1:8765>，选择板型并输入设备的 SSH 地址和凭据。Node.js 只用于构建前端；使用前端开发服务器或仅运行 API 时，无需先构建前端。首次运行标定前，执行：

```sh
./calibration/environment/build.sh
```

## TideSense Nano

在连接窗口选择 **TideSense Nano**，默认地址为 `192.168.123.98`。连接后可查看内核版本、SD 卡可用空间和 LSM6DSO 识别异常。将鼠标悬停在「图像 / 同步」下的状态文字上可查看 OV9281 内核驱动绑定状态。刷入支持 SSH 的 Nano 固件后即可使用这些检查。

640×400 单目预览和录制共用 `scripts/dataset` 构建的 `/usr/bin/tidesense_record`。请安装支持 `start` 和 `stop` 命令的共享录制器。安装板端包后，在「相机标定」或「数据录制」的设置区点击「启动预览」。断开设备连接或启动 VIO 时会关闭预览。程序复用现有 SSH 会话和 MJPEG 协议。

- `--session --socket PATH --http-token TOKEN --width 640 --height 400` 创建会话。
- `--relay PATH` 转发换行分隔的 JSON 命令。`status` 返回 `ok`、`state: "preview"` 和 `preview_port`，收到帧后附上 `sequence`、`width`、`height` 和 `camera_mask: 1`。`close` 结束会话并释放相机。
- 板端 `GET /<TOKEN>/stream.mjpg` 提供单目 MJPEG 流，TideConfigurator 将它同源转发给浏览器。

「设置」可调整单目相机最大曝光时间（10–50000 µs，默认 500 µs）、倒置画面或重启设备。相机参数保存在 SD 卡的 `/mnt/sdcard/openvins/config/camera.conf`，其中 `left_inverted=1` 表示单目画面旋转 180°。新设置在下次启动采集时生效。如已开启预览，可断开并重新连接后再次启动预览。更改方向后请使用与新方向匹配的标定。

Nano 的“VIO 部署”页可上传、启动和停止实时 OpenVINS，并订阅原生 ROS 2 位姿和跟踪状态。启动时会关闭单目预览以释放相机。Nano 内核需支持 LSM6DSO IIO 和 IMU 触发的 FSIN。

先按 Nano SDK 的 OpenVINS README 构建实时 `bundle/` 和 `ros2/`。首次标定可用 `-` 生成仅含采集程序和默认估计器设置的发布包。已有标定时，传入解压后的 OpenVINS 标定目录，可附带 `estimator_config.yaml` 和 `camera.conf`。

```sh
bash boards/tidesense_nano/package-openvins.sh /path/to/bundle /path/to/ros2 \
    - /path/to/nano-openvins.tar.gz
```

Nano 启动时由 `S93sdcard` 将 SD 卡挂载到 `/mnt/sdcard`。TideConfigurator 将 OpenVINS 部署到 `/mnt/sdcard/openvins`。预览和录制的可选分辨率由设备报告。用于实时 OpenVINS 的标定请选择 OV9281 原生 640×400 模式。上传更新后的发布包后，打开「相机标定」，实测屏幕 AprilGrid 的外缘跨度，录制带充分视角变化的单目图像和 IMU。与 TideSense 一样，先点击「启动预览」，确认画面后点击「开始录制」，完成后点击「停止录制」或等待计时结束。录制时预览约为 2 帧/秒，停止录制后恢复到约 5 帧/秒。配置器识别实际挂载的 SD 卡，将图像和 IMU 数据保存在卡内 `tide-configurator/` 下，每次标定录制使用独立目录。取回电脑后选择实测 LSM6DSO 噪声 YAML，再启动 Kalibr 单目和相机–IMU 求解。

在「标定记录」检查残差和报告，下载 `openvins-calibration.zip`，或在停止 VIO 后应用到 Nano。包内含 `kalibr_imucam_chain.yaml` 和 `kalibr_imu_chain.yaml`；采集时使用的 `camera.conf` 会随标定一起保存。安装和运行日志位于 SD 卡 `openvins/` 下。查看实时轨迹需要在电脑端加载 ROS 2 环境。

### IMU 静置标定（Allan 偏差）

1. 连接 Nano，停止 VIO 和录制。将设备放到无振动的固定平面，等待温度稳定。在「IMU 标定」页点击「开始静置采样」。配置器会关闭预览，独占 LSM6DSO 的陀螺仪和加速度计。无需开启相机或插入 SD 卡。
2. 可先测 1 分钟检查曲线。正式标定参考 [Kalibr 的 IMU 噪声模型](https://github.com/ethz-asl/kalibr/wiki/IMU-Noise-Model)，建议连续静置 15–24 小时，默认 900 分钟。前 2 秒用于稳定传感器。有效采样不足 10 秒时可取消，之后可提前结束并分析。网页可以关闭。电脑要保持唤醒，配置器服务和 SSH 连接必须保持运行。
3. 在分析结果中查看双对数曲线、实测采样率和各轴拟合结果。可以下载 CSV 和 JSON。四项参数齐全且没有检测到明显运动或饱和时，可以下载 `imu.yaml` 或点击「用于相机标定」填入当前页面。请核对采样设备，标定不会自动覆盖板上的配置。

配置器按驱动提供的比例将原始值转为 rad/s 和 m/s²，分别用两路 IIO 时间戳的中位间隔计算重叠 Allan 偏差。间隔偏差超过 20% 时分段。每个平均时间至少有 10 对不重叠样本组支持。对数域内按 −½ 和 +½ 斜率拟合白噪声及零偏随机游走，分别使用 `N/√τ` 和 `K√(τ/3)`。每项取三轴最大值。短测可能无法分辨随机游走。此步骤仅估计噪声，静态偏置、比例因子和安装方向需要单独标定。

静置至少 1 小时后，若某个传感器三轴白噪声拟合均通过、未检测到运动或饱和，但个别轴的随机游走拟合未通过，配置器会尝试估算这些轴的等效值。在 τ ≥ 1 秒且位于曲线最后半个数量级的区间内，至少需要 5 个点。按 `K² = median(3 × (ADEV² − N²/τ) / τ)` 估算，结果必须为正。温漂和其他慢变化也会计入，报告和 YAML 会标明初步模型。示例 [LSM6DSO 初步模型](calibration/lsm6dso.yaml) 基于一块 Nano 的 65 分钟静置数据，四项噪声系数已为 VIO 放大 10 倍。Allan 页面导出的原始值不含这个倍率。

默认保存在电脑端 `data/imu-allan/<任务 ID>/`，原始数据约 24 MB/小时。`gyro.bin` 和 `accel.bin` 每条记录为 16 字节，依次包含三个小端 int16、两个填充字节和一个小端 int64 单调时间戳（ns）。`scales.json` 保存两路比例系数。

## 双目版使用

1. 连接设备，启动预览。在“数据录制”页录制并取回数据，也可以从已有录制记录进入标定。
2. 标定时，在屏幕上显示 AprilGrid，用尺测量左右最外侧黑色小方块的**外缘间距**并填入页面。录制期间保持标定板显示尺寸不变，移动设备获取不同距离和角度的图像。
3. 导入实测 IMU 噪声参数，选择广角或鱼眼镜头并启动标定。完成后可下载结果，或将 `schurvins.yaml` 应用到设备。
4. 在“VIO 部署”页上传原生 ROS 2 DDS 的 SchurVINS 发布包，启动 VIO 后查看实时轨迹和 CPU 占用率。

双目标定从 Kalibr 优化后的零偏曲线中，按有效 IMU 采样时刻逐轴取中位数。`dataset-imu.yaml` 保存加速度计（m/s²）和陀螺仪（rad/s）的测量零偏及样本数。`schurvins.yaml` 中的 `accel_offset` 和 `gyro_offset` 已换算到校正后的坐标系并包含补偿符号。VIO 只需估计残余零偏，勿在采集端重复扣除。旧结果缺少零偏时，可用原录制重新标定。请在同一设备上复核静止和旋转时的轨迹。

SchurVINS 默认使用原生 ROS 2 DDS，并发布 `/tidesense/pose` 和 `/tidesense/tracking`。配置器在电脑端直接订阅；设备和电脑需要处于可相互发现的同一 ROS domain。浏览器通过本地 WebSocket 接收轨迹，不直接连接 ROS 2。CPU 百分比来自设备 `/proc/stat`，每秒更新一次。

双目版开启「ROS 2 VIO 消息」后，新固件通过 USB 网卡组播发现 ROS 2 节点，位姿和图像通过单播发送。设备开机启动 VIO 后，接收端加载 ROS 2 环境即可订阅，无需运行配置器或填写 DDS 对端 IP。请保持 `ROS_DOMAIN_ID` 与保存配置时一致（默认 0）。

配置器通过 SSH 连接自动选择电脑网卡，默认使用 Cyclone DDS，保留显式设置的 `RMW_IMPLEMENTATION` 和 `CYCLONEDDS_URI`。旧内核不支持 IPv4 组播时，板端沿用保存的单播地址。只更新配置器不能让旧内核支持组播。Nano 继续使用单播发现。

「设置」中的开机启动选项在设备下次重启时生效。UVC 各档位均使用右目主同步。若开机后需要预览、录制或手动启动 VIO，可先点击「停止当前 UVC」并等待 USB 网卡重新连接。

「设置」页的「重启设备」会重启当前连接的设备。配置器会等待设备重新上线并自动重连。

在「VIO 部署」选择输出，点击「保存 VIO 配置」即可写入设备，无需启动。点击「启动 VIO」会先保存再启动。「设置 → 开机启动」只需选择 VIO。手动和开机启动都读取设备的 `/mnt/data/tide-configurator/startup.conf`，沿用已有的开机输出设置。未配置时默认只发 ROS 2 位姿和跟踪状态。

双目版需要配套的板端 `/etc/init.d/S99z_tidesense_startup` 和 `/usr/bin/start-vio.sh`。前者在手动启动时执行 `start-vio`，开机时执行 `start`，两者均使用后者启动 SchurVINS。

- 「ROS 2 VIO 消息」发布位姿和跟踪状态。关闭后自动取消并禁用「ROS 2 双目图像」，网页不再显示实时轨迹和图像。
- 「串口 MAVLink」可以单独开启，也可与 ROS 2 同时开启。选择 FRD 或 FLU 前，请先部署支持 `output_frame` 的新版 SchurVINS。
- 「输出坐标系」和安装角度同时作用于 ROS 2 和 MAVLink。选择 FRD（前、右、下，接 PX4 推荐）或 FLU（前、左、上），ROS 2 的 `frame_id` 分别为 `odom_frd` 和 `odom_flu`。局部 X 轴固定在启动后首个有效机头方向的水平投影上。配置器不会改写设备的 `/mnt/data/tide-configurator/mavlink.yaml`。
- 首次配置默认选中 FLU。按实物选择「双目朝向」和「USB / SD 开口朝向」。后者指从板中心指向 USB 接口和 SD 卡槽所在长边的方向。左右以机体自身为准，板卡示意图从镜头正面观察。两项共覆盖 24 种安装方式，也可手填 Roll、Pitch、Yaw（度）。安装角统一按机体 FRD 计算，切换输出坐标系时安装角保持不变。
- 默认画面方向下，双目朝机头时，接口朝上、右、下、左分别对应 Roll 0°、90°、180°、−90°。双目朝下、接口朝机头时为 `[0, -90, 0]`。配置器会根据相机倒置设置换算安装角，修改倒置设置后需使用匹配的标定并重新核对安装方向。
- 保存或启动后，安装角和坐标系会写入设备，后续启动自动沿用。浏览器按设备暂存未提交的安装角和坐标系，刷新页面后可继续编辑。如果设备上的安装角或坐标系已经改变，页面优先读取设备设置。
- 串口使用 U10（`/dev/ttyS1`），波特率和系统 ID 需与 PX4 一致。

配置器将 `SCHUR_PREDICTION=0` 传给 SchurVINS，两路位姿均按视觉校正频率输出（约 20 Hz），MAVLink 2 `ODOMETRY` 的速度字段为 NaN。每条收到的 ROS 2 位姿都按原时间戳写入电脑端 `data/vio-trajectories/<会话 ID>.jsonl`，不限制点数；VIO 页面可下载当前会话的完整记录。网页轨迹按块增量绘制，保留全部收到的点，并显示位置 XYZ（米）及四元数换算的 ZYX 欧拉角 Roll/Pitch/Yaw（度）。手动启动时，板端 `poses.csv` 仍保存估计器输出的视觉校正位姿；电脑端 JSONL 记录 ROS 2 实际收到的消息。

开启「ROS 2 双目图像」时，配置器向设备传入 `SCHUR_JPEG_QUALITY=49`，并发布 `/tidesense/cam0/image_raw/compressed` 和 `/tidesense/cam1/image_raw/compressed` 两路 JPEG `CompressedImage`。默认使用 49 而不是 50，因为 SG2002 编码器把 50 保留为自定义量化表。JPEG 发布没有主动限速或丢帧队列，慢订阅者会对采集和 VIO 形成背压。

电脑端的 ROS 2 环境需包含 `sensor_msgs` 才能预览图像。打开「VIO 部署」页后，收到图像时会自动在轨迹旁显示左右目。每路只预览最新一帧，连续 2 秒没有新帧就清除该路画面。两路都没有图像时，轨迹恢复全宽。离开此页会取消图像订阅，轨迹仍会继续记录。

使用 VIO 实时轨迹前，自行加载所需的 ROS 2 环境（例如 `source /opt/ros/<发行版>/setup.bash`），并确保当前 Python 可以导入 `rclpy`。`run.sh` 沿用当前 ROS domain、DDS 实现及其配置。电脑端 ROS 2 不可用时，仍可启动板端 VIO，网页会显示轨迹订阅错误。其他功能无需 ROS 2 环境。手动在设备上启动原生 DDS 版 SchurVINS 时默认发布 ROS 2 消息；`SCHUR_ROS=0` 可关闭。

标定使用 `scale-misalignment` IMU 模型。录制和标定结果默认保存在项目的 `data/` 目录。
双目版的相机设置保存到设备的 `/mnt/data/tide-configurator/camera.conf`。例如，`exposure_max_us=1200` 设定预览、录制和 VIO 的最大曝光时间为 1200 µs。`left_inverted=1` 和 `right_inverted=1` 分别让对应 OV9281 输出旋转 180° 的图像，省略时默认关闭。采集程序下次启动时读取文件，修改倒置后使用与当前图像方向匹配的 VIO 标定。文件路径由板型配置指定。

### 双目模拟事件预览

在「开机设置」中选择 50 fps（自动曝光、灯光锁相）或 210 fps（固定曝光），即可立即启动预览或保存为开机默认档位。

### 50 fps 防频闪与曝光仿真

在「设置」将启动程序选为 UVC，再选择「640×400 @50 fps（防频闪档 & 自动曝光）」。
如果画面出现缓慢的明暗变化，可勾选「启用灯光锁相」。点击「立即启动」可切换当前输出，点击「保存开机设置」可在下次开机使用。
锁相会自动测光并调整拍摄节奏，适用于约 100 Hz 的灯光亮度波动。无法锁相时，继续以 50 fps 自动曝光输出。

如需查看灯光频率或比较曝光参数，展开「灯光测量与曝光仿真」并点击「开始测光」。开始前请结束网页预览、录制和 VIO。
测光会暂停当前 UVC，结束后尝试恢复原档位及锁相状态。可查看实测波形和拟合曲线，也可导出 CSV。
可在网页中调节帧率、曝光时间及相位，并在「预测逐帧亮度」中选择观察时长。仿真参数只影响页面上的预测结果。

使用上述功能需要支持该档位的板端固件和 UVC 应用包。

## 板型配置

`boards/<板型>/board.conf` 定义设备地址、相机数量和设备端程序路径。`boards/tidesense/` 包含双目版的 VIO 脚本，`boards/tidesense_nano/` 包含 Nano 配置。

可用环境变量：

| 变量 | 用途 | 默认值 |
| --- | --- | --- |
| `TIDE_PORT` | 本地网页端口 | `8765` |
| `TIDE_WORKSPACE` | 本地数据目录 | `./data` |
| `KALIBR_IMAGE` | 标定容器镜像 | `localhost/tidesense-calibration:noetic` |
| `TIDE_FRONTEND_DIST` | 已构建的前端页面目录 | `./frontend/dist` |

## 开发

后端运行 `./run.sh`；前端开发服务器运行 `npm --prefix frontend run dev`。安装开发依赖后运行测试：

```sh
python3 -m pip install -r requirements-dev.txt
python3 -m pytest tests -q
```

## 许可证

[GNU GPLv3](LICENSE)（`GPL-3.0-only`）。

"""Nano static IMU capture. The service owns the SSH streams, not the browser."""
import asyncio
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import math
import re
import shlex
import shutil
import threading
import time
import uuid

from tide_calibration.allan import analyze, SCAN, SENSORS
from .boards import ROOT as BOARDS
from .jobs import write_json


class Stream:
    def __init__(self, transport, script, sensor, folder, stack):
        self.sensor = sensor
        self.output = stack.enter_context((folder / (sensor + '.bin')).open('wb'))
        self.channel = transport.open_session(timeout=5)
        stack.callback(self.channel.close)
        self.channel.settimeout(5)
        self.channel.exec_command(shlex.join(['sh', '-c', script, 'sh', sensor]))
        stack.push(self.stop)
        self.last = time.monotonic()
        self.scale = None
        self.pending = bytearray()

    def receive(self, writing):
        ch = self.channel
        if ch.recv_stderr_ready():
            raise RuntimeError(ch.recv_stderr(1024).decode(errors='replace').strip())
        if ch.exit_status_ready() or time.monotonic() - self.last > 8:
            raise RuntimeError(f'{self.sensor} 数据流中断，请检查设备连接')
        if not ch.recv_ready():
            return
        self.pending.extend(ch.recv(65536))
        self.last = time.monotonic()
        if self.scale is None:
            if b'\n' not in self.pending:
                if len(self.pending) > 64:
                    raise ValueError('无法读取 IIO 量程')
                return
            header, _, self.pending = self.pending.partition(b'\n')
            self.scale = float(header)
            if not math.isfinite(self.scale) or self.scale <= 0:
                raise ValueError('无效的 IIO 量程')
        length = len(self.pending) // SCAN.itemsize * SCAN.itemsize
        if writing:
            self.output.write(self.pending[:length])
        del self.pending[:length]

    def stop(self, exc_type, exc, traceback):
        try:
            self._stop()
        except Exception:
            if exc_type is None:
                raise

    def _stop(self):
        ch = self.channel
        if not ch.closed and not ch.exit_status_ready():
            ch.sendall(b'stop\n')
            deadline = time.monotonic() + 5
            while not ch.exit_status_ready():
                if time.monotonic() > deadline:
                    raise RuntimeError('等待 IMU 释放超时')
                if ch.recv_ready():
                    ch.recv(65536)
                time.sleep(.02)
        if ch.recv_exit_status() != 0:
            error = ch.recv_stderr(1024).decode(errors='replace').strip() if ch.recv_stderr_ready() else ''
            raise RuntimeError(error or f'{self.sensor} 采集中断')


def capture(transport, folder, seconds, stop, progress):
    script = (BOARDS / 'tidesense_nano' / 'allan-stream.sh').read_text()
    with ExitStack() as stack:
        streams = [Stream(transport, script, name, folder, stack) for name in SENSORS]
        # Discard startup samples while both FIFO streams settle.
        start = time.monotonic() + 2
        heartbeat = 0
        scales = None
        while True:
            now = time.monotonic()
            for stream in streams:
                stream.receive(now >= start)
                if now >= heartbeat:
                    stream.channel.sendall(b'keep\n')
            if now >= heartbeat:
                heartbeat = now + 2
            if scales is None and all(s.scale for s in streams):
                scales = {s.sensor: s.scale for s in streams}
                # Keep units and the binary layout with partial data even after a lost connection.
                write_json(folder / 'scales.json', scales)
            counts = {s.sensor: s.output.tell() // SCAN.itemsize for s in streams}
            progress(elapsed=max(0, int(now-start)), **counts)
            if now-start >= seconds or stop.wait(.05):
                break
        if scales is None and not stop.is_set():
            raise RuntimeError('未收到 IMU 数据')
        return scales


class Allan:
    def __init__(self, workspace):
        self.root = workspace / 'imu-allan'
        self.root.mkdir(exist_ok=True)
        self.state = {'status': 'idle'}
        self.task = None
        self.stop = threading.Event()

    @property
    def collecting(self):
        return self.state['status'] in ('sampling', 'stopping')

    def require_idle(self):
        if self.collecting:
            raise ValueError('请先结束 IMU 静置采样')

    def check_start(self, seconds):
        if self.task and not self.task.done():
            raise ValueError('IMU 标定正在进行中')
        if shutil.disk_usage(self.root).free < (seconds * SCAN.itemsize * 220 * 2 + 16*1024**2):
            raise ValueError('电脑存储空间不足，请缩短静置采样时长')

    def start(self, device, seconds):
        folder = self.root / uuid.uuid4().hex
        folder.mkdir()
        self.stop.clear()
        run = dict(id=folder.name, host=device.info['host'], created=datetime.now(timezone.utc).isoformat(),
                   seconds=seconds, elapsed=0, gyro=0, accel=0, status='sampling')
        transport = device.client.get_transport()
        self.state = run
        self.task = asyncio.create_task(self.run(transport, folder, run))

    def finish(self):
        if not self.collecting:
            raise ValueError('当前没有 IMU 静置采样')
        self.state['status'] = 'stopping'
        self.stop.set()

    async def run(self, transport, folder, run):
        try:
            scales = await asyncio.to_thread(capture, transport, folder, run['seconds'], self.stop, run.update)
            if self.stop.is_set() and run['elapsed'] < 10:
                run.update(status='cancelled')
                for name in ('gyro.bin', 'accel.bin', 'scales.json'):
                    (folder / name).unlink(missing_ok=True)
                folder.rmdir()
                return
            run.update(status='analyzing')
            result = await asyncio.to_thread(analyze, folder, scales)
            info = dict(run, status='complete', complete=result['complete'])
            write_json(folder / 'report.json', dict(result, run=info))
            write_json(folder / 'run.json', info)
            run.update(info)
        except Exception as exc:
            run.update(status='failed', error=str(exc) or 'IMU 采样失败，请检查设备连接')

    def history(self):
        runs = [json.loads(file.read_text()) for file in self.root.glob('*/run.json')]
        return sorted(runs, key=lambda run: run['created'], reverse=True)

    def artifact(self, identifier, name):
        if not re.fullmatch('[a-f0-9]{32}', identifier) or name not in ('report.json', 'allan.csv', 'imu.yaml'):
            return None
        folder = self.root / identifier
        if not (folder / 'run.json').is_file() or not (folder / name).is_file():
            return None
        return folder / name

    async def shutdown(self):
        if self.task:
            self.stop.set()
            await self.task

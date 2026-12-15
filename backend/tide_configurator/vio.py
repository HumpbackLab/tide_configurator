"""Validate a board-specific VIO release before root extracts it."""
from pathlib import Path, PurePosixPath
import struct
import tarfile

MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_CONTENT_BYTES = 1024 * 1024 * 1024


def validate_package(path: Path, board) -> str:
    if path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError('VIO 安装包超过 512 MiB')
    root = PurePosixPath(board.vio).parent.name
    nano = board.id == 'tidesense_nano'
    program = f'{root}/bin/' + ('openvins_mono_fp32_live' if nano else 'schurvins_stereo')
    if nano:
        required = {f'{root}/{name}' for name in (
            'run-board.sh', 'config/estimator_config.yaml', 'live/bin/openvins-camera-worker',
            'live/libexec/tidesense-nano/load-mpp', 'live/share/tidesense-nano/ov9281-1280x800.regs',
            'ros2/run-publisher.sh', 'ros2/pose-publisher', 'ros2/lib/ld-linux-armhf.so.3')}
        elf_class, machine, title = 1, 40, 'OpenVINS 不是 ARMv7 程序'
    else:
        required = {f'{root}/run.sh', f'{root}/schurvins.yaml'}
        elf_class, machine, title = 2, 183, 'SchurVINS 不是 AArch64 程序'
    required.update({program, f'{root}/SHA256SUMS'})
    executables = {program}
    if nano:
        executables.update(f'{root}/{name}' for name in (
            'live/bin/openvins-camera-worker', 'ros2/pose-publisher', 'ros2/lib/ld-linux-armhf.so.3'))
    names = set()
    files = set()
    total = 0
    headers = {}
    try:
        with tarfile.open(path, 'r:*') as archive:
            for member in archive:
                name = member.name.rstrip('/')
                parts = PurePosixPath(name).parts
                if (not parts or parts[0] != root or '..' in name.split('/') or
                        name != str(PurePosixPath(name)) or
                        PurePosixPath(name).is_absolute() or name in names or
                        not (member.isfile() or member.isdir())):
                    raise ValueError(f'安装包包含不安全或不属于 {root} 的条目：{member.name}')
                names.add(name)
                if member.isfile():
                    files.add(name)
                if member.size < 0:
                    raise ValueError('安装包包含无效的文件长度')
                total += member.size
                if len(names) > 10000 or total > MAX_CONTENT_BYTES:
                    raise ValueError('VIO 安装包内容过大')
                if name in executables and member.isfile():
                    with archive.extractfile(member) as stream:
                        headers[name] = stream.read(20)
    except (tarfile.TarError, EOFError) as exc:
        raise ValueError('无效的 VIO tar 安装包') from exc
    if not required <= files:
        raise ValueError('VIO 安装包缺少运行程序、脚本、配置或校验清单')
    if nano:
        chains = {f'{root}/config/kalibr_{kind}_chain.yaml' for kind in ('imu', 'imucam')}
        if files & chains and not chains <= files:
            raise ValueError('VIO 安装包缺少配套的 Nano 标定文件')
    for name, header in headers.items():
        if (len(header) < 20 or header[:6] != b'\x7fELF' + bytes((elf_class, 1))
                or struct.unpack_from('<H', header, 18)[0] != machine):
            raise ValueError(f'安装包中的 {title}（{name}）')
    with path.open('rb') as stream:
        return 'gz' if stream.read(2) == b'\x1f\x8b' else 'tar'

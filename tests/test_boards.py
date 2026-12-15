import pytest

from tide_configurator.boards import list_boards, load_board
from tide_configurator.device import Device


def test_tidesense_programs_are_device_paths(tmp_path):
    board = load_board('tidesense')
    assert [item.id for item in list_boards()] == ['tidesense', 'tidesense_nano']
    assert board.recorder == '/mnt/data/tidesense-dataset/bin/tidesense_record'
    assert board.vio == '/mnt/data/schurvins-gcc11-native-dds/run.sh'
    assert Device(tmp_path).recorder_path == board.recorder


def test_nano_uses_arm32_and_openvins_on_the_sd_card():
    board = load_board('tidesense_nano')
    assert board.architecture == 'armv7l'
    assert board.default_host == '192.168.123.98'
    assert board.camera_count == 1
    assert board.data_dir == '/mnt/sdcard'
    assert board.vio == '/mnt/sdcard/openvins/run-board.sh'
    assert board.vio_config == '/mnt/sdcard/openvins/config/estimator_config.yaml'
    assert board.vio_output == '/mnt/sdcard/openvins/results'
    assert board.camera_settings == '/mnt/sdcard/openvins/config/camera.conf'


def test_board_selection_and_invalid_paths(tmp_path):
    with pytest.raises(ValueError, match='无效的板型'):
        load_board('../tidesense')
    with pytest.raises(ValueError, match='不支持的板型'):
        load_board('rv1103')
    directory = tmp_path / 'custom'
    directory.mkdir()
    (directory / 'board.conf').write_text('''model=Custom
architecture=aarch64
default_host=192.0.2.1
recorder=../../bin/recorder
vio=/bin/vio
vio_config=/bin/schurvins.yaml
vio_output=/mnt/data/vio
imu_name=testimu
data_dir=/mnt/data
''')
    with pytest.raises(ValueError, match='recorder.*绝对路径'):
        load_board('custom', tmp_path)

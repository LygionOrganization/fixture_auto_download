"""Serialized fixture jobs and UI state. No hardware is imported in simulation mode."""
import copy
import importlib
import json
import math
import os
import re
from pathlib import Path
import subprocess
import threading
import time
from result_uploader import ResultUploader, validate_reporting
from wifi_tools import WifiManager


class FixtureError(Exception):
    pass


def read_panel(root, model):
    if not isinstance(model, str) or not model or Path(model).name != model or '/' in model or '\\' in model:
        raise FixtureError('PCB 文件名无效')
    path = root / 'pcb' / (model + '.json')
    if path.resolve().parent != (root / 'pcb').resolve():
        raise FixtureError('PCB 文件路径无效')
    try:
        with path.open(encoding='utf-8') as stream:
            panel = json.load(stream)
    except FileNotFoundError as exc:
        raise FixtureError('文件不存在，可能已改名或删除') from exc
    except (ValueError, RecursionError) as exc:
        raise FixtureError('文件不是有效的 UTF-8 JSON') from exc
    except OSError as exc:
        raise FixtureError('无法读取文件，请检查权限和存储设备') from exc
    if not isinstance(panel, dict):
        raise FixtureError('PCB JSON 顶层必须是对象')
    counts = panel.get('pcb_count_x_y')
    if not isinstance(counts, list) or len(counts) != 2 or any(type(n) is not int or n < 1 for n in counts):
        raise FixtureError('pcb_count_x_y 必须是两个正整数')
    if counts[0] * counts[1] > 10000:
        raise FixtureError('拼版数量过大，请检查 PCB 参数')
    index = str(panel.get('download_index', ''))
    if not index.isascii() or not index.isdigit() or not 0 <= int(index) <= 9999:
        raise FixtureError('download_index 必须为 0~9999')
    for field in ('first_pcb_position_mm', 'pcb_spacing_mm', 'cursor_offset_mm'):
        values = panel.get(field)
        if not isinstance(values, list) or len(values) != 2 or any(type(n) not in (int, float) or not math.isfinite(n) for n in values):
            raise FixtureError(f'{field} 必须包含两个有限数值')
    height = panel.get('tool_down_distance_mm')
    if type(height) not in (int, float) or not math.isfinite(height):
        raise FixtureError('tool_down_distance_mm 无效')
    return panel


def write_json(path, data):
    temp = path.with_suffix('.json.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(temp, path)


def serial_devices():
    from serial.tools.list_ports import comports
    return sorted(port.device for port in comports())


class SimulatedFixture:
    def __init__(self, root):
        self.root = root
        self.PCB_Panelization = {}
        self.position = [0, 0, 4000]

    def close_ports(self):
        pass

    def apply_settings(self, values):
        pass

    def calibration_position(self):
        return list(self.position)

    def calibration_lift(self):
        self.position[2] = json.loads((self.root / 'config.json').read_text(encoding='utf-8'))['safe_moving_Z']
        time.sleep(0.05)

    def calibration_move_to(self, position):
        self.calibration_lift()
        self.position[:2] = position[:2]
        return self.calibration_position()

    def calibration_jog(self, axis, delta):
        self.position['XYZ'.index(axis)] += delta
        time.sleep(0.05)
        return self.calibration_position()

    def move_to_human_position(self):
        time.sleep(0.2)

    def fixture_init(self):
        time.sleep(0.15)

    def back_to_zero(self):
        time.sleep(0.4)

    def downloader_init(self):
        return True

    def cursor_light_ctrl(self, cmd):
        pass

    def load_pcb_panelization(self, model):
        self.PCB_Panelization = read_panel(self.root, model)

    def all_download(self, progress_callback=None, stop_requested=None):
        failures = []
        nx, ny = self.PCB_Panelization['pcb_count_x_y']
        for y in range(ny):
            if stop_requested and stop_requested():
                break
            for x in range(nx):
                if stop_requested and stop_requested():
                    break
                progress_callback(x, y, 'running')
                time.sleep(0.12)
                failed = (y * nx + x) % 13 == 6
                if failed:
                    failures.append((x, y))
                progress_callback(x, y, 'failed' if failed else 'success')
        progress_callback(None, None, 'parking')
        self.move_to_human_position()
        return failures

    def cursor_move_to_pcb(self, x, y):
        time.sleep(0.25)


class FixtureService:
    def __init__(self, root, simulate=False, factory=None, poweroff=None, port_scanner=None):
        self.root = Path(root)
        self.simulate = simulate
        self.factory = factory or (lambda: SimulatedFixture(self.root) if simulate else importlib.import_module('download_fixture_base_ctrl'))
        self.poweroff = poweroff or self._poweroff
        self.port_scanner = port_scanner or (self._simulated_devices if simulate else serial_devices)
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.hardware = None
        self.thread = None
        with (self.root / 'config.json').open(encoding='utf-8') as stream:
            self.config = json.load(stream)
        model = self.config.get('last_selected_pcb_model')
        model_issue = None
        try:
            panel = read_panel(self.root, model)
        except (FixtureError, OSError, ValueError, OverflowError) as exc:
            # Never guess a replacement. The panel controls motion and firmware selection.
            model_issue = f'{model}.json：{exc}' if isinstance(model, str) and model else '尚未指定 PCB 型号'
            print(f'启动时未加载 PCB：{model_issue}', flush=True)
            model = panel = None
        self.state = dict(phase='select_model' if model_issue else 'starting', busy=False, initialized=False,
                          message='请选择正确的 PCB 型号，再确认归零校准' if model_issue else '正在启动工装…',
                          model_issue=model_issue,
                          error=None, model=model, panel=panel, cells=[], batch_id=0,
                          alert_id=None, selected_cell=None, simulate=simulate, started_at=None,
                          elapsed=0, completed=0, success=0, failed=0, marked=0,
                          work_order='', work_order_alert_id=1,
                          usb_setup=None, calibration=None, endurance=None)
        self.work_order_revision = 1
        if panel is not None:
            self._reset_cells()
        self.wifi = WifiManager(simulate=simulate)
        self.uploader = ResultUploader(self.root, lambda: dict(self.config), simulate=simulate)

    def _reset_cells(self):
        nx, ny = self.state['panel']['pcb_count_x_y']
        self.state.update(cells=[dict(x=x, y=y, status='pending') for y in range(ny) for x in range(nx)],
                          completed=0, success=0, failed=0, marked=0, selected_cell=None,
                          alert_id=None, started_at=None, elapsed=0)

    def snapshot(self):
        with self.lock:
            state = copy.deepcopy(self.state)
            state['can_stop'] = self.state['initialized']
            state['fixture_sn'] = self.config.get('fixture_sn', '')
        if state['started_at'] is not None and state['phase'] in ('downloading', 'parking', 'stopping'):
            state['elapsed'] = round(time.monotonic() - state['started_at'], 1)
        state.pop('started_at', None)
        state['upload'] = self.uploader.snapshot()
        state['wifi'] = self.wifi.snapshot()
        test = state['endurance']
        if test:
            if test['status'] == 'running':
                test['elapsed'] = round(time.monotonic() - test['started_at'], 1)
            test.pop('started_at', None)
        return state

    def models(self):
        def natural_key(name):
            parts = tuple((1, int(part)) if part.isdecimal() else (0, part.casefold())
                          for part in re.split(r'(\d+)', name))
            return parts, name
        return sorted((p.stem for p in (self.root / 'pcb').glob('*.json') if p.is_file()),
                      key=natural_key)

    def _launch(self, phase, message, work, require_ready=True, parks_on_completion=False, allow_settings=False, failure_alert=True):
        with self.lock:
            if not allow_settings and (self.state['usb_setup'] or self.state['calibration']):
                raise FixtureError('请先完成或放弃当前设置操作')
            if self.state['busy']:
                raise FixtureError('工装正在执行操作，请等待完成')
            if require_ready and not self.state['initialized']:
                raise FixtureError('工装尚未初始化，请先重试初始化')
            self.stop_event.clear()
            self.state.update(busy=True, phase=phase, message=message, error=None)
            def run():
                try:
                    work()
                    with self.lock:
                        requested = self.stop_event.is_set()
                        if not requested:
                            if phase == 'stopping':
                                self._set_stopped()
                            self.state['busy'] = False
                            return
                        self.state.update(phase='stopping', message='当前操作已完成，正在抬升 Z 并返回人工操作位置…')
                    # 批量下载自身负责退回；其它任务完成后由同一线程退回。
                    if not parks_on_completion:
                        self.hardware.move_to_human_position()
                    with self.lock:
                        self._set_stopped(failure_alert)
                        self.state['busy'] = False
                except Exception as exc:
                    with self.lock:
                        self._set_error(exc)
                        self.state['busy'] = False
            self.thread = threading.Thread(target=run, name='fixture-job', daemon=True)
            self.thread.start()

    def _set_error(self, exc):
        self.state.update(phase='error', calibration=None, error=str(exc), message='操作中止，请检查工装后重新初始化', initialized=False)

    def _set_stopped(self, failure_alert=True):
        if self.state['started_at'] is not None:
            self.state['elapsed'] = round(time.monotonic() - self.state['started_at'], 1)
        self.state.update(phase='stopped', calibration=None, selected_cell=None, message='已停止，Z 已升至人工高度，XY 已返回人工操作位置')
        if self.state['failed'] and failure_alert:
            self.state['alert_id'] = self.state['batch_id']

    def stop(self):
        with self.lock:
            if self.state['phase'] == 'stopping':
                return
            if self.state['phase'] == 'shutdown':
                raise FixtureError('系统正在关机')
            if self.state['busy']:
                self.state.update(phase='stopping', message='已请求停止，完成当前 PCB 或当前操作后抬升 Z 并退回…')
                self.stop_event.set()
                return
            if self.hardware is None:
                raise FixtureError('工装尚未连接')
            self._launch('stopping', '正在抬升 Z 并返回人工操作位置…', self.hardware.move_to_human_position, allow_settings=True)

    def initialize(self):
        if self.state['panel'] is None:
            raise FixtureError('请先选择有效的 PCB 型号')

        def work():
            # A sync or rename can occur while the operator is checking the panel.
            if read_panel(self.root, self.state['model']) != self.state['panel']:
                raise FixtureError('PCB 文件已变化，请重新选择型号后再校准')
            self._require_devices()
            if self.hardware is None:
                self.hardware = self.factory()
            self.hardware.fixture_init()
            self.hardware.load_pcb_panelization(self.state['model'])
            if not self.hardware.downloader_init():
                raise FixtureError('下载器初始化失败，请检查串口配置及连接')
            self.hardware.back_to_zero()
            self.hardware.cursor_light_ctrl(1)
            with self.lock:
                self.state.update(initialized=True, phase='ready', selected_cell=None, message='工装已就绪，可以开始下载')
        self._launch('starting', '正在归零校准并初始化下载器…', work, require_ready=False)

    def select_model(self, model):
        panel = read_panel(self.root, model)
        with self.lock:
            if self.state['busy'] or self.state['usb_setup'] or self.state['calibration']:
                raise FixtureError('运行或设置操作中不能切换 PCB')
            old_model = self.state['model']
            if self.hardware is not None:
                self.hardware.load_pcb_panelization(model)
            try:
                path = self.root / 'config.json'
                latest = json.loads(path.read_text(encoding='utf-8'))
                latest['last_selected_pcb_model'] = model
                temp = path.with_suffix('.json.tmp')
                temp.write_text(json.dumps(latest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                os.replace(temp, path)
            except Exception:
                if self.hardware is not None:
                    self.hardware.load_pcb_panelization(old_model)
                raise
            self.config = latest
            self.state.update(model=model, panel=panel, model_issue=None)
            self._reset_cells()
            if self.state['initialized']:
                self.state.update(phase='ready', message='PCB 已切换，可以开始下载')
            elif old_model is None:
                self.state.update(phase='setup', error=None, message='型号已保存，请点击顶部“校准”并确认归零')

    def start_batch(self):
        self._require_reporting()
        def work():
            self._require_devices()
            with self.lock:
                self._reset_cells()
                self.state['batch_id'] += 1
                self.state['started_at'] = time.monotonic()
            self.hardware.all_download(progress_callback=self._progress, stop_requested=self.stop_event.is_set)
            with self.lock:
                if self.stop_event.is_set():
                    return
                self._record_panel()
                self.state.update(phase='complete', elapsed=round(time.monotonic() - self.state['started_at'], 1),
                                  message='下载完成，已到达人工操作位置')
                if self.state['failed']:
                    self.state['alert_id'] = self.state['batch_id']
        self._launch('downloading', '正在准备本批下载…', work, parks_on_completion=True)

    def start_endurance(self, cycles):
        self._require_reporting()
        if type(cycles) is not int or not 1 <= cycles <= 100000:
            raise FixtureError('测试次数必须为 1～100000 的整数')

        def work():
            with self.lock:
                test = dict(status='running', model=self.state['model'], cycles=cycles,
                            current=0, finished=0, completed=0, success=0, failed=0,
                            total=cycles * len(self.state['cells']), failure_rate=None,
                            started_at=time.monotonic(), elapsed=0)
                self.state['endurance'] = test

            def progress(x, y, status):
                with self.lock:
                    self._progress(x, y, status)
                    if status in ('success', 'failed'):
                        test[status] += 1
                        test['completed'] += 1
                        test['failure_rate'] = round(test['failed'] / test['completed'] * 100, 2)

            try:
                for cycle in range(1, cycles + 1):
                    with self.lock:
                        if self.stop_event.is_set():
                            break
                        self._reset_cells()
                        self.state.update(phase='downloading', started_at=time.monotonic())
                        self.state['batch_id'] += 1
                        test['current'] = cycle
                    self._require_devices()
                    # 原函数返回前已完成 Z 抬升、XY 返回人工操作位及等待停止。
                    self.hardware.all_download(progress_callback=progress, stop_requested=self.stop_event.is_set)
                    with self.lock:
                        if self.state['completed'] == len(self.state['cells']):
                            test['finished'] += 1
                        if self.stop_event.is_set():
                            break
                        self._record_panel('endurance')
                if test['current'] == 0:
                    self.hardware.move_to_human_position()
                with self.lock:
                    test['status'] = 'stopped' if self.stop_event.is_set() else 'complete'
                    self.state.update(phase='complete', message='批量测试结束，已到达人工操作位置',
                                      elapsed=round(time.monotonic() - self.state['started_at'], 1)
                                      if self.state['started_at'] is not None else 0)
            except Exception:
                with self.lock:
                    test['status'] = 'error'
                raise
            finally:
                with self.lock:
                    test['elapsed'] = round(time.monotonic() - test['started_at'], 1)

        self._launch('downloading', '正在准备批量测试…', work, parks_on_completion=True, failure_alert=False)

    def _require_reporting(self):
        if not self.simulate and self.state['work_order']:
            try:
                validate_reporting(self.config)
            except ValueError as exc:
                raise FixtureError('请先在设置中配置结果服务器：' + str(exc)) from exc

    def _record_panel(self, run_kind='production'):
        # Only terminal results for every PCB count as a complete panel.
        if self.stop_event.is_set() or any(c['status'] not in ('success', 'failed') for c in self.state['cells']):
            raise FixtureError('拼版未全部完成，本次不上传')
        # Called under the service lock: use the administrator's current order at
        # full-panel completion, never the order captured at batch start.
        if not self.state['work_order']:
            return
        self.uploader.enqueue(self.state['model'], self.state['failed'], len(self.state['cells']),
                              run_kind, work_order=self.state['work_order'])

    def set_work_order(self, value):
        if not isinstance(value, str):
            raise FixtureError('生产工单格式无效')
        value = value.strip().upper()
        if value and not re.fullmatch(r'[A-Z0-9][A-Z0-9_-]{0,63}', value):
            raise FixtureError('工单号限 1～64 位英文字母、数字、横线或下划线')
        with self.lock:
            if value and not self.simulate:
                validate_reporting(self.config)
            if value == self.state['work_order']:
                return
            self.work_order_revision += 1
            # Deliberately memory-only; every service start requires assignment.
            self.state.update(work_order=value, work_order_alert_id=None if value else self.work_order_revision)

    def acknowledge_work_order(self, alert_id):
        with self.lock:
            if alert_id == self.state['work_order_alert_id']:
                self.state['work_order_alert_id'] = None

    def save_reporting(self, values):
        values = validate_reporting(values)
        with self.lock:
            if self.state['busy'] or self.state['usb_setup'] or self.state['calibration']:
                raise FixtureError('请先结束当前操作')
            latest = json.loads((self.root / 'config.json').read_text(encoding='utf-8'))
            latest.update(values)
            write_json(self.root / 'config.json', latest)
            self.config = latest
        self.uploader.wake.set()

    def wifi_action(self, body):
        with self.lock:
            if self.state['busy'] or self.state['usb_setup'] or self.state['calibration']:
                raise FixtureError('请先结束当前操作再配置 Wi-Fi')
            self.wifi.launch(body.get('action'), body.get('ssid', ''), body.get('password', ''), body.get('hidden', False))

    def _progress(self, x, y, status):
        with self.lock:
            if status == 'parking':
                self.state.update(phase='stopping' if self.stop_event.is_set() else 'parking', message='下载结束，正在先抬 Z 轴，再移动 XY…')
                return
            cell = next(c for c in self.state['cells'] if c['x'] == x and c['y'] == y)
            cell['status'] = status
            self.state['message'] = f"正在下载 PCB [{x}, {y}]" if status == 'running' else f"PCB [{x}, {y}] {'下载成功' if status == 'success' else '下载失败'}"
            if self.stop_event.is_set():
                self.state['message'] = '已请求停止，等待当前 PCB 完成后抬升 Z 并退回…'
            self.state['success'] = sum(c['status'] == 'success' for c in self.state['cells'])
            self.state['failed'] = sum(c['status'] in ('failed', 'marked') for c in self.state['cells'])
            self.state['completed'] = self.state['success'] + self.state['failed']

    def acknowledge(self, alert_id):
        with self.lock:
            if self.state['alert_id'] == alert_id:
                self.state['alert_id'] = None

    def mark(self, x, y):
        if type(x) is not int or type(y) is not int:
            raise FixtureError('PCB 坐标无效')
        with self.lock:
            cell = next((c for c in self.state['cells'] if c['x'] == x and c['y'] == y), None)
            if cell is None or cell['status'] not in ('failed', 'marked'):
                raise FixtureError('只能定位下载失败的 PCB')
            def work():
                self.hardware.cursor_light_ctrl(1)
                self.hardware.cursor_move_to_pcb(x, y)
                with self.lock:
                    cell['status'] = 'marked'
                    self.state.update(phase='complete', selected_cell=[x, y],
                                      marked=sum(c['status'] == 'marked' for c in self.state['cells']),
                                      message=f'已定位 PCB [{x}, {y}]，请贴上标签')
            self._launch('marking', f'十字光标正在定位 PCB [{x}, {y}]…', work)

    def _simulated_devices(self):
        stage = (self.state['usb_setup'] or {}).get('stage')
        if stage == 'unplug':
            return []
        if stage == 'fixture':
            return ['SIM_FIXTURE']
        if stage == 'downloader':
            return ['SIM_FIXTURE', 'SIM_DOWNLOADER']
        return [self.config['fixture_com_port'], self.config['downloader_com_port']]

    def _require_devices(self):
        devices = set(self.port_scanner())
        missing = [f'{label} ({self.config[key]})' for label, key in
                   [('工装', 'fixture_com_port'), ('下载器', 'downloader_com_port')]
                   if self.config[key] not in devices]
        if missing:
            raise FixtureError('未检测到串口：' + '、'.join(missing) + '。请进入设置获取 USB 设备。')
        if self.config['fixture_com_port'] == self.config['downloader_com_port']:
            raise FixtureError('工装与下载器不能使用同一个串口，请进入设置重新获取')

    def settings_snapshot(self):
        with self.lock:
            keys = ('fixture_com_port', 'downloader_com_port', 'reference_point_A_steps',
                    'reference_point_B_steps', 'safe_moving_Z')
            return dict(config={key: copy.deepcopy(self.config[key]) for key in keys},
                        reporting={key: self.config.get(key, default) for key, default in
                                   [('fixture_sn', ''), ('server_ip', ''), ('server_port', 6780)]},
                        model=self.state['model'],
                        first_pcb_position_steps=(self.state['panel'] or {}).get('first_pcb_position_steps'))

    def usb_setup(self, action):
        with self.lock:
            if self.state['busy'] or self.state['calibration']:
                raise FixtureError('请先结束当前操作')
            setup = self.state['usb_setup']
            if action == 'begin':
                if setup:
                    raise FixtureError('USB 识别已开始')
                if self.hardware is not None:
                    self.hardware.close_ports()
                self.state.update(initialized=False, usb_setup={'stage':'unplug'}, error=None,
                                  phase='setup', message='请按设置页提示识别 USB 串口')
            elif action == 'cancel':
                self.state.update(usb_setup=None, message='已取消识别，请连接设备后重新初始化')
            elif action == 'next' and setup:
                devices = set(self.port_scanner())
                if setup['stage'] == 'unplug':
                    self.state['usb_setup'] = {'stage':'fixture', 'baseline':sorted(devices)}
                    return
                previous = set(setup['baseline'])
                if setup['stage'] == 'downloader':
                    previous.add(setup['fixture'])
                added = devices - previous
                if not previous <= devices:
                    raise FixtureError('之前的串口设备已断开，请保持已连接设备不变，或取消后重新识别')
                if len(added) != 1:
                    raise FixtureError('没有检测到新增串口' if not added else
                                       '检测到多个新增串口，请只连接当前提示的设备，然后重试')
                device = added.pop()
                if setup['stage'] == 'fixture':
                    self.state['usb_setup'] = dict(setup, stage='downloader', fixture=device)
                else:
                    latest = json.loads((self.root / 'config.json').read_text(encoding='utf-8'))
                    latest.update(fixture_com_port=setup['fixture'], downloader_com_port=device)
                    write_json(self.root / 'config.json', latest)
                    self.config = latest
                    if self.hardware is not None:
                        self.hardware.apply_settings(latest)
                    self.state.update(usb_setup=None, phase='setup',
                                      message='串口已保存，请点击校准进行归零初始化后开始下载')
            else:
                raise FixtureError('USB 识别步骤无效')

    def calibration_begin(self, point):
        if point not in ('A', 'B', 'PCB'):
            raise FixtureError('校准点无效')
        with self.lock:
            if self.state['busy'] or self.state['calibration'] or self.state['usb_setup']:
                raise FixtureError('请先结束当前操作')
            if not self.state['initialized']:
                raise FixtureError('请先连接设备并完成归零初始化')
            panel = self.state['panel']
            if point == 'PCB':
                target = panel.get('first_pcb_position_steps')
                if target is None:
                    target = [round(self.config['reference_point_A_steps'][i] +
                                    panel['first_pcb_position_mm'][i] * self.config['MM_2_STEPS']) for i in range(2)]
            else:
                target = self.config[f'reference_point_{point}_steps']
            if not isinstance(target, list) or len(target) not in (2,3) or any(
                    type(n) is not int or not self.config['MIN_STEP'] <= n <= self.config['MAX_STEP'] for n in target):
                raise FixtureError('校准点必须是范围内的整数 step 坐标')
            session = dict(point=point, model=self.state['model'], position=None)
            self.state['calibration'] = session
            def work():
                position = self.hardware.calibration_move_to(target)
                with self.lock:
                    session['position'] = position
                    self.state.update(phase='calibrating', message='已到达校准点 XY，Z 保持安全高度，请手动调整')
            self._launch('calibrating', '正在抬升 Z 并移动到校准点…', work, allow_settings=True)

    def calibration_jog(self, axis, delta):
        if axis not in ('X', 'Y', 'Z') or type(delta) is not int or delta not in (-100,-10,10,100):
            raise FixtureError('请选择 XYZ 轴，每次只能调整 10 或 100 step')
        with self.lock:
            session = self.state['calibration']
            if not session or session['position'] is None:
                raise FixtureError('请先选择校准点')
            target = session['position']['XYZ'.index(axis)] + delta
            if not self.config['MIN_STEP'] <= target <= self.config['MAX_STEP']:
                raise FixtureError('调整位置超出允许的 step 范围')
            def work():
                position = self.hardware.calibration_jog(axis, delta)
                with self.lock:
                    session['position'] = position
                    self.state.update(phase='calibrating', message='调整完成，可以继续调整或保存')
            self._launch('calibrating', '正在调整坐标…', work, allow_settings=True)

    def calibration_finish(self, save):
        if type(save) is not bool:
            raise FixtureError('保存选项无效')
        with self.lock:
            session = self.state['calibration']
            if not session:
                raise FixtureError('没有正在进行的校准')
            def work():
                position = self.hardware.calibration_position() if save else None
                # 离开手动调整前抬 Z；放弃只放弃修改，不移动回旧的低位。
                self.hardware.calibration_lift()
                with self.lock:
                    if save:
                        point = session['point']
                        if point == 'PCB':
                            panel = read_panel(self.root, session['model'])
                            panel['first_pcb_position_steps'] = position
                            factor = self.config['MM_2_STEPS']
                            panel['first_pcb_position_mm'] = [(position[i] - self.config['reference_point_A_steps'][i]) / factor for i in range(2)]
                            write_json(self.root / 'pcb' / (session['model'] + '.json'), panel)
                            self.hardware.load_pcb_panelization(session['model'])
                            self.state['panel'] = panel
                        else:
                            latest = json.loads((self.root / 'config.json').read_text(encoding='utf-8'))
                            latest[f'reference_point_{point}_steps'] = position
                            write_json(self.root / 'config.json', latest)
                            self.config = latest
                            self.hardware.apply_settings(latest)
                    self.state.update(calibration=None, phase='ready',
                                      message='校准坐标已保存，Z 已抬至安全高度' if save else '已放弃修改，Z 已抬至安全高度')
            self._launch('calibrating', '正在保存并抬升 Z…' if save else '正在放弃修改并抬升 Z…', work, allow_settings=True)

    def shutdown(self):
        def work():
            if self.simulate:
                with self.lock:
                    self.state.update(phase='ready', message='模拟模式：已验证关机流程，未关闭电脑')
                return
            self.poweroff()
            with self.lock:
                self.state.update(phase='shutdown', initialized=False, message='正在关闭系统，请等待电源安全关闭')
        self._launch('shutdown', '正在关闭系统…', work, require_ready=False)

    @staticmethod
    def _poweroff():
        command = ['shutdown', '/s', '/t', '0'] if os.name == 'nt' else ['sudo', '-n', '/usr/sbin/poweroff']
        subprocess.run(command, check=True, timeout=10, capture_output=True)

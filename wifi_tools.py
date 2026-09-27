"""NetworkManager Wi-Fi operations; no shell interpolation or password logging."""
import os
import shutil
import subprocess
import threading


def split_fields(line):
    fields, current, escaped = [], '', False
    for char in line:
        if escaped:
            current += char
            escaped = False
        elif char == '\\':
            escaped = True
        elif char == ':':
            fields.append(current)
            current = ''
        else:
            current += char
    fields.append(current)
    return fields


class WifiManager:
    def __init__(self, simulate=False, runner=subprocess.run):
        self.simulate = simulate
        self.runner = runner
        self.lock = threading.Lock()
        self.state = dict(busy=False, message='点击扫描 Wi-Fi', networks=[])

    def snapshot(self):
        with self.lock:
            return dict(self.state, networks=[dict(n) for n in self.state['networks']])

    def _nmcli(self, args, password=None):
        if not shutil.which('nmcli'):
            raise ValueError('系统未安装 NetworkManager；请按升级说明安装后重试')
        try:
            result = self.runner(['nmcli', '--wait', '35', *args],
                                 input=(password + '\n') if password is not None else None,
                                 capture_output=True, text=True, encoding='utf-8',
                                 env=dict(os.environ, LC_ALL='C.UTF-8'), timeout=45)
        except subprocess.TimeoutExpired:
            raise ValueError('Wi-Fi 操作超时，请检查热点和密码后重试') from None
        if result.returncode:
            # Do not forward command output: secret prompts may contain credentials.
            raise ValueError(f'Wi-Fi 操作失败（{result.returncode}），请检查密码、无线网卡、Wi-Fi 国家设置及 NetworkManager 权限')
        return result.stdout

    def launch(self, operation, ssid='', password='', hidden=False):
        if operation not in ('scan', 'connect'):
            raise ValueError('Wi-Fi 操作无效')
        if operation == 'connect':
            if not isinstance(ssid, str) or not 1 <= len(ssid.encode('utf-8')) <= 32 or any(c in ssid for c in '\x00\r\n'):
                raise ValueError('Wi-Fi 名称必须为 1～32 字节')
            if not isinstance(password, str) or len(password) > 128 or any(c in password for c in '\x00\r\n'):
                raise ValueError('Wi-Fi 密码格式无效')
            if type(hidden) is not bool:
                raise ValueError('隐藏热点参数无效')
        with self.lock:
            if self.state['busy']:
                raise ValueError('Wi-Fi 正在操作，请稍候')
            self.state.update(busy=True, message='正在扫描…' if operation == 'scan' else '正在连接，最长约 45 秒…')

        def run():
            try:
                if self.simulate:
                    networks = [dict(ssid='FEETECH-Factory', signal=92, security='WPA2', active=operation == 'connect'),
                                dict(ssid='Workshop-Guest', signal=68, security='--', active=False)]
                else:
                    self._nmcli(['radio', 'wifi', 'on'])
                    if operation == 'connect':
                        self._nmcli(['--ask', 'device', 'wifi', 'connect', ssid, 'hidden', 'yes' if hidden else 'no'], password=password)
                    output = self._nmcli(['--terse', '--escape', 'yes', '--fields', 'IN-USE,SSID,SIGNAL,SECURITY',
                                          'device', 'wifi', 'list', '--rescan', 'yes' if operation == 'scan' else 'no'])
                    networks, seen = [], set()
                    for line in output.splitlines():
                        fields = split_fields(line)
                        if len(fields) != 4:
                            continue
                        active, name, signal, security = fields
                        if not name or (name, security) in seen:
                            continue
                        seen.add((name, security))
                        networks.append(dict(ssid=name, signal=int(signal), security=security, active=active == '*'))
                with self.lock:
                    self.state.update(networks=networks, message='已连接并保存，开机自动重连' if operation == 'connect' else '扫描完成；选择热点后输入密码')
            except Exception as exc:
                with self.lock:
                    self.state['message'] = str(exc)
            finally:
                with self.lock:
                    self.state['busy'] = False
        threading.Thread(target=run, daemon=True, name='wifi-settings').start()

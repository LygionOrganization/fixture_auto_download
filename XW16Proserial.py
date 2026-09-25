import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox
import serial.tools.list_ports
import threading
import time
import sys
import json
import os

# ---------- 日志重定向 ----------
class GuiLogger:
    def __init__(self, text_widget):
        self.text_widget = text_widget
    def write(self, message):
        self.text_widget.insert(tk.END, message)
        self.text_widget.see(tk.END)
        self.text_widget.update_idletasks()
    def flush(self):
        pass

# ---------- 命令定义 ----------
COMMANDS = {
    "启动烧录 (P)": {
        "code": "P",
        "desc": "启动一次烧录。格式：`P<序列号8>|<通道掩码8>|<镜像号4>|<条码hex>|\\n",
        "params": [
            {"name": "序列号 (8位)", "default": "88888888"},
            {"name": "通道掩码 (8位)", "default": "00000001"},
            {"name": "镜像号 (4位)", "default": "0001"},
            {"name": "条码hex (可空)", "default": ""},
        ]
    },
    "查询上次烧录结果 (C)": {
        "code": "C",
        "desc": "查询上次烧录结果(镜像号、校验和、剩余次数、状态)。格式：`C<序列号8>|<通道掩码8>|\\n",
        "params": [
            {"name": "序列号 (8位)", "default": "88888888"},
            {"name": "通道掩码 (8位)", "default": "00000001"},
        ]
    },
    "查询上次结果含UID (U)": {
        "code": "U",
        "desc": "查询上次烧录结果及芯片UID(需固件>=20240103000000)。格式：`U<序列号8>|<通道掩码8>|\\n",
        "params": [
            {"name": "序列号 (8位)", "default": "88888888"},
            {"name": "通道掩码 (8位)", "default": "00000001"},
        ]
    },
    "清除上次结果 (F)": {
        "code": "F",
        "desc": "清除上次烧录结果。格式：`F<序列号8>|<通道掩码8>|\\n",
        "params": [
            {"name": "序列号 (8位)", "default": "88888888"},
            {"name": "通道掩码 (8位)", "default": "00000001"},
        ]
    },
    "查询镜像主校验和 (Q)": {
        "code": "Q",
        "desc": "查询指定镜像号的主校验和。格式：`Q<序列号8>|<命令编码8>|<镜像号4>|\\n",
        "params": [
            {"name": "序列号 (8位)", "default": "88888888"},
            {"name": "命令编码 (8位)", "default": "00000001"},
            {"name": "镜像号 (4位)", "default": "0001"},
        ]
    },
}

# ---------- 公共辅助函数 ----------
CHANNEL_MAP = {
    "00000001": "A 通道",
    "00000002": "B 通道",
    "00000003": "A + B 双通道",
}

STATUS_MAP = {
    "0": "✅ 上次烧录成功",
    "1": "❌ 上次烧录失败",
    "2": "🔄 上次烧录结果被清空过",
    "3": "⏳ 开机后此通道还没烧录过芯片",
}

def _clean_response(resp):
    if not resp:
        return ""
    data = resp.strip()
    if data.startswith('`'):
        data = data[1:]
    return data.strip()

def _parse_channel(mask):
    return CHANNEL_MAP.get(mask, f"未知（{mask}）")

def _parse_mirror(mirror):
    if mirror == "9999" or mirror == "0000":
        return "无（尚未烧录）"
    try:
        return f"{int(mirror)}（十进制）"
    except ValueError:
        return mirror

def _parse_checksum(checksum):
    cs = checksum.upper().strip()
    if not cs:
        return "无（尚未烧录）"
    if "IMAGE" in cs or "NOT" in cs or "EXIST" in cs:
        return "无（镜像不存在）"
    if cs == "FFFFFFFF" or cs == "FFFFFFFFFFFFFFFF":
        return "无（尚未烧录）"
    if all(c in 'Ff' for c in cs):
        return "无（尚未烧录）"
    if all(c in '0' for c in cs):
        return "无（尚未烧录）"
    return f"0x{cs}"

def _parse_remain(remain):
    r = remain.strip()
    if not r:
        return "未知"
    if all(c in 'Ff' for c in r):
        return "无限次（或尚未烧录）"
    try:
        return f"{int(r, 16)} 次"
    except ValueError:
        return f"未知（原始值 {r}）"

def _parse_status(status):
    s = status.strip().lstrip('0') or '0'
    return STATUS_MAP.get(s, f"未知状态（原始值 {status}）")

def _format_remain_display(remain_raw):
    remain_raw = remain_raw.strip()
    if not remain_raw:
        return "未知", None
    if all(c in 'Ff' for c in remain_raw):
        return "无限次", None
    try:
        return f"{int(remain_raw, 16)} 次", int(remain_raw, 16)
    except ValueError:
        return f"未知（原始值 {remain_raw}）", None

def _is_mirror_not_exist(checksum_str):
    cs = checksum_str.strip().upper()
    if cs.startswith('0X'):
        cs = cs[2:]
    if not cs:
        return True
    if "IMAGE" in cs or "NOT" in cs or "EXIST" in cs:
        return True
    if not all(c in '0123456789ABCDEF' for c in cs):
        return True
    if all(c == '0' for c in cs):
        return True
    if all(c == 'F' for c in cs):
        return True
    return False

# ---------- 响应解析器 ----------
def parse_c_response(resp):
    try:
        data = _clean_response(resp)
        if not data:
            return "⏰ 未收到响应（超时）"
        if not data.startswith('C'):
            return f"❓ 响应不是 C 命令格式：{resp}"
        parts = data.split('|')
        if len(parts) < 6:
            return f"❓ 响应字段不足（预期≥6，实际 {len(parts)}）：{resp}"
        sn          = parts[0][1:]
        channel     = _parse_channel(parts[1].strip())
        mirror      = _parse_mirror(parts[2].strip())
        checksum    = _parse_checksum(parts[3].strip())
        remain      = _parse_remain(parts[4].strip())
        status      = _parse_status(parts[5].strip())
        return (
            f"【查询上次烧录结果（C 命令）】\n"
            f"  序列号    : {sn}\n"
            f"  通道      : {channel}\n"
            f"  镜像号    : {mirror}\n"
            f"  主校验和  : {checksum}\n"
            f"  剩余次数  : {remain}\n"
            f"  状态      : {status}"
        )
    except Exception as e:
        return f"❓ 解析失败：{e}\n原始响应：{resp}"

def parse_u_response(resp):
    try:
        data = _clean_response(resp)
        if not data:
            return "⏰ 未收到响应（超时）"
        if not data.startswith('U'):
            return f"❓ 响应不是 U 命令格式：{resp}"
        parts = data.split('|')
        if len(parts) < 7:
            return f"❓ 响应字段不足（预期≥7，实际 {len(parts)}）：{resp}"
        sn          = parts[0][1:]
        channel     = _parse_channel(parts[1].strip())
        mirror      = _parse_mirror(parts[2].strip())
        checksum    = _parse_checksum(parts[3].strip())
        remain      = _parse_remain(parts[4].strip())
        status      = _parse_status(parts[5].strip())
        uid_block   = parts[6].strip()
        uid_text = "无"
        if uid_block and len(uid_block) >= 2:
            try:
                uid_len = int(uid_block[0:2], 16)
                if uid_len > 0 and len(uid_block) >= 2 + uid_len * 2:
                    uid_hex = uid_block[2:2 + uid_len * 2]
                    uid_bytes = [uid_hex[i:i+2] for i in range(0, len(uid_hex), 2)]
                    uid_text = " ".join(uid_bytes)
                    uid_text += f"\n             （共 {uid_len} 字节）"
                else:
                    uid_text = f"无有效数据（长度字段={uid_len}）"
            except Exception as e:
                uid_text = f"解析失败：{e}"
        return (
            f"【查询上次烧录结果（含 UID，U 命令）】\n"
            f"  序列号    : {sn}\n"
            f"  通道      : {channel}\n"
            f"  镜像号    : {mirror}\n"
            f"  主校验和  : {checksum}\n"
            f"  剩余次数  : {remain}\n"
            f"  状态      : {status}\n"
            f"  芯片 UID  : {uid_text}"
        )
    except Exception as e:
        return f"❓ 解析失败：{e}\n原始响应：{resp}"

def parse_q_response(resp):
    try:
        data = _clean_response(resp)
        if not data:
            return "⏰ 未收到响应（超时）"
        if not data.startswith('Q'):
            return f"❓ 响应不是 Q 命令格式：{resp}"
        parts = data.split('|')
        if len(parts) < 4:
            return f"❓ 响应字段不足（预期≥4，实际 {len(parts)}）：{resp}"
        sn       = parts[0][1:]
        cmd_code = parts[1].strip()
        mirror   = parts[2].strip()
        checksum = parts[3].strip()
        cmd_map = {
            "00000001": "查询镜像主校验和",
        }
        cmd_text = cmd_map.get(cmd_code, f"未知命令（{cmd_code}）")

        if _is_mirror_not_exist(checksum):
            mirror_status = "❌ 镜像不存在"
        else:
            mirror_status = f"✅ 镜像存在（校验和 0x{checksum}）"

        return (
            f"【查询镜像主校验和（Q 命令）】\n"
            f"  序列号    : {sn}\n"
            f"  查询类型  : {cmd_text}\n"
            f"  镜像号    : {mirror}\n"
            f"  主校验和  : {checksum}\n"
            f"  镜像状态  : {mirror_status}"
        )
    except Exception as e:
        return f"❓ 解析失败：{e}\n原始响应：{resp}"

def parse_f_response(resp):
    data = _clean_response(resp)
    if not data:
        return "✅ 清除命令已发送（编程器无返回内容）"
    return f"✅ 清除命令已发送\n  原始响应：{data}"

def _format_p_burn_result(result):
    if result is None:
        return "⏰ 烧录超时或无响应"

    if isinstance(result, dict) and 'error' in result:
        err = result['error']
        if err == 'mirror_not_found':
            return (
                f"❌ 编程器内不存在该镜像号：{result['mirror']}\n"
                f"  请确认编程器已注入该镜像，或改用其他镜像号"
            )
        if err == 'no_progress':
            last = result.get('last_result')
            extra = ""
            if last:
                extra = f"\n  最后状态：镜像={last['mirror']}, 状态码={last['status']}"
            return (
                "⚠️ 编程器未开始烧录（状态长时间无进展）\n"
                "  可能原因：\n"
                "    · 目标芯片未接入或接触不良\n"
                "    · 目标板未供电\n"
                "    · 编程器通道选择错误\n"
                "    · 芯片已加密或需要特殊处理" + extra
            )
        if err in ('clear_failed', 'mirror_check_failed'):
            return f"烧录准备失败：{err}，请检查串口通信"
        if err == 'timeout':
            last = result.get('last_result')
            extra = ""
            if last:
                extra = f"\n  最后状态：镜像={last['mirror']}, 状态码={last['status']}, 校验和={last['checksum']}"
            return (
                "⏰ 烧录超时（60秒）\n"
                "  可能原因：\n"
                "    · 芯片烧录时间超过 60 秒\n"
                "    · 编程器卡在烧录过程中\n"
                "    · 目标板供电不足" + extra
            )

    if result['success']:
        remain_display, _ = _format_remain_display(result['remain'])
        return (
            f"✅ 烧录成功！\n"
            f"  镜像号    : {result['mirror']}\n"
            f"  剩余次数  : {remain_display}\n"
            f"  主校验和  : {result['checksum']}"
        )
    else:
        return f"❌ 烧录失败，状态码: {result['status']}"

# ---------- 编程器控制 ----------
class XW16ProController:
    def __init__(self, port, baudrate=9600, timeout=2, sn="88888888",
                 channel="00000001", verbose=False):
        self.ser = serial.Serial(port, baudrate, timeout=timeout, write_timeout=0.5)
        self.sn = sn
        self.channel = channel
        self.verbose = verbose

    def _send(self, cmd, timeout=0.5, min_fields=0):
        self.ser.reset_input_buffer()
        self.ser.write(cmd.encode('ascii'))
        return self._read_response(timeout, cmd.lstrip('`')[0], min_fields)

    def _read_response(self, timeout=3.0, expected=None, min_fields=0):
        """收齐响应立即返回；兼容换行结束和字段齐全且以 | 结束的响应。"""
        response = ""
        self.last_raw_response = ""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            count = self.ser.in_waiting
            if count:
                response += self.ser.read(count).decode('ascii', errors='replace')
                self.last_raw_response = response
                # 丢弃其他指令的迟到响应，不把 F/P 回应当成 C/Q 回应。
                for frame in response.replace('`', '\n').splitlines(keepends=True):
                    line_ended = frame.endswith(('\n', '\r'))
                    frame = frame.strip()
                    if not frame or (expected and (not frame.startswith(expected) or len(frame.split('|')[0]) != 9)):
                        continue
                    fields = frame.split('|')
                    complete = (frame.endswith('|') and len(fields) >= min_fields + 1)
                    if complete or (line_ended and len(fields) >= min_fields):
                        return frame
            else:
                time.sleep(0.005)
        return None

    def _debug(self, msg):
        if self.verbose:
            print(msg)

    def check_mirror_exists(self, mirror_hex, timeout=3.0):
        response = self._send(f"`Q{self.sn}|00000001|{mirror_hex}|\n",
                              timeout=timeout, min_fields=4)
        if not response:
            return None
        parts = response.split('|')
        if parts[2].strip() != mirror_hex:
            return None
        return not _is_mirror_not_exist(parts[3])

    def clear_result(self):
        self._prepared = None
        self.ser.reset_input_buffer()
        self.ser.write(f"`F{self.sn}|{self.channel}|\n".encode('ascii'))

    def start_burn(self, mirror_hex, barcode_hex=""):
        self._prepared = None
        self.ser.reset_input_buffer()
        self.ser.write(f"`P{self.sn}|{self.channel}|{mirror_hex}|{barcode_hex}|\n".encode('ascii'))

    def query_result(self, timeout=0.5):
        resp = self._send(f"`C{self.sn}|{self.channel}|\n", timeout=timeout, min_fields=6)
        if resp:
            parts = resp.split('|')
            if parts[1].strip() != self.channel:
                return None
            status = parts[5].strip()
            if not status or not status.isascii() or not status.isdigit():
                return None
            return {'success': int(status) == 0, 'status': status,
                    'mirror': parts[2].strip(), 'checksum': parts[3].strip(),
                    'remain': parts[4].strip()}
        return None

    def reset_preparation(self):
        """新批次、换 PCB 或通信异常后重新检查镜像。"""
        self._mirror_check_key = None
        self._prepared = None

    def prepare_burn(self, mirror_hex, log_callback=None):
        """提前检查镜像并确认旧结果清除；不启动烧录。"""
        self._prepared = None
        log = log_callback or (lambda msg: None)
        key = (self.sn, self.channel, mirror_hex)
        if getattr(self, '_mirror_check_key', None) != key:
            log("[状态] 检查镜像是否存在...")
            exists = self.check_mirror_exists(mirror_hex)
            if exists is False:
                self._mirror_check_key = None
                return {'error': 'mirror_not_found', 'mirror': mirror_hex}
            if exists is None:
                log(f"[状态] Q 查询未获得有效响应，继续尝试烧录；原始响应={getattr(self, 'last_raw_response', '')!r}")
            # 记录本批已尝试查询；无响应也不在每块 PCB 上重复等待。
            # 这里只跳过重复 Q 查询，不跳过每次清除确认或最终结果验证。
            self._mirror_check_key = key
        log("[状态] 清除并确认上次结果...")
        self.clear_result()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            res = self.query_result(timeout=min(0.5, max(0, deadline - time.monotonic())))
            if res and int(res['status']) == 2:
                self._prepared = key
                return None
            time.sleep(0.05)
        self.reset_preparation()
        return {'error': 'clear_failed', 'raw_response': getattr(self, 'last_raw_response', '')}

    def start_burn_and_wait(self, mirror_hex, barcode_hex="", timeout=60, poll=0.2,
                             log_callback=None):
        log = log_callback or (lambda msg: None)
        key = (self.sn, self.channel, mirror_hex)
        if getattr(self, '_prepared', None) != key:
            error = self.prepare_burn(mirror_hex, log_callback)
            if error:
                return error
        # 准备状态只能使用一次；下一块必须重新清除旧结果。
        self._prepared = None
        log("[状态] 发送启动烧录命令...")
        self.start_burn(mirror_hex, barcode_hex)
        deadline = time.monotonic() + timeout
        last_res = None
        idle_since = None
        while time.monotonic() < deadline:
            res = self.query_result(timeout=min(0.5, max(0, deadline - time.monotonic())))
            now = time.monotonic()
            if res:
                last_res = res
                status = int(res['status'])
                if status in (0, 1) and res['mirror'] == mirror_hex:
                    return res
                if status in (2, 3):
                    if status == 3:
                        self._mirror_check_key = None
                    if idle_since is None:
                        idle_since = now
                    if now - idle_since >= 10.0:
                        self.reset_preparation()
                        return {'error': 'no_progress', 'last_result': res}
                else:
                    idle_since = None
            else:
                idle_since = None
            time.sleep(min(poll, max(0, deadline - time.monotonic())))
        self.reset_preparation()
        return {'error': 'timeout', 'last_result': last_res}

    def close(self):
        if self.ser.is_open:
            self.ser.close()

# ---------- GUI 主程序 ----------
class XW16ProApp:
    def __init__(self, root):
        self.root = root
        root.title("XW16Pro 编程器自动烧录工具")
        root.geometry("950x700")

        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill='both', expand=True, padx=5, pady=5)

        self.burn_page = ttk.Frame(self.notebook)
        self.notebook.add(self.burn_page, text="自动烧录")

        self.cmd_page = ttk.Frame(self.notebook)
        self.notebook.add(self.cmd_page, text="命令调试")

        self.db_file = "mirror_db.json"
        self.load_mirror_db()
        self.burning = False

        self._build_burn_page()
        self._build_cmd_page()

        if self.mirror_options:
            self.update_info_display(0)

        self.root.after(1000, self.auto_refresh_ports)

    # ==================== 自动烧录页面 ====================
    def _build_burn_page(self):
        page = self.burn_page
        page.columnconfigure(0, weight=0)
        page.columnconfigure(1, weight=1)
        page.columnconfigure(2, weight=0)
        page.columnconfigure(3, weight=0)
        page.columnconfigure(4, weight=0)
        page.rowconfigure(7, weight=1)

        ttk.Label(page, text="串口号:").grid(row=0, column=0, padx=5, pady=5, sticky='w')
        self.port_var = tk.StringVar()
        self.port_combo = ttk.Combobox(page, textvariable=self.port_var, width=20)
        self.port_combo.grid(row=0, column=1, padx=5, pady=5, sticky='ew')
        self.refresh_ports()
        ttk.Button(page, text="刷新", command=self.refresh_ports).grid(row=0, column=2, padx=5, pady=5)

        ttk.Label(page, text="波特率:").grid(row=0, column=3, padx=5, pady=5, sticky='e')
        self.baud_var = tk.StringVar(value="9600")
        baud_options = ["9600", "19200", "38400", "57600", "115200", "230400", "460800"]
        self.baud_combo = ttk.Combobox(page, textvariable=self.baud_var,
                                       width=10, values=baud_options, state='readonly')
        self.baud_combo.grid(row=0, column=4, padx=5, pady=5, sticky='w')

        ttk.Label(page, text="选择镜像:").grid(row=1, column=0, padx=5, pady=5, sticky='w')
        self.mirror_var = tk.StringVar()
        self.mirror_combo = ttk.Combobox(page, textvariable=self.mirror_var, width=60)
        self.mirror_combo.grid(row=1, column=1, columnspan=3, padx=5, pady=5, sticky='ew')
        self.refresh_mirror_combo()
        if self.mirror_options:
            self.mirror_combo.current(0)
        self.mirror_combo.bind('<<ComboboxSelected>>', self.on_mirror_selected)

        self.info_frame = ttk.LabelFrame(page, text="镜像详细信息", padding=5)
        self.info_frame.grid(row=2, column=0, columnspan=4, padx=5, pady=5, sticky='ew')
        self.info_frame.columnconfigure(0, weight=1)
        self.info_text = tk.StringVar()
        self.info_label = ttk.Label(self.info_frame, textvariable=self.info_text, justify='left')
        self.info_label.grid(row=0, column=0, sticky='ew', padx=5, pady=2)
        self.info_label.bind('<Configure>', self.update_wraplength)

        self.manual_frame = ttk.Frame(page)
        self.manual_frame.grid(row=3, column=0, columnspan=4, padx=5, pady=5, sticky='ew')
        ttk.Label(self.manual_frame, text="手动输入镜像号:").pack(side='left', padx=5)
        self.manual_mirror_var = tk.StringVar()
        self.manual_entry = ttk.Entry(self.manual_frame, textvariable=self.manual_mirror_var, width=10)
        self.manual_entry.pack(side='left', padx=5)
        ttk.Button(self.manual_frame, text="使用此号", command=self.use_manual_mirror).pack(side='left', padx=2)
        ttk.Button(self.manual_frame, text="➕ 添加镜像", command=self.add_mirror_dialog).pack(side='left', padx=2)
        ttk.Button(self.manual_frame, text="🗑️ 删除镜像", command=self.delete_mirror).pack(side='left', padx=2)

        self.channel_frame = ttk.Frame(page)
        self.channel_frame.grid(row=4, column=0, columnspan=4, padx=5, pady=5, sticky='w')
        ttk.Label(self.channel_frame, text="通道:").pack(side='left', padx=5)
        self.channel_var = tk.StringVar(value="00000001")
        ttk.Radiobutton(self.channel_frame, text="A通道", variable=self.channel_var, value="00000001").pack(side='left', padx=5)
        ttk.Radiobutton(self.channel_frame, text="B通道", variable=self.channel_var, value="00000002").pack(side='left', padx=5)
        ttk.Radiobutton(self.channel_frame, text="双通道", variable=self.channel_var, value="00000003").pack(side='left', padx=5)

        self.burn_frame = ttk.Frame(page)
        self.burn_frame.grid(row=5, column=0, columnspan=4, pady=10, sticky='ew')
        self.burn_frame.columnconfigure(0, weight=1)
        self.burn_frame.columnconfigure(1, weight=0)
        self.burn_frame.columnconfigure(2, weight=1)
        self.burn_btn = ttk.Button(self.burn_frame, text="开始烧录", width=20, command=self.start_burn_thread)
        self.burn_btn.grid(row=0, column=1, padx=5, pady=5)

        ttk.Label(page, text="运行日志:").grid(row=6, column=0, padx=5, sticky='w')
        self.log_text = scrolledtext.ScrolledText(page, height=12, width=80, state='normal')
        self.log_text.grid(row=7, column=0, columnspan=5, padx=5, pady=5, sticky='nsew')

        sys.stdout = GuiLogger(self.log_text)
        sys.stderr = GuiLogger(self.log_text)

    # ==================== 命令调试页面 ====================
    def _build_cmd_page(self):
        page = self.cmd_page
        page.columnconfigure(0, weight=0)
        page.columnconfigure(1, weight=1)
        page.rowconfigure(6, weight=1)

        ttk.Label(page, text="选择命令:").grid(row=0, column=0, padx=5, pady=8, sticky='w')
        self.cmd_var = tk.StringVar()
        self.cmd_combo = ttk.Combobox(page, textvariable=self.cmd_var,
                                      values=list(COMMANDS.keys()), state='readonly', width=35)
        self.cmd_combo.grid(row=0, column=1, padx=5, pady=8, sticky='w')
        self.cmd_combo.current(0)
        self.cmd_combo.bind('<<ComboboxSelected>>', self.on_command_selected)

        self.cmd_desc_var = tk.StringVar()
        self.cmd_desc_label = ttk.Label(page, textvariable=self.cmd_desc_var,
                                        foreground='blue', wraplength=800, justify='left')
        self.cmd_desc_label.grid(row=1, column=0, columnspan=2, padx=5, pady=5, sticky='w')

        self.param_frame = ttk.LabelFrame(page, text="命令参数", padding=5)
        self.param_frame.grid(row=2, column=0, columnspan=2, padx=5, pady=5, sticky='ew')
        self.param_widgets = {}

        btn_frame = ttk.Frame(page)
        btn_frame.grid(row=3, column=0, columnspan=2, pady=10)
        ttk.Button(btn_frame, text="发送命令", width=15, command=self.send_custom_command).pack(side='left', padx=5)
        ttk.Button(btn_frame, text="清空接收区", width=15, command=self.clear_cmd_log).pack(side='left', padx=5)

        ttk.Label(page, text="命令预览:").grid(row=4, column=0, padx=5, pady=5, sticky='nw')
        self.cmd_preview_var = tk.StringVar()
        self.cmd_preview_label = ttk.Label(page, textvariable=self.cmd_preview_var,
                                           foreground='green', wraplength=800, justify='left')
        self.cmd_preview_label.grid(row=4, column=1, padx=5, pady=5, sticky='w')

        ttk.Label(page, text="接收/结果:").grid(row=5, column=0, padx=5, pady=5, sticky='nw')
        self.cmd_log_text = scrolledtext.ScrolledText(page, height=15, width=80, state='normal',
                                                      font=('Consolas', 10))
        self.cmd_log_text.grid(row=6, column=0, columnspan=2, padx=5, pady=5, sticky='nsew')

        self.on_command_selected(None)

    def on_command_selected(self, event):
        cmd_name = self.cmd_var.get()
        if cmd_name not in COMMANDS:
            return
        cmd_info = COMMANDS[cmd_name]
        self.cmd_desc_var.set(f"说明：{cmd_info['desc']}")

        for widget in self.param_frame.winfo_children():
            widget.destroy()
        self.param_widgets = {}

        for i, param in enumerate(cmd_info['params']):
            ttk.Label(self.param_frame, text=param['name'] + ":").grid(
                row=i, column=0, padx=5, pady=3, sticky='w')
            var = tk.StringVar(value=param['default'])
            entry = ttk.Entry(self.param_frame, textvariable=var, width=40)
            entry.grid(row=i, column=1, padx=5, pady=3, sticky='w')
            self.param_widgets[param['name']] = var
            var.trace_add('write', lambda *args: self.update_cmd_preview())

        self.update_cmd_preview()

    def build_command_string(self):
        cmd_name = self.cmd_var.get()
        if cmd_name not in COMMANDS:
            return None
        cmd_info = COMMANDS[cmd_name]
        params = [self.param_widgets[p['name']].get() for p in cmd_info['params']]
        cmd = f"`{cmd_info['code']}" + "|".join(params) + "|\n"
        return cmd

    def update_cmd_preview(self):
        cmd = self.build_command_string()
        if cmd:
            display = cmd.replace('\n', '\\n')
            self.cmd_preview_var.set(display)

    def clear_cmd_log(self):
        self.cmd_log_text.delete('1.0', tk.END)

    def send_custom_command(self):
        if self.burning:
            messagebox.showwarning("提示", "自动烧录正在进行中，请等待完成后重试")
            return

        port = self.port_var.get().strip()
        if not port:
            messagebox.showerror("错误", "请先在'自动烧录'页面选择串口")
            return
        try:
            baudrate = int(self.baud_var.get())
        except ValueError:
            messagebox.showerror("错误", "波特率无效")
            return

        cmd = self.build_command_string()
        if not cmd:
            messagebox.showerror("错误", "无法构建命令")
            return

        cmd_code = COMMANDS[self.cmd_var.get()]['code']
        mirror_for_p = None
        barcode_for_p = ""
        if cmd_code == 'P':
            mirror_for_p = self.param_widgets["镜像号 (4位)"].get().strip()
            barcode_for_p = self.param_widgets["条码hex (可空)"].get().strip()

        thread = threading.Thread(target=self._send_cmd_worker,
                                  args=(port, baudrate, cmd, cmd_code, mirror_for_p, barcode_for_p))
        thread.daemon = True
        thread.start()

    def _send_cmd_worker(self, port, baudrate, cmd, cmd_code, mirror_for_p=None, barcode_for_p=""):
        controller = None
        try:
            controller = XW16ProController(port, baudrate=baudrate, verbose=True)
            display_cmd = cmd.replace('\n', '\\n')
            self.cmd_log_text.insert(tk.END, f"[发送] {display_cmd}\n")
            self.cmd_log_text.see(tk.END)
            self.root.update_idletasks()

            if cmd_code == 'P':
                if not mirror_for_p:
                    self.cmd_log_text.insert(tk.END, "[错误] 未提供镜像号\n")
                    return

                def ui_log(msg):
                    self.cmd_log_text.insert(tk.END, f"{msg}\n")
                    self.cmd_log_text.see(tk.END)
                    self.root.update_idletasks()

                result = controller.start_burn_and_wait(
                    mirror_for_p,
                    barcode_hex=barcode_for_p,
                    timeout=60, poll=0.5,
                    log_callback=ui_log
                )
                formatted = _format_p_burn_result(result)
                self.cmd_log_text.insert(tk.END, f"[结果]\n{formatted}\n")
                self.cmd_log_text.insert(tk.END, "─" * 60 + "\n")
                self.cmd_log_text.see(tk.END)
                return

            controller.ser.write(cmd.encode())
            time.sleep(0.2)

            response = ""
            timeout_start = time.time()
            while time.time() - timeout_start < 3.0:
                if controller.ser.in_waiting:
                    data = controller.ser.read(controller.ser.in_waiting).decode(errors='ignore')
                    response += data
                    timeout_start = time.time()
                else:
                    time.sleep(0.05)
                    if response and time.time() - timeout_start > 0.5:
                        break

            if cmd_code == 'C':
                parsed = parse_c_response(response)
            elif cmd_code == 'U':
                parsed = parse_u_response(response)
            elif cmd_code == 'Q':
                parsed = parse_q_response(response)
            elif cmd_code == 'F':
                parsed = parse_f_response(response)
            else:
                parsed = f"响应：{response}"

            self.cmd_log_text.insert(tk.END, f"[结果]\n{parsed}\n")
            self.cmd_log_text.insert(tk.END, "─" * 60 + "\n")
            self.cmd_log_text.see(tk.END)
        except Exception as e:
            self.cmd_log_text.insert(tk.END, f"[错误] {e}\n")
            self.cmd_log_text.see(tk.END)
        finally:
            if controller:
                controller.close()

    # ==================== 镜像数据库管理 ====================
    def load_mirror_db(self):
        default_db = {
            "0006": {"sum": "0x01C0B589", "remain": 99, "file": "C2T-FT-GD32-CAN20A-SCS10-250707.xbin"},
            "0001": {"sum": "0x12345678", "remain": 50, "file": "ProjectA_v2.3.hex"},
            "0002": {"sum": "0xABCDEF01", "remain": 30, "file": "SensorModule.bin"}
        }
        if os.path.exists(self.db_file):
            try:
                with open(self.db_file, 'r', encoding='utf-8') as f:
                    self.mirror_db = json.load(f)
                for mid, info in self.mirror_db.items():
                    if 'sum' not in info: info['sum'] = "未知"
                    if 'remain' not in info: info['remain'] = 0
                    if 'file' not in info: info['file'] = "未知文件"
            except Exception:
                self.mirror_db = default_db
        else:
            self.mirror_db = default_db
            self.save_mirror_db()

    def save_mirror_db(self):
        try:
            with open(self.db_file, 'w', encoding='utf-8') as f:
                json.dump(self.mirror_db, f, indent=4, ensure_ascii=False)
        except Exception as e:
            print(f"保存失败: {e}")

    def refresh_mirror_combo(self):
        self.mirror_options = []
        for mid, info in self.mirror_db.items():
            self.mirror_options.append(f"{mid} - {info['file']}")
        self.mirror_combo['values'] = self.mirror_options
        if self.mirror_options and not self.mirror_var.get():
            self.mirror_combo.current(0)

    def update_wraplength(self, event=None):
        width = self.info_label.winfo_width()
        if width > 10:
            self.info_label.config(wraplength=width - 20)

    def on_mirror_selected(self, event):
        idx = self.mirror_combo.current()
        if idx >= 0:
            self.update_info_display(idx)
            selected = self.mirror_combo.get()
            mirror_id = selected.split(' - ')[0] if ' - ' in selected else selected
            self.manual_mirror_var.set(mirror_id)

    def update_info_display(self, idx):
        if idx < 0 or idx >= len(self.mirror_options):
            self.info_text.set("无信息")
            return
        selected = self.mirror_options[idx]
        mirror_id = selected.split(' - ')[0] if ' - ' in selected else selected
        info = self.mirror_db.get(mirror_id)
        if info:
            self.info_text.set(f"校验和: {info['sum']}  剩余次数: {info['remain']} 次\n文件: {info['file']}")
            self.root.after(10, self.update_wraplength)

    def use_manual_mirror(self):
        manual = self.manual_mirror_var.get().strip()
        if not manual:
            messagebox.showwarning("警告", "请输入镜像号")
            return
        if not manual.isdigit():
            messagebox.showerror("错误", "镜像号必须是十进制数字")
            return
        num = int(manual)
        if num < 1 or num > 9999:
            messagebox.showerror("错误", "镜像号必须在 1~9999 之间")
            return
        mirror_id = str(num).zfill(4)
        found = False
        for idx, opt in enumerate(self.mirror_options):
            if opt.startswith(mirror_id + " -"):
                self.mirror_combo.current(idx)
                self.update_info_display(idx)
                found = True
                break
        if not found:
            self.info_text.set(f"镜像 {mirror_id} 未在数据库中")

    def add_mirror_dialog(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("添加新镜像")
        dialog.geometry("400x250")
        dialog.transient(self.root)
        dialog.grab_set()

        ttk.Label(dialog, text="镜像号 (十进制, 1-9999):").grid(row=0, column=0, padx=5, pady=5, sticky='w')
        mirror_entry = ttk.Entry(dialog, width=10)
        mirror_entry.grid(row=0, column=1, padx=5, pady=5, sticky='w')

        ttk.Label(dialog, text="文件名:").grid(row=1, column=0, padx=5, pady=5, sticky='w')
        file_entry = ttk.Entry(dialog, width=30)
        file_entry.grid(row=1, column=1, padx=5, pady=5, sticky='w')

        ttk.Label(dialog, text="校验和 (如 0x12345678):").grid(row=2, column=0, padx=5, pady=5, sticky='w')
        sum_entry = ttk.Entry(dialog, width=20)
        sum_entry.grid(row=2, column=1, padx=5, pady=5, sticky='w')

        ttk.Label(dialog, text="剩余次数 (整数):").grid(row=3, column=0, padx=5, pady=5, sticky='w')
        remain_entry = ttk.Entry(dialog, width=10)
        remain_entry.grid(row=3, column=1, padx=5, pady=5, sticky='w')

        btn_frame = ttk.Frame(dialog)
        btn_frame.grid(row=4, column=0, columnspan=2, pady=10)

        def on_ok():
            mirror_str = mirror_entry.get().strip()
            if not mirror_str or not mirror_str.isdigit():
                messagebox.showerror("错误", "镜像号必须是十进制数字")
                return
            num = int(mirror_str)
            if num < 1 or num > 9999:
                messagebox.showerror("错误", "镜像号必须在 1~9999 之间")
                return
            mirror = str(num).zfill(4)
            if mirror in self.mirror_db:
                messagebox.showerror("错误", f"镜像 {mirror} 已存在")
                return
            file_name = file_entry.get().strip()
            if not file_name:
                messagebox.showerror("错误", "文件名不能为空")
                return
            sum_val = sum_entry.get().strip() or "未知"
            remain_str = remain_entry.get().strip()
            try:
                remain_val = int(remain_str) if remain_str else 0
            except ValueError:
                messagebox.showerror("错误", "剩余次数必须为整数")
                return

            self.mirror_db[mirror] = {"sum": sum_val, "remain": remain_val, "file": file_name}
            self.save_mirror_db()
            self.refresh_mirror_combo()
            for idx, opt in enumerate(self.mirror_options):
                if opt.startswith(mirror + " -"):
                    self.mirror_combo.current(idx)
                    self.update_info_display(idx)
                    self.manual_mirror_var.set(mirror)
                    break
            dialog.destroy()
            messagebox.showinfo("成功", f"镜像 {mirror} 已添加")

        ttk.Button(btn_frame, text="确定", command=on_ok).pack(side='left', padx=5)
        ttk.Button(btn_frame, text="取消", command=dialog.destroy).pack(side='left', padx=5)

    def delete_mirror(self):
        mirror = self.manual_mirror_var.get().strip()
        if not mirror:
            selected = self.mirror_combo.get()
            if ' - ' in selected:
                mirror = selected.split(' - ')[0]
            else:
                mirror = selected
        mirror = mirror.upper()
        if not mirror:
            messagebox.showwarning("警告", "请选择或输入镜像号")
            return
        if mirror not in self.mirror_db:
            messagebox.showerror("错误", f"镜像 {mirror} 不存在")
            return
        if not messagebox.askyesno("确认删除", f"删除镜像 {mirror} 吗？\n文件: {self.mirror_db[mirror]['file']}"):
            return
        del self.mirror_db[mirror]
        self.save_mirror_db()
        self.refresh_mirror_combo()
        self.info_text.set("镜像已删除")
        self.manual_mirror_var.set("")
        if self.mirror_options:
            self.mirror_combo.current(0)
            self.update_info_display(0)
            self.manual_mirror_var.set(self.mirror_options[0].split(' - ')[0])
        else:
            self.mirror_var.set("")
        messagebox.showinfo("成功", f"镜像 {mirror} 已删除")

    # ==================== 串口刷新 ====================
    def refresh_ports(self):
        current = self.port_var.get()
        ports = serial.tools.list_ports.comports()
        port_list = [p.device for p in ports]
        self.port_combo['values'] = port_list
        if current in port_list:
            self.port_var.set(current)
        elif port_list:
            self.port_var.set(port_list[0])
        else:
            self.port_var.set("")

    def auto_refresh_ports(self):
        if self.burning:
            self.root.after(2000, self.auto_refresh_ports)
            return
        try:
            current = self.port_var.get()
            ports = serial.tools.list_ports.comports()
            port_list = [p.device for p in ports]
            if port_list != list(self.port_combo['values']):
                self.port_combo['values'] = port_list
                if current in port_list:
                    self.port_var.set(current)
                elif port_list:
                    self.port_var.set(port_list[0])
                else:
                    self.port_var.set("")
        except Exception as e:
            print(f"自动刷新串口失败: {e}")
        finally:
            self.root.after(2000, self.auto_refresh_ports)

    # ==================== 日志 ====================
    def log(self, msg):
        self.log_text.insert(tk.END, msg + "\n")
        self.log_text.see(tk.END)
        self.root.update_idletasks()

    # ==================== 烧录（自动烧录页：简洁日志） ====================
    def start_burn_thread(self):
        if self.burning:
            messagebox.showwarning("提示", "烧录进行中")
            return
        port = self.port_var.get().strip()
        if not port:
            messagebox.showerror("错误", "请选择串口")
            return
        try:
            baudrate = int(self.baud_var.get())
        except ValueError:
            messagebox.showerror("错误", "波特率无效")
            return

        manual = self.manual_mirror_var.get().strip()
        if manual:
            if not manual.isdigit():
                messagebox.showerror("错误", "镜像号必须是十进制数字")
                return
            num = int(manual)
            if num < 1 or num > 9999:
                messagebox.showerror("错误", "镜像号必须在 1~9999 之间")
                return
            mirror = str(num).zfill(4)
        else:
            selected = self.mirror_combo.get()
            if ' - ' in selected:
                mirror = selected.split(' - ')[0]
            else:
                mirror = selected

        if not mirror or len(mirror) != 4 or not mirror.isdigit():
            messagebox.showerror("错误", "镜像号必须是4位十进制数字，例如 0006")
            return

        channel = self.channel_var.get()
        self.burning = True
        self.burn_btn.config(state='disabled')

        thread = threading.Thread(target=self.burn_worker, args=(port, baudrate, mirror, channel))
        thread.daemon = True
        thread.start()

    def burn_worker(self, port, baudrate, mirror, channel):
        controller = None
        try:
            controller = XW16ProController(port, baudrate=baudrate, sn="88888888",
                                            channel=channel, verbose=False)

            # 标题
            self.log("========== 开始烧录 ==========")

            result = controller.start_burn_and_wait(mirror, timeout=60, poll=0.5)

            if result:
                if isinstance(result, dict) and 'error' in result:
                    err = result['error']
                    if err == 'mirror_not_found':
                        self.log(f"❌ 编程器内不存在该镜像号：{result['mirror']}")
                        self.log("   请确认编程器已注入该镜像，或改用其他镜像号")
                        return
                    if err == 'no_progress':
                        self.log("❌ 烧录失败：编程器未开始烧录")
                        self.log("   可能原因：")
                        self.log("     · 目标芯片未接入或接触不良")
                        self.log("     · 目标板未供电")
                        self.log("     · 编程器通道选择错误")
                        return
                    if err in ('clear_failed', 'mirror_check_failed'):
                        self.log(f"烧录准备失败：{err}，请检查串口通信")
                        return
                    if err == 'timeout':
                        self.log("❌ 烧录超时（未获取到本次结果）")
                        return

                if result['success']:
                    remain_display, remain_dec = _format_remain_display(result['remain'])
                    self.log(f"✅ 成功！镜像: {result['mirror']}, 剩余: {remain_display}")

                    mirror_id = result['mirror']
                    if mirror_id in self.mirror_db and remain_dec is not None:
                        self.mirror_db[mirror_id]['remain'] = remain_dec
                        self.save_mirror_db()
                        self.root.after(0, self.update_info_display, self.mirror_combo.current())
                else:
                    self.log(f"❌ 烧录失败，状态码: {result['status']}")
            else:
                self.log("❌ 烧录超时（未获取到本次烧录结果）")
        except Exception as e:
            self.log(f"❌ 错误: {e}")
        finally:
            if controller:
                controller.close()
            self.burning = False
            self.root.after(0, self.enable_btn)

    def enable_btn(self):
        self.burn_btn.config(state='normal')


if __name__ == "__main__":
    root = tk.Tk()
    app = XW16ProApp(root)
    root.mainloop()
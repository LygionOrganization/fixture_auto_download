"""Small LAN helpers; no hardware access or third-party dependencies."""
import base64
import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile


def device_ips():
    candidates = []
    if sys.platform.startswith('linux'):
        try:
            candidates = subprocess.check_output(
                ['hostname', '-I'], text=True, timeout=2).split()
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            candidates = socket.gethostbyname_ex(socket.gethostname())[2]
        except OSError:
            pass
    addresses = []
    for value in candidates:
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            continue
        if address.version == 4 and not (address.is_loopback or address.is_unspecified or address.is_link_local):
            addresses.append(str(address))
    return sorted(set(addresses))


def import_pcb(root, body):
    name = body.get('name')
    if (not isinstance(name, str) or not name.endswith('.json') or
            name in ('.json', '..json') or any(c in name for c in '/\\:\x00') or
            any(ord(c) < 32 for c in name)):
        raise ValueError('需要不含路径的 .json 文件名')
    directory = Path(root) / 'pcb'
    directory.mkdir(exist_ok=True)
    target = directory / name
    def result(status):
        return {'status': status, 'name': name, 'directory': str(directory.resolve())}
    if target.exists():
        return result('skipped')
    content = base64.b64decode(body.get('content_base64', ''), validate=True)
    content = content.removeprefix(b'\xef\xbb\xbf')
    if not isinstance(json.loads(content.decode('utf-8-sig')), dict):
        raise ValueError('PCB JSON 顶层必须是对象')
    # Publish a complete file atomically. link() never overwrites an existing
    # name, including when multiple administrators upload at the same time.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix='.upload-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(0o644)
        try:
            os.link(temporary, target)
        except FileExistsError:
            return result('skipped')
        return result('created')
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

#!/usr/bin/env bash
# Run: sudo bash deploy/share-pi.sh <desktop-user>
set -euo pipefail
if [[ "$EUID" -ne 0 ]]; then echo 'Run with sudo.' >&2; exit 1; fi
APP_USER="${1:-${SUDO_USER:-}}"
if [[ -z "$APP_USER" || "$APP_USER" == root ]]; then
    echo 'Specify the Raspberry Pi desktop login user.' >&2; exit 1
fi
id "$APP_USER" >/dev/null
PROJECT_DIR="$(cd -- "$(dirname -- "$0")/.." && pwd)"
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y samba
# Check actual access instead of recursively changing existing file ownership.
if ! runuser -u "$APP_USER" -- test -w "$PROJECT_DIR"; then
    echo "User $APP_USER must have write access to $PROJECT_DIR first." >&2; exit 1
fi
CONF=/etc/samba/smb.conf
BACKUP="$(mktemp /etc/samba/smb.conf.backup.XXXXXX)"
cp -p -- "$CONF" "$BACKUP"
# Replace only our named share; preserve other shares and global settings.
python3 - "$CONF" "$PROJECT_DIR" "$APP_USER" <<'PY'
import pathlib
import re
import sys
path, project, user = sys.argv[1:]
conf = pathlib.Path(path)
text = conf.read_text()
text = re.sub(r'^\s*\[auto_download\]\s*\n.*?(?=^\s*\[|\Z)', '', text,
              flags=re.MULTILINE | re.DOTALL | re.IGNORECASE)
text += f'''
[auto_download]
    path = {project}
    browseable = yes
    read only = no
    guest ok = no
    valid users = {user}
    force user = {user}
    create mask = 0664
    directory mask = 0775
'''
conf.write_text(text)
PY
if ! testparm -s "$CONF" >/dev/null; then
    cp -p -- "$BACKUP" "$CONF"
    echo 'Invalid Samba configuration; original restored.' >&2; exit 1
fi
echo "Set a shared-folder password for $APP_USER (Windows will use this username/password):"
smbpasswd -a "$APP_USER"
smbpasswd -e "$APP_USER"
systemctl enable --now smbd
systemctl restart smbd
printf '\nShared folder: %s\n' "$PROJECT_DIR"
printf 'Windows Explorer: \\\\<Pi-IP>\\auto_download\nUsername: %s\n' "$APP_USER"
printf 'Pi addresses: '; hostname -I
printf 'Previous Samba configuration: %s\n' "$BACKUP"

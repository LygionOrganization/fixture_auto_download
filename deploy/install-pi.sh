#!/usr/bin/env bash
# Run: sudo bash deploy/install-pi.sh <desktop-user>
# The project must already be copied to its final path and config.json configured.
set -euo pipefail
if [[ "$EUID" -ne 0 ]]; then echo 'Run with sudo' >&2; exit 1; fi
APP_USER="${1:-${SUDO_USER:-}}"
if [[ -z "$APP_USER" || "$APP_USER" == root ]]; then echo 'Specify the desktop login user' >&2; exit 1; fi
id "$APP_USER" >/dev/null
if [[ ! "$APP_USER" =~ ^[a-z_][a-z0-9_-]*\$?$ ]]; then echo 'Unsupported user name' >&2; exit 1; fi
if ! command -v nmcli >/dev/null; then echo 'Install network-manager first: sudo apt install network-manager' >&2; exit 1; fi
APP_HOME="$(getent passwd "$APP_USER" | cut -d: -f6)"
PROJECT_DIR="$(cd -- "$(dirname -- "$0")/.." && pwd)"
if [[ "$PROJECT_DIR" == *' '* ]]; then echo 'Use a project path without spaces' >&2; exit 1; fi
if [[ ! -x "$PROJECT_DIR/venv/bin/python" ]]; then echo 'Create venv and install requirements first; see README_GUI.md' >&2; exit 1; fi
usermod -aG dialout "$APP_USER"
# The service is not an interactive login session. Grant only NetworkManager
# operations needed for Wi-Fi, to this specific service user (no blanket sudo).
install -d -m 0755 /etc/polkit-1/rules.d
cat > /etc/polkit-1/rules.d/49-auto-download-wifi.rules <<EOF
polkit.addRule(function(action, subject) {
  if (subject.user == "$APP_USER" && [
    "org.freedesktop.NetworkManager.enable-disable-wifi",
    "org.freedesktop.NetworkManager.wifi.scan",
    "org.freedesktop.NetworkManager.network-control",
    "org.freedesktop.NetworkManager.settings.modify.system",
    "org.freedesktop.NetworkManager.settings.modify.own"
  ].indexOf(action.id) >= 0) return polkit.Result.YES;
});
EOF
chmod 0644 /etc/polkit-1/rules.d/49-auto-download-wifi.rules
chmod +x "$PROJECT_DIR/deploy/start-kiosk.sh"
cat > /etc/systemd/system/auto-download.service <<EOF
[Unit]
Description=Automatic PCB download fixture
After=network.target

[Service]
Type=simple
User=$APP_USER
SupplementaryGroups=dialout
WorkingDirectory=$PROJECT_DIR
ExecStart=$PROJECT_DIR/venv/bin/python $PROJECT_DIR/ui_server.py --no-browser
Environment=PYTHONUNBUFFERED=1
# No automatic process restart: a restart performs physical homing.
Restart=no

[Install]
WantedBy=multi-user.target
EOF
# Authorize only the exact poweroff operation used by the confirmation dialog.
POWER_RULE="$(mktemp)"
printf '%s ALL=(root) NOPASSWD: /usr/sbin/poweroff\n' "$APP_USER" > "$POWER_RULE"
visudo -cf "$POWER_RULE"
install -m 0440 "$POWER_RULE" /etc/sudoers.d/auto-download-poweroff
rm -f -- "$POWER_RULE"
install -d -o "$APP_USER" -g "$(id -gn "$APP_USER")" "$APP_HOME/.config/autostart"
cat > "$APP_HOME/.config/autostart/auto-download-kiosk.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Auto Download Fixture
Exec=$PROJECT_DIR/deploy/start-kiosk.sh
Terminal=false
X-GNOME-Autostart-enabled=true
EOF
chown "$APP_USER:$(id -gn "$APP_USER")" "$APP_HOME/.config/autostart/auto-download-kiosk.desktop"
systemctl daemon-reload
systemctl enable auto-download.service
printf 'Installed. Configure desktop auto-login and 1024x600 display, then reboot.\n'
printf 'To start now (will home the fixture): sudo systemctl start auto-download\n'

#!/usr/bin/env bash
# 基于 Linux 系统的调频广播监测系统 —— Linux 一键部署（Debian/Ubuntu 系）
# 注意：本脚本是早期按 RTL-SDR（USB 接收机）写的通用部署；接 ASI8921 接收卡的机器
#       请按仓库根目录的 DEPLOY_ASI8921.md 手工部署（驱动、固件、卡号、LIBHPI_DEV 都有要求）。
# 用法： sudo bash ops/install.sh
# 安装后： 浏览器访问 http://<服务器IP>:8080   （systemctl status fm-monitor 查看状态）
set -euo pipefail

APP_DIR=/opt/fm-monitor
RUN_USER=fmmon
SERVICE=fm-monitor
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

log() { printf '\033[1;36m[install]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 root 或 sudo 运行"

log "安装系统依赖（python3-venv / rtl-sdr / ffmpeg）"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip rtl-sdr ffmpeg curl

log "创建运行用户 $RUN_USER"
id -u "$RUN_USER" >/dev/null 2>&1 || useradd -r -m -d /var/lib/fm-monitor -s /usr/sbin/nologin "$RUN_USER"

log "复制程序到 $APP_DIR"
mkdir -p "$APP_DIR"
rsync -a --delete \
  --exclude '.venv' --exclude '__pycache__' --exclude 'metrics.db' \
  --exclude 'logs' --exclude 'recordings' \
  "$SRC_DIR"/ "$APP_DIR"/
mkdir -p "$APP_DIR/logs" "$APP_DIR/recordings"

log "创建虚拟环境并安装 Python 依赖"
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

[ -f "$APP_DIR/config.yaml" ] || die "$APP_DIR/config.yaml 缺失，请先放置配置文件"

log "写入 udev 规则（USB 接收机对普通用户可读写）"
cat > /etc/udev/rules.d/20-rtlsdr.rules <<'EOF'
# RTL-SDR / RTL2832U 系列
SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2838", GROUP="plugdev", MODE="0666"
SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2832", GROUP="plugdev", MODE="0666"
EOF

log "按序列号固定设备序号（避免重启后 /dev 顺序变化）"
cat > /etc/udev/rules.d/21-rtlsdr-serial.rules <<'EOF'
# 把每只接收机的序列号写死成 rtl0..rtl5 软链；先执行 rtl_test -t 查看序列号，再按需改动。
# SUBSYSTEM=="usb", ATTRS{serial}=="00000001", SYMLINK+="rtl0"
# SUBSYSTEM=="usb", ATTRS{serial}=="00000002", SYMLINK+="rtl1"
EOF
udevadm control --reload-rules && udevadm trigger || true
usermod -aG plugdev "$RUN_USER" || true

log "安装 systemd 服务"
install -m 644 "$SRC_DIR/ops/fm-monitor.service" "/etc/systemd/system/$SERVICE.service"
# 环境变量（可按需修改端口/配置路径）
if [ ! -f /etc/fm-monitor.env ]; then
  cat > /etc/fm-monitor.env <<EOF
# FM_CONFIG=$APP_DIR/config.yaml
# 可选：FM_MOCK=1 用合成信号源跑通界面
EOF
fi

chown -R "$RUN_USER:$RUN_USER" "$APP_DIR"
systemctl daemon-reload
systemctl enable --now "$SERVICE"

log "完成"
systemctl --no-pager --lines=5 status "$SERVICE" || true
IP=$(hostname -I | awk '{print $1}')
echo
echo "  看板地址： http://${IP}:8080"
echo "  配置文件： $APP_DIR/config.yaml （改完 systemctl restart $SERVICE）"
echo "  日志目录： $APP_DIR/logs       录音目录： $APP_DIR/recordings"
echo "  场强标定： sudo -u $RUN_USER $APP_DIR/.venv/bin/python $APP_DIR/tools/calibrate.py --device 0 --freq 94.9 --gain 40 --level -60"

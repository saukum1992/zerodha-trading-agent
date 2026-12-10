#!/usr/bin/env bash
# Idempotently installs and enables `zerodha-capacity-monitor.{service,timer}`
# on an already-running OCI Zerodha VM without rebuilding the instance.
#
# Usage (on the OCI VM):
#   sudo bash /opt/zerodha-trading-agent/scripts/install_capacity_monitor_vm.sh
#
# Optional environment overrides:
#   APP_DIR=/opt/zerodha-trading-agent
#   INTERVAL_MINUTES=5
#   CAPACITY_SHAPE=VM.Standard.A1.Flex
#   CAPACITY_SIZES=2x12,2x8,1x6,1x4
#   CAPACITY_INCLUDE_MICRO=true
#   CAPACITY_OCPUS=2
#   CAPACITY_MEMORY_GB=12
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/zerodha-trading-agent}"
INTERVAL_MINUTES="${INTERVAL_MINUTES:-5}"
CAPACITY_SHAPE="${CAPACITY_SHAPE:-VM.Standard.A1.Flex}"
CAPACITY_SIZES="${CAPACITY_SIZES:-2x12,2x8,1x6,1x4}"
CAPACITY_INCLUDE_MICRO="${CAPACITY_INCLUDE_MICRO:-true}"
CAPACITY_OCPUS="${CAPACITY_OCPUS:-2}"
CAPACITY_MEMORY_GB="${CAPACITY_MEMORY_GB:-12}"

if [[ ! -f "$APP_DIR/scripts/monitor_oci_capacity.py" ]]; then
  echo "Missing $APP_DIR/scripts/monitor_oci_capacity.py — run sync-zerodha-repo.sh first." >&2
  exit 1
fi

if [[ -f /etc/default/zerodha-agent ]]; then
  grep -q '^OCI_CAPACITY_SHAPE=' /etc/default/zerodha-agent || echo "OCI_CAPACITY_SHAPE=$CAPACITY_SHAPE" >> /etc/default/zerodha-agent
  grep -q '^OCI_CAPACITY_SIZES=' /etc/default/zerodha-agent || echo "OCI_CAPACITY_SIZES=$CAPACITY_SIZES" >> /etc/default/zerodha-agent
  grep -q '^OCI_CAPACITY_INCLUDE_MICRO=' /etc/default/zerodha-agent || echo "OCI_CAPACITY_INCLUDE_MICRO=$CAPACITY_INCLUDE_MICRO" >> /etc/default/zerodha-agent
  grep -q '^OCI_CAPACITY_OCPUS=' /etc/default/zerodha-agent || echo "OCI_CAPACITY_OCPUS=$CAPACITY_OCPUS" >> /etc/default/zerodha-agent
  grep -q '^OCI_CAPACITY_MEMORY_GB=' /etc/default/zerodha-agent || echo "OCI_CAPACITY_MEMORY_GB=$CAPACITY_MEMORY_GB" >> /etc/default/zerodha-agent
fi

cat <<EOF > /usr/local/bin/check-oci-capacity.sh
#!/usr/bin/env bash
set -euo pipefail
APP_DIR="$APP_DIR"
if [[ -n "\${OCI_SECRET_OCID:-}" ]]; then
  TMP_ENV="/run/zerodha-capacity-monitor/agent.env"
  "\$APP_DIR/.venv/bin/python" /usr/local/bin/fetch-oci-vault-env.py "\$OCI_SECRET_OCID" "\$TMP_ENV"
  set -a
  # shellcheck disable=SC1090
  source "\$TMP_ENV"
  set +a
  rm -f "\$TMP_ENV"
fi
cd "\$APP_DIR"
exec "\$APP_DIR/.venv/bin/python" "\$APP_DIR/scripts/monitor_oci_capacity.py" \\
  --auth instance_principal \\
  --state-file "\$APP_DIR/data/oci_capacity_monitor_state.json"
EOF
chmod 0755 /usr/local/bin/check-oci-capacity.sh
rm -f /usr/local/bin/check-oci-flex-capacity.sh

cat <<EOF > /etc/systemd/system/zerodha-capacity-monitor.service
[Unit]
Description=Check OCI Always Free Capacity and Alert on Telegram
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=ubuntu
WorkingDirectory=$APP_DIR
RuntimeDirectory=zerodha-capacity-monitor
RuntimeDirectoryMode=0700
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=-/etc/default/zerodha-agent
ExecStart=/usr/local/bin/check-oci-capacity.sh
EOF
chmod 0644 /etc/systemd/system/zerodha-capacity-monitor.service

cat <<EOF > /etc/systemd/system/zerodha-capacity-monitor.timer
[Unit]
Description=Poll OCI capacity every $INTERVAL_MINUTES minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=${INTERVAL_MINUTES}min
AccuracySec=30s
Persistent=true

[Install]
WantedBy=timers.target
EOF
chmod 0644 /etc/systemd/system/zerodha-capacity-monitor.timer

systemctl daemon-reload
systemctl enable --now zerodha-capacity-monitor.timer
systemctl start zerodha-capacity-monitor.service
echo "Installed and triggered zerodha-capacity-monitor.timer (every ${INTERVAL_MINUTES}m)."
echo "Inspect logs with: sudo journalctl -u zerodha-capacity-monitor.service -n 20 --no-pager"

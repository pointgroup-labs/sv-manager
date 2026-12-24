#!/bin/bash
# Sets up the machine it runs on with the real client and the given builder. Only for a disposable x86-64 Ubuntu VM.
set -euo pipefail
[ "${CI:-}" = true ] || { echo "This changes the firewall and kernel settings of this machine; it runs in CI only."; exit 1; }
cd "$(dirname "$0")/../.."
builder=$1
work=$(mktemp -d)
mkdir -p "$work/inventory" "$work/keys/node"
python3 - "$work/keys/node/identity.json" <<'P'
import json, sys
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
key = Ed25519PrivateKey.generate()
json.dump(list(key.private_bytes_raw() + key.public_key().public_bytes_raw()), open(sys.argv[1], "w"))
P
cat > "$work/inventory/testnet.yml" <<Y
all:
  hosts:
    node:
      ansible_connection: local
      ansible_python_interpreter: /usr/bin/python3
      sv_cluster: testnet
      sv_vote_account: Vote111111111111111111111111111111111111111
      sv_min_cores: 1
      sv_min_memory_gb: 1
Y
# The runner has no SSH login; start sshd the way Ubuntu 24.04 does.
sudo systemctl start ssh.socket
timeout 5 bash -c 'read -r banner < /dev/tcp/127.0.0.1/22; echo "$banner"'

sv() { make -s "$1" INVENTORY="$work/inventory/testnet.yml" ARGS="${2:-}"; }

case $builder in
  gravity) options='{relay_addrs: ["192.0.2.1:11228"], connector_core: 2}' ;;
  *) options='{}' ;;
esac
printf 'sv_builder: %s\nsv_builder_options: %s\n' "$builder" "$options" > "$work/builder.yml"

sv setup "-e @$work/builder.yml"
sv setup "-e @$work/builder.yml" | tee "$work/second"
grep -Eq 'changed=0 ' "$work/second" || { echo "FAIL $builder: second setup changed something"; exit 1; }

if [ "$builder" = gravity ]; then
  sidecar=$(echo /opt/sv-manager/releases/builder-gravity-*)
  "$sidecar" --help
  echo "ok   gravity: the connector is built and runs"
fi

# A rejected flag ends the process at once; a validator that accepted them keeps running.
sudo rm -f /var/log/sv-manager/validator.log
code=0
sudo prlimit --nofile=1000000 sudo -u solana timeout --kill-after=10 30 /opt/sv-manager/staged/start.sh || code=$?
sudo head -c 3000 /var/log/sv-manager/validator.log
[ "$code" = 124 ] || [ "$code" = 137 ] || { echo "FAIL $builder: the validator exited with $code"; sudo tail -20 /var/log/sv-manager/validator.log; exit 1; }
echo "ok   $builder: the real client runs with the rendered flags"
[ "$(sysctl -n vm.max_map_count)" = 1000000 ] || { echo "FAIL kernel settings"; exit 1; }
sudo ufw status verbose

#!/bin/bash
# real.sh <builder> <client> [sv_xdp]: sets up the machine it runs on with the real client. Only for a disposable x86-64 Ubuntu VM.
set -euo pipefail
[ "${CI:-}" = true ] || { echo "This changes the firewall and kernel settings of this machine; it runs in CI only."; exit 1; }
cd "$(dirname "$0")/../.."
builder=$1 client=$2 xdp=${3:-}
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
      sv_data_dir: /srv/solana  # the runner's /mnt is an fstab entry without a disk
      sv_min_cores: 1
      sv_min_memory_gb: 1
Y
# The runner has no SSH login; start sshd the way Ubuntu 24.04 does.
sudo systemctl start ssh.socket
timeout 5 bash -c 'read -r banner < /dev/tcp/127.0.0.1/22; echo "$banner"'

sv() { make -s "$1" INVENTORY="$work/inventory/testnet.yml" ARGS="${2:-}"; }

case $builder in
  gravity) options='{relay_addrs: ["tcp://192.0.2.1:12000"], connector_core: 2}' ;;
  harmonic) options='{region: slc}' ;;
  bam) options='{boost: true}' ;;
  *) options='{}' ;;
esac
printf 'sv_builder: %s\nsv_builder_options: %s\nsv_client: %s\nsv_xdp: %s\n' "$builder" "$options" "$client" "${xdp:-{\}}" > "$work/builder.yml"

# CI keeps the sidecar's slow build between runs.
sudo mkdir -p /opt/sv-manager/releases .sidecar-cache
sudo find .sidecar-cache -type f -exec cp -p {} /opt/sv-manager/releases/ \;
log=/var/log/sv-manager/validator.log
show() { sudo tail -20 $log; sudo journalctl --no-pager -n 20 -u sv-validator; }
restarts() { systemctl show --property NRestarts --value sv-validator; }
sv deploy "-e @$work/builder.yml" || { show; exit 1; }
sudo find /opt/sv-manager/releases -maxdepth 1 \( -name 'builder-*' -o -name 'bam-boost-*' \) -exec cp -p {} .sidecar-cache/ \;
echo "ok   $builder: the real client runs with the rendered flags"
sv deploy "-e @$work/builder.yml" | tee "$work/second"
grep -Eq 'changed=0 ' "$work/second" || { echo "FAIL $builder: second deploy changed something"; exit 1; }
[ "$(restarts)" = 0 ] || { show; echo "FAIL $builder: the validator restarted by itself"; exit 1; }

PYTHONPATH=plugins/module_utils python3 - "$client" /opt/sv-manager/releases/"$client"-*/bin/agave-validator <<'P'
import subprocess, sys
from foreign import identify
from resolver import load_definitions
clients = {name: d["identify"] for name, d in load_definitions(["clients"], None).items() if "identify" in d}
version = subprocess.run([sys.argv[2], "--version"], capture_output=True, text=True, check=True).stdout
found = identify(sys.argv[2], version, clients)
print(version.strip(), "->", found)
sys.exit(found[0] != sys.argv[1])
P
echo "ok   $client: migrate recognises the real binary"
if [ -n "$xdp" ]; then
  sudo grep -m1 'XDP enabled on CPU cores' $log || { show; echo "FAIL $builder: XDP is off"; exit 1; }
  echo "ok   $builder: the real client starts with XDP"
fi

if [ "$builder" = harmonic ]; then
  sleep 5
  sudo journalctl --no-pager -u sv-builder | tail -20
  [ "$(systemctl show --property NRestarts --value sv-builder)" = 0 ] && systemctl is-active sv-builder || { echo "FAIL harmonic: scheduler"; exit 1; }
  systemctl is-active chrony && grep cloudflare /etc/chrony/chrony.conf || { echo "FAIL harmonic: chrony"; exit 1; }
  echo "ok   harmonic: the real scheduler accepts its flags and keeps running"
fi

if [ "$builder" = bam ]; then
  # The admin RPC takes the switch before the snapshot is in, once its socket is there (18 s was too early).
  timeout 120 bash -c 'until sudo test -S /srv/solana/ledger/admin.rpc; do sleep 2; done' || { show; echo "FAIL bam: no admin RPC"; exit 1; }
  sv builder-stop "-e @$work/builder.yml" && sudo test -e /opt/sv-manager/bam-stopped || { show; echo "FAIL bam: builder-stop"; exit 1; }
  sv builder-start "-e @$work/builder.yml" && ! sudo test -e /opt/sv-manager/bam-stopped || { show; echo "FAIL bam: builder-start"; exit 1; }
  [ "$(restarts)" = 0 ] || { show; echo "FAIL bam: the switch restarted the validator"; exit 1; }
  echo "ok   bam: the real client turns BAM off and on again while it runs"
  # A key that no tree lists stops the real claim program after it has read a published tree, before it sends anything.
  sudo /opt/sv-manager/releases/bam-boost-* bam-boost merkle-distributor claim --network mainnet --epoch 1127 \
    --rpc-url https://api.mainnet-beta.solana.com --signer "$work/keys/node/identity.json" --commitment confirmed \
    --jito-bam-boost-program-id BoostxbPp2ENYHGcTLYt1obpcY13HE4NojdqNWdzqSSb > "$work/boost" 2>&1 || true
  grep -q 'Claimant not found in tree' "$work/boost" || { cat "$work/boost"; echo "FAIL bam: the claim program"; exit 1; }
  echo "ok   bam: the real claim program reads Jito's tree with the arguments sv-manager gives it"
fi

# `make hotswap` and `make activate` rely on this log line and on this flag.
client_binary=$(echo /opt/sv-manager/releases/"$client"-*/bin/agave-validator)
grep -qaF 'set-identity: from ' "$client_binary" || { echo "FAIL $builder: the client does not log the switch"; exit 1; }
"$client_binary" set-identity --help | grep -q -- --do-not-require-vote-history || { echo "FAIL $builder: set-identity"; exit 1; }
echo "ok   $builder: the real client can hand its identity over"

# `make restart` stops a voting validator this way; ours is still downloading a snapshot.
sudo -u solana /opt/sv-manager/releases/"$client"-*/bin/agave-validator --ledger /srv/solana/ledger exit --force
sleep 5
[ "$(restarts)" = 1 ] && systemctl is-active sv-validator || { show; echo "FAIL $builder: exit"; exit 1; }
echo "ok   $builder: the real client exits on request and systemd starts it again"
sudo systemctl stop sv-builder sv-validator || sudo systemctl stop sv-validator

if [ "$builder" = gravity ]; then
  # The connector has no config check; reaching the stopped validator proves that it accepted the file.
  sidecar=$(echo /opt/sv-manager/releases/builder-gravity-*)
  sudo sed -e 's/@OWN_TPU@/192.0.2.1:8009/; s/@OWN_TPU_FORWARDS@/192.0.2.1:8010/' /opt/sv-manager/staged/builder.conf \
    | sudo -u solana tee /home/solana/connector.toml >/dev/null
  sudo -u solana timeout 20 "$sidecar" restore-tpu /home/solana/connector.toml 2>&1 | tee "$work/connector" || true
  grep -qi 'admin' "$work/connector" && ! grep -q 'config' "$work/connector" || { echo "FAIL gravity: configuration"; exit 1; }
  echo "ok   gravity: the connector is built and accepts its configuration"
fi

[ "$(sysctl -n vm.max_map_count)" = 1000000 ] || { echo "FAIL kernel settings"; exit 1; }
sudo ufw status verbose

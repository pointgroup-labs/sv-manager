#!/bin/bash
# One scenario against a systemd container with a stub validator: lifecycle, sidecar or host.
set -euo pipefail
cd "$(dirname "$0")/../.."
scenario=$1
name=sv-e2e-$scenario-$$
work=$(mktemp -d)
cleanup() {
  # Loop devices belong to the Docker host and outlive the container.
  docker exec "$name" bash -c 'umount /mnt/solana; for f in /srv/*.img; do losetup -j "$f" | cut -d: -f1 | xargs -r losetup -d; done' >/dev/null 2>&1 || true
  docker rm -f "$name" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

docker run -d --name "$name" --privileged --cgroupns=host -v /sys/fs/cgroup:/sys/fs/cgroup:rw \
  geerlingguy/docker-ubuntu2404-ansible:latest >/dev/null

# Two "versions" of the stub client; the flag list is the real one.
for version in 1 2; do
  mkdir -p "$work/v$version/release"
  cp -R tests/e2e/stub/bin "$work/v$version/release/"
  cp tests/e2e/flags-jito-4.5.2.txt "$work/v$version/release/bin/flags.txt"
  echo "$version" > "$work/v$version/release/version"
  tar -czf "$work/v$version.tar.gz" -C "$work/v$version" release
done
sha() { python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"; }
docker cp -q "$work/v1.tar.gz" "$name:/srv/"
docker cp -q "$work/v2.tar.gz" "$name:/srv/"
docker exec -i "$name" bash -e <<'IN'
apt-get install -qq git >/dev/null 2>&1 || { apt-get update -qq; apt-get install -qq git >/dev/null 2>&1; }
mkdir /srv/stub-sidecar && cd /srv/stub-sidecar && git init -q
cat > sidecar.sh <<'S'
#!/bin/bash
[ "$1" = restore ] && { echo restored >> /mnt/solana/ledger/restored; exit; }
cp "$2" /mnt/solana/ledger/sidecar-config; exec sleep infinity
S
chmod +x sidecar.sh && git add . && git -c user.name=t -c user.email=t@t commit -qm x && git tag v1
chmod -R a+rX /srv && git config --system --add safe.directory '*'
IN

mkdir -p "$work/keys/node" "$work/inventory"
echo '{"pubkey": "StakedPubkey"}' > "$work/keys/node/identity.json"
cat > "$work/inventory/testnet.yml" <<Y
all:
  hosts:
    node:
      ansible_connection: community.docker.docker
      ansible_host: $name
      ansible_user: root
      sv_cluster: testnet
      sv_vote_account: VoteAccount
      sv_client_version: "4.5.1"
      sv_allow_untested: true
      sv_client_url: "file:///srv/v{{ stub | default(1) }}.tar.gz"
      sv_client_sha256: "{{ {1: '$(sha "$work/v1.tar.gz")', 2: '$(sha "$work/v2.tar.gz")'}[stub | default(1) | int] }}"
      sv_cluster_rpc: http://127.0.0.1:8899
      sv_builder_paths: ["$PWD/builders", "$PWD/tests/e2e/builders"]
      sv_firewall: false
      sv_sysctl: false
      sv_min_cores: 1
      sv_min_memory_gb: 1
      sv_start_retries: 3
Y
sv() { make -s "$1" INVENTORY="$work/inventory/testnet.yml" ARGS="${2:-}" "${@:3}" > "$work/out" 2>&1; }
on() { docker exec "$name" "$@"; }
step() { echo "ok   $scenario: $1"; }
fail() { echo "FAIL $scenario: $1"; tail -40 "$work/out"; exit 1; }
expect() { [ "$2" = "$3" ] || fail "$1: expected '$3', got '$2'"; step "$1"; }
identity() { on cat /mnt/solana/ledger/running-identity; }

running_version() {
  local binary
  binary=$(on bash -c 'tr "\0" "\n" < /proc/$(systemctl show -P MainPID sv-validator)/cmdline | grep bin/agave')
  on cat "$(dirname "$(dirname "$binary")")/version"
}

lifecycle() {
sv setup "-e sv_cluster=mainnet" && fail "mainnet without CONFIRM"
grep -q 'CONFIRM=yes' "$work/out" || fail "mainnet refusal names CONFIRM"
step "mainnet needs CONFIRM=yes"
echo '{"sv_flags": {"--no-such-flag": 1}}' > "$work/flags.json"
sv setup "-e @$work/flags.json" && fail "unknown flag accepted"
grep -q 'does not accept --no-such-flag' "$work/out" || fail "unknown flag is named"
step "a flag this version lacks is refused"

sv setup || fail setup
step setup
sv setup || fail "second setup"
grep -Eq 'changed=0 ' "$work/out" || fail "second setup changed something"
step "second setup changes nothing"

sv start || fail start
expect "starts unstaked" "$(identity)" UnstakedPubkey
sv start || fail "second start"
grep -Eq 'changed=0 ' "$work/out" || fail "second start changed something"
step "second start changes nothing"

pid=$(on systemctl show -P MainPID sv-validator)
sv setup "-e stub=2" || fail "setup of a new version"
expect "setup leaves the validator running" "$(on systemctl show -P MainPID sv-validator)" "$pid"
on kill -9 "$pid"; sleep 3
expect "a crash restarts the old version" "$(running_version)" 1
sv start "-e stub=2" && fail "start swapped a running validator"
step "start refuses to swap a running validator"

on touch /tmp/votes-elsewhere
sv activate && fail "activated while voting elsewhere"
grep -q 'voting on another node' "$work/out" || fail "refusal names the reason"
expect "a voting identity is not activated" "$(identity)" UnstakedPubkey
on rm /tmp/votes-elsewhere
sv activate || fail activate
expect "activate" "$(identity)" StakedPubkey
on systemctl kill -s KILL sv-validator; sleep 3
expect "a crash keeps the staked identity" "$(identity)" StakedPubkey
sv status || fail status
grep -q 'StakedPubkey (staked)' "$work/out" || fail "status shows the role"
step status


on systemctl stop sv-validator
sv start "-e stub=2" || fail "start of the staged version"
expect "a stopped validator takes the staged version" "$(running_version)" 2
}

sidecar() {
printf 'sv_builder: stub-sidecar\n' > "$work/builder.yml"
sv setup "-e @$work/builder.yml" || fail setup
sv start "-e @$work/builder.yml" || fail start
sleep 2
expect "sidecar gets the validator's own TPU" "$(on cat /mnt/solana/ledger/sidecar-config)" "tpu = 10.0.0.1:8009 10.0.0.1:8010"
on systemctl kill -s KILL sv-builder; sleep 4
expect "a sidecar crash restores the TPU" "$(on cat /mnt/solana/ledger/restored)" restored
expect "and the sidecar returns" "$(on systemctl is-active sv-builder)" active
sv builder-stop "-e @$work/builder.yml" || fail builder-stop
expect "builder-stop keeps the validator" "$(on systemctl is-active sv-validator)" active
expect "builder-stop stops the sidecar" "$(on systemctl is-active sv-builder || true)" inactive
}

host() {
on truncate -s 400M /srv/empty.img /srv/data.img
empty=$(on losetup --find --show /srv/empty.img)
data=$(on losetup --find --show /srv/data.img)
on mkfs.ext4 -q "$data"
echo "{\"sv_disks\": [{\"device\": \"$data\", \"path\": \"/mnt/solana\"}]}" > "$work/disks.json"
sv setup "-e @$work/disks.json" && fail "a disk with data was accepted"
grep -q 'never formats a disk that holds data' "$work/out" || fail "refusal explains itself"
expect "a disk with data is left alone" "$(on blkid -o value -s TYPE "$data")" ext4
echo "{\"sv_disks\": [{\"device\": \"$empty\", \"path\": \"/mnt/solana\"}]}" > "$work/disks.json"
sv setup "-e @$work/disks.json" || fail "setup with an empty disk"
expect "an empty disk is formatted and mounted" "$(on findmnt -no SOURCE,FSTYPE /mnt/solana)" "$empty xfs"
sv setup "-e @$work/disks.json" || fail "second setup"
grep -Eq 'changed=0 ' "$work/out" || fail "second setup changed something"
step "a mounted disk is not touched again"

on bash -c 'apt-get install -qq openssh-server; mkdir -p /run/sshd; systemctl disable --now ssh.socket ssh.service; /usr/sbin/sshd -p 2222' >/dev/null 2>&1
sv setup "-e @$work/disks.json -e {\\\"sv_firewall\\\":true}" || fail "setup with the firewall"
expect "the firewall opens the real SSH port and the validator's ports" \
  "$(on ufw show added | grep -o 'allow .*' | sort | tr '\n' ';')" \
  "allow 2222/tcp;allow 8000:8030/tcp;allow 8000:8030/udp;"
on ufw status verbose | grep -q 'deny (incoming)' || fail "other traffic is denied"
step "other incoming traffic is denied"
}

"$scenario"

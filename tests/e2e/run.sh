#!/bin/bash
# One scenario against a systemd container with a stub validator: lifecycle, restart, sidecar or host.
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
# The cluster's own RPC, which outlives the validator. Its name differs, so preflight ignores it.
mkdir /srv/cluster && cd /srv/cluster && tar -xzf /srv/v1.tar.gz --strip-components 2 release/bin
mv agave-validator cluster-rpc
echo '{"pubkey": "SomeoneElse"}' > other.json && echo '{"pubkey": "StakedPubkey"}' > staked.json
systemd-run --quiet --unit cluster-rpc /srv/cluster/cluster-rpc --ledger /srv/cluster --identity /srv/cluster/other.json \
  --authorized-voter /srv/cluster/staked.json --vote-account VoteAccount --rpc-port 8900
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
      sv_cluster_rpc: http://127.0.0.1:8900
      sv_builder_paths: ["$PWD/builders", "$PWD/tests/e2e/builders"]
      sv_firewall: false
      sv_sysctl: false
      sv_min_cores: 1
      sv_min_memory_gb: 1
Y
sv() { make -s "$1" INVENTORY="$work/inventory/testnet.yml" ARGS="${2:-}" "${@:3}" > "$work/out" 2>&1; }
on() { docker exec "$name" "$@"; }
step() { echo "ok   $scenario: $1"; }
fail() { echo "FAIL $scenario: $1"; tail -40 "$work/out"; exit 1; }
expect() { [ "$2" = "$3" ] || fail "$1: expected '$3', got '$2'"; step "$1"; }
identity() { on cat /mnt/solana/ledger/running-identity; }

main_pid() { on systemctl show -P MainPID sv-validator; }
running_version() {
  local binary
  binary=$(on bash -c 'tr "\0" "\n" < /proc/$(systemctl show -P MainPID sv-validator)/cmdline | grep bin/agave')
  on cat "$(dirname "$(dirname "$binary")")/version"
}

lifecycle() {
sv deploy "-e sv_cluster=mainnet" && fail "mainnet without CONFIRM"
grep -q 'CONFIRM=yes' "$work/out" || fail "mainnet refusal names CONFIRM"
step "mainnet needs CONFIRM=yes"
sv activate "-i spare," && fail "several hosts without NODE"
grep -q 'NODE=all' "$work/out" || fail "refusal names NODE"
step "several hosts need NODE"
echo '{"sv_flags": {"--no-such-flag": 1}}' > "$work/flags.json"
sv deploy "-e @$work/flags.json" && fail "unknown flag accepted"
grep -q 'does not accept --no-such-flag' "$work/out" || fail "unknown flag is named"
step "a flag this version lacks is refused"

on mkdir -p /etc/systemd/system/sv-validator.service.d
on bash -c 'printf "[Unit]\\nRequires=missing.service\\n" > /etc/systemd/system/sv-validator.service.d/broken.conf'
sv deploy && fail "a start that systemd refused was called a success"
on rm -r /etc/systemd/system/sv-validator.service.d
sv deploy || fail deploy
expect "deploy repeats a first start that failed" "$(on systemctl is-active sv-validator)" active
expect "deploy starts a new validator unstaked" "$(identity)" UnstakedPubkey
sv deploy || fail "second deploy"
grep -Eq 'changed=0 ' "$work/out" || fail "second deploy changed something"
step "second deploy changes nothing"

pid=$(main_pid)
sv deploy "-e stub=2" || fail "deploy of a new version"
expect "deploy leaves the validator running" "$(main_pid)" "$pid"
on kill -9 "$pid"; sleep 3
expect "a crash restarts the old version" "$(running_version)" 1

on touch /tmp/votes-elsewhere
sv activate && fail "activated while voting elsewhere"
grep -q 'voting on another node' "$work/out" || fail "refusal names the reason"
expect "a voting identity is not activated" "$(identity)" UnstakedPubkey
on rm /tmp/votes-elsewhere
sv activate || fail activate
expect activate "$(identity)" StakedPubkey
on systemctl kill -s KILL sv-validator; sleep 3
expect "a crash keeps the staked identity" "$(identity)" StakedPubkey
sv status || fail status
grep -q 'StakedPubkey (staked)' "$work/out" || fail "status shows the role"
grep -q 'apply it with `make restart`' "$work/out" || fail "status shows the staged version"
step status
}

# A voting validator with version 2 staged.
restart() {
sv deploy || fail deploy
sv activate || fail activate
sv deploy "-e stub=2" || fail "deploy of a new version"
pid=$(main_pid)

on bash -c 'echo "[100, 100000]" > /tmp/leader-slots'
sv restart "-e stub=2 -e sv_restart_wait_minutes=0" && fail "restarted before a leader slot"
grep -q 'leader slot starts in' "$work/out" || fail "refusal names the next gap"
expect "a restart waits for a leader gap" "$(main_pid) $(running_version)" "$pid 1"
on readlink /opt/sv-manager/current > "$work/before"

sv restart "-e stub=2" & waiting=$!
sleep 25
expect "waiting does not switch the version" "$(on readlink /opt/sv-manager/current) $(main_pid)" "$(cat "$work/before") $pid"
on rm /tmp/leader-slots
wait "$waiting" || fail "restart after the wait"
expect "and restarts when the gap comes" "$(running_version) $(identity)" "2 StakedPubkey"
expect "through the validator's own exit" "$(on cat /mnt/solana/ledger/exits)" exit

on systemctl stop sv-validator
sv restart "-e stub=2" || fail "restart of a stopped validator"
expect "a stopped validator is started" "$(identity)" StakedPubkey

on ln -sfn /etc/sv-manager/keys/staked.json /etc/sv-manager/keys/identity.json
on bash -c 'printf UnstakedPubkey > /mnt/solana/ledger/running-identity'
pid=$(main_pid)
sv restart "-e stub=2" && fail "a restart would have started voting"
grep -q 'would make it vote' "$work/out" || fail "refusal explains the identity"
expect "a restart never starts voting by surprise" "$(main_pid)" "$pid"
on bash -c 'printf StakedPubkey > /mnt/solana/ledger/running-identity'

on touch /mnt/solana/ledger/crash
sv restart "-e stub=2" && fail "a crash loop was called a success"
grep -q 'keeps crashing' "$work/out" || fail "crash loop is named"
step "a crash loop is reported"
on rm /mnt/solana/ledger/crash; sleep 3
}

sidecar() {
printf 'sv_builder: stub-sidecar\n' > "$work/builder.yml"
sv deploy "-e @$work/builder.yml" || fail deploy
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
sv deploy "-e @$work/disks.json" && fail "a disk with data was accepted"
grep -q 'never formats a disk that holds data' "$work/out" || fail "refusal explains itself"
expect "a disk with data is left alone" "$(on blkid -o value -s TYPE "$data")" ext4
echo "{\"sv_disks\": [{\"device\": \"$empty\", \"path\": \"/mnt/solana\"}]}" > "$work/disks.json"
sv deploy "-e @$work/disks.json" || fail "deploy with an empty disk"
expect "an empty disk is formatted and mounted" "$(on findmnt -no SOURCE,FSTYPE /mnt/solana)" "$empty xfs"
sv deploy "-e @$work/disks.json" || fail "second deploy"
grep -Eq 'changed=0 ' "$work/out" || fail "second deploy changed something"
step "a mounted disk is not touched again"

on bash -c 'apt-get install -qq openssh-server; mkdir -p /run/sshd; systemctl disable --now ssh.socket ssh.service; /usr/sbin/sshd -p 2222' >/dev/null 2>&1
sv deploy "-e @$work/disks.json -e {\\\"sv_firewall\\\":true}" || fail "deploy with the firewall"
expect "the firewall opens the real SSH port and the validator's ports" \
  "$(on ufw show added | grep -o 'allow .*' | sort | tr '\n' ';')" \
  "allow 2222/tcp;allow 8000:8030/tcp;allow 8000:8030/udp;"
on ufw status verbose | grep -q 'deny (incoming)' || fail "other traffic is denied"
step "other incoming traffic is denied"
}

"$scenario"

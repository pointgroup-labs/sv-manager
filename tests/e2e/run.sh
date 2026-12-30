#!/bin/bash
# One scenario against a systemd container with a stub validator: lifecycle, activate, restart, rollback, port, migrate, settings, sidecar, host, agent, doctor, metrics, hotswap, failover, patches, firedancer, change, mixed or bam.
set -euo pipefail
cd "$(dirname "$0")/../.."
scenario=$1
# Public keys of the stub keypairs [1]*64 and [2]*64.
staked=4vJ9JU1bJJE96FWSJKvHsmmFADCg4gpZQff4P3bkLKi
unstaked=8qbHbw2BbbTHBW1sbeqakYXVKRQM8Ne7pLK7m6CVfeR
name=sv-e2e-$scenario-$$
work=$(mktemp -d)
cleanup() {
  # Loop devices belong to the Docker host and outlive the container.
  docker exec "$name" bash -c 'umount /mnt/solana; for f in /srv/*.img; do losetup -j "$f" | cut -d: -f1 | xargs -r losetup -d; done' >/dev/null 2>&1 || true
  # With -v: the image declares volumes, which would stay behind with every run.
  docker rm -f -v "$name" "$name-b" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

# Two "versions" of the stub client; the flag list is the real one.
for version in 1 2; do
  mkdir -p "$work/v$version/release"
  cp -R tests/e2e/stub/bin "$work/v$version/release/"
  cp tests/e2e/flags-jito-4.5.2.txt "$work/v$version/release/bin/flags.txt"
  echo "$version" > "$work/v$version/release/version"
  tar -czf "$work/v$version.tar.gz" -C "$work/v$version" release
done
sha() { python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"; }
start_node() { # <container>
  docker run -d --name "$1" --privileged --cgroupns=host -v /sys/fs/cgroup:/sys/fs/cgroup:rw \
    "geerlingguy/docker-ubuntu${UBUNTU:-2404}-ansible:latest" >/dev/null
  docker cp -q "$work/v1.tar.gz" "$1:/srv/"
  docker cp -q "$work/v2.tar.gz" "$1:/srv/"
  docker exec -i "$1" bash -e <<'IN'
until systemctl is-active -q systemd-tmpfiles-setup; do sleep 0.2; done 2>/dev/null  # empties /tmp, where apt works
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
python3 -c 'print([3] * 64)' > other.json && python3 -c 'print([1] * 64)' > staked.json
systemd-run --quiet --unit cluster-rpc /srv/cluster/cluster-rpc --ledger /srv/cluster --snapshots /srv/cluster --identity /srv/cluster/other.json \
  --authorized-voter /srv/cluster/staked.json --vote-account Vote111111111111111111111111111111111111111 --rpc-port 8900
chmod -R a+rX /srv && git config --system --add safe.directory '*'
IN
}
start_node "$name"

mkdir -p "$work/keys/node" "$work/inventory"
python3 -c 'print([1] * 64)' > "$work/keys/node/identity.json"
cat > "$work/inventory/testnet.yml" <<Y
all:
  hosts:
    node:
      ansible_connection: community.docker.docker
      ansible_host: $name
      ansible_user: root
      sv_cluster: testnet
      sv_vote_account: Vote111111111111111111111111111111111111111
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
  grep -q 'CONFIRM=<code>' "$work/out" || fail "mainnet refusal names CONFIRM"
  step "mainnet needs a confirmation"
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
  expect "deploy starts a new validator unstaked" "$(identity)" "$unstaked"
  sv deploy || fail "second deploy"
  grep -Eq 'changed=0 ' "$work/out" || fail "second deploy changed something"
  step "second deploy changes nothing"

  pid=$(main_pid)
  sv deploy "-e stub=2" || fail "deploy of a new version"
  expect "deploy leaves the validator running" "$(main_pid)" "$pid"
  on kill -9 "$pid"; sleep 3
  expect "a crash restarts the old version" "$(running_version)" 1

  kept() { on bash -c 'echo $(ls /opt/sv-manager/bundles | wc -l) $(ls /opt/sv-manager/releases | wc -l)'; }
  sv deploy "" DRYRUN=1 || fail "preview of staging the running version again"
  grep -q 'Would remove what nothing uses' "$work/out" || fail "the preview lists what goes"
  expect "a preview removes nothing" "$(kept)" "2 2"
  sv deploy || fail "deploy of the running version again"
  expect "the version that was staged and never ran is removed" "$(kept) $(running_version)" "1 1 1"

  sv upgrade "-e stub=2" || fail "upgrade of a validator that does not vote"
  grep -q 'Once node has caught up: `make activate NODE=node`' "$work/out" || fail "the report names make activate"
  expect "an upgrade restarts a validator that does not vote at once" "$(running_version) $(identity)" "2 $unstaked"
  sv activate "-e stub=2" || fail activate
  sv upgrade || fail "upgrade of a validator without a second server"
  grep -q 'a second server avoids that pause' "$work/out" || fail "the report names the pause"
  expect "without a second server it restarts like make restart" "$(running_version) $(identity)" "1 $staked"
}

activate() {
  sv deploy || fail deploy
  sv deploy "-e stub=2" || fail "deploy of a new version"
  on touch /tmp/votes-elsewhere
  sv activate && fail "activated while voting elsewhere"
  grep -q 'voting right now' "$work/out" || fail "refusal names the reason"
  expect "a voting identity is not activated" "$(identity)" "$unstaked"
  on rm /tmp/votes-elsewhere
  sv activate "-e sv_vote_account=Stake11111111111111111111111111111111111111" && fail "activated with another vote account"
  grep -q 'make restart' "$work/out" || fail "refusal names the next step"
  step "a vote account that is not running yet is refused"
  sv activate || fail activate
  expect activate "$(identity)" "$staked"
  on systemctl kill -s KILL sv-validator; sleep 3
  expect "a crash keeps the staked identity" "$(identity)" "$staked"
  sv status || fail status
  grep -q "$staked (staked)" "$work/out" || fail "status shows the role"
  grep -q 'apply it with `make restart`' "$work/out" || fail "status shows the staged version"
  step status

  sv deploy "-e sv_resume_staked=false" || fail "deploy for a failover pair"
  expect "a host of a failover pair boots unstaked" \
    "$(on readlink /etc/sv-manager/keys/identity.json) $(identity)" "/etc/sv-manager/keys/unstaked.json $staked"
  python3 -c 'print([3] * 64)' > "$work/keys/node/identity.json"
  sv deploy && fail "another identity was installed by accident"
  grep -q 'sv_replace_identity' "$work/out" || fail "refusal names the way"
  expect "the identity on the host is kept" "$(on head -c 5 /etc/sv-manager/keys/staked.json)" "[1, 1"

  python3 -c 'print([1] * 64)' > "$work/keys/node/identity.json"
  sv activate || fail "activate again"
  key_state() { on bash -c 'cd /etc/sv-manager/keys && echo $(readlink identity.json) $(head -c 5 staked.json)'; }
  expect "the host boots staked" "$(key_state)" "/etc/sv-manager/keys/staked.json [1, 1"
  python3 -c 'print([3] * 64)' > "$work/keys/node/identity.json"
  # A file that is a mount cannot be replaced, so the deploy stops in the middle.
  on mount --bind /etc/sv-manager/keys/staked.json /etc/sv-manager/keys/staked.json
  sv deploy "-e sv_replace_identity=true" && fail "the key was not installed, but deploy passed"
  on umount /etc/sv-manager/keys/staked.json
  expect "an interrupted replacement boots unstaked" "$(key_state)" "/etc/sv-manager/keys/unstaked.json [1, 1"
  sv deploy "-e sv_replace_identity=true" || fail "deploy of another identity"
  expect "a repeat installs the new identity" "$(key_state)" "/etc/sv-manager/keys/unstaked.json [3, 3"
}

# A voting validator with version 2 staged.
restart() {
  sv deploy || fail deploy
  sv activate || fail activate
  sv deploy "-e stub=2" || fail "deploy of a new version"
  pid=$(main_pid)

  on bash -c 'echo "[100, 100000]" > /tmp/leader-slots'
  sv restart "-e stub=2 -e sv_restart_wait_minutes=0" && fail "restarted before a leader slot"
  grep -q 'Nothing changed: the next gap' "$work/out" || fail "refusal names the next gap"
  expect "a restart waits for a leader gap" "$(main_pid) $(running_version)" "$pid 1"
  on readlink /opt/sv-manager/current > "$work/before"

  sv restart "-e stub=2" & waiting=$!
  sleep 25
  expect "waiting does not switch the version" "$(on readlink /opt/sv-manager/current) $(main_pid)" "$(cat "$work/before") $pid"
  on rm /tmp/leader-slots
  wait "$waiting" || fail "restart after the wait"
  expect "and restarts when the gap comes" "$(running_version) $(identity)" "2 $staked"
  expect "through the validator's own exit" "$(on cat /mnt/solana/ledger/exits)" exit
  grep -q 'Healthy again about' "$work/out" || fail "the report says how long it took"
  warm() { on bash -c 'grep -zc -- --no-snapshot-fetch /proc/$(systemctl show -P MainPID sv-validator)/cmdline' || true; }
  expect "it starts from the saved state" "$(warm)" 1
  on kill -9 "$(main_pid)"; sleep 3
  expect "after a crash it starts the usual way" "$(warm)" 0

  on systemctl stop sv-validator
  expect "systemctl stop saves the state too" "$(on grep -c exit /mnt/solana/ledger/exits)" 2
  sv restart "-e stub=2" || fail "restart of a stopped validator"
  expect "so the next start is fast" "$(warm)" 1
  expect "a stopped validator is started" "$(on systemctl is-active sv-validator) $(identity)" "active $staked"

  on ln -sfn /etc/sv-manager/keys/staked.json /etc/sv-manager/keys/identity.json
  on bash -c "printf $unstaked > /mnt/solana/ledger/running-identity"
  pid=$(main_pid)
  sv restart "-e stub=2" && fail "a restart would have started voting"
  grep -q 'would make it vote' "$work/out" || fail "refusal explains the identity"
  expect "a restart never starts voting by surprise" "$(main_pid)" "$pid"
  on bash -c "printf $staked > /mnt/solana/ledger/running-identity"

  on touch /mnt/solana/ledger/crash
  sv restart "-e stub=2" && fail "a crash loop was called a success"
  grep -q 'keeps crashing' "$work/out" || fail "crash loop is named"
  step "a crash loop is reported"
  on rm /mnt/solana/ledger/crash; sleep 3
}

# Version 2 crashes; `make rollback` brings back version 1, and nothing brings 2 back by accident.
rollback() {
  sv deploy || fail deploy
  sv rollback && fail "rolled back with nothing before"
  grep -q 'Nothing to go back to' "$work/out" || fail "refusal names the reason"
  step "the first bundle has nothing to go back to"

  sv activate || fail activate
  sv deploy "-e stub=2" || fail "deploy of a new version"
  on bash -c 'echo 2 > /mnt/solana/ledger/crash'
  sv restart "-e stub=2" && fail "a crash loop was called a success"
  grep -q 'make rollback` goes back' "$work/out" || fail "the report names make rollback"
  step "a crashing new version points at make rollback"
  sv rollback "-e stub=2" || fail rollback
  expect "rollback runs version 1 again, staked" "$(running_version) $(identity)" "1 $staked"

  sv deploy "-e stub=2" || fail "deploy with the inventory unchanged"
  sv restart "-e stub=2" && fail "restarted into the bundle that rollback left"
  grep -q 'make rollback` left' "$work/out" || fail "refusal names the rollback"
  sv rollback "-e stub=2" && fail "a second rollback went forward again"
  expect "neither restart nor rollback returns to it" "$(running_version)" 1

  on rm /mnt/solana/ledger/crash
  sv restart "-e stub=2 -e sv_retry_rolled_back=true" || fail "an explicit retry"
  expect "an explicit retry runs it" "$(running_version)" 2
  sv rollback "-e stub=2" || fail "rollback after the retry"
  echo '{"stub": 2, "sv_environment": {"E2E": "changed"}}' > "$work/changed.json"
  sv deploy "-e @$work/changed.json" || fail "deploy of changed settings"
  sv restart "-e @$work/changed.json" || fail "restart into changed settings"
  expect "changed settings restart as usual" "$(running_version)" 2
}

port() {
  sv deploy || fail deploy
  sv activate || fail activate
  sv deploy "-e sv_rpc_port=8898" || fail "deploy of another port"
  on bash -c 'echo "[100, 100000]" > /tmp/leader-slots'
  pid=$(main_pid)
  sv restart "-e sv_rpc_port=8898 -e sv_restart_wait_minutes=0" && fail "restarted before a leader slot"
  grep -q 'Nothing changed: the next gap' "$work/out" || fail "the running port is asked"
  expect "a new RPC port does not hide the voting validator" "$(main_pid)" "$pid"
  on rm /tmp/leader-slots
  sv restart "-e sv_rpc_port=8898" || fail "restart with another port"
  sv deploy "" || fail "deploy of the old port"
  sv restart "" || fail "restart with the old port"
  expect "and restarts to the old port again" "$(identity)" "$staked"
}

# A validator set up by v1 or by hand: a start script, other directories, the staked key at boot.
migrate() {
  on useradd --create-home --shell /bin/bash solana
  on mkdir -p /mnt/ledger /mnt/ramdisk/accounts /mnt/snapshots /home/solana/.secrets
  on tar -xzf /srv/v1.tar.gz -C /home/solana --strip-components 1
  docker exec -i "$name" bash -e <<'IN'
cp /srv/cluster/staked.json /home/solana/.secrets/identity.json
echo "# SOLANA_ALLNODES_ENDPOINTS_OVERRIDE" >> /home/solana/bin/agave-validator
sed -i s/JitoLabs/HarmonicAgave/ /home/solana/bin/agave-validator
cat > /home/solana/start-agave.sh <<'S'
#!/bin/bash
PARAMS=(
  "--identity" "/home/solana/.secrets/identity.json"
  "--authorized-voter" "/home/solana/.secrets/identity.json"
  "--vote-account" "Vote111111111111111111111111111111111111111"
  "--ledger" "/mnt/ledger" "--accounts" "/mnt/ramdisk/accounts" "--snapshots" "/mnt/snapshots"
  "--limit-ledger-size" "50000000" "--rpc-port" "8899" "--commission-bps" "500"
  "--shred-receiver-address" "192.0.2.9:20000" "--shred-receiver-address" "64.130.53.76:8001" "--no-port-check" "--enable-scheduler-bindings"
)
exec agave-validator "${PARAMS[@]}"
S
chmod +x /home/solana/start-agave.sh
chown -R solana:solana /home/solana /mnt/ledger /mnt/ramdisk /mnt/snapshots
cat > /etc/systemd/system/solana-validator.service <<'S'
[Service]
User=solana
Environment="PATH=/usr/bin:/bin:/home/solana/bin" "METRICS=password"
ExecStart=/home/solana/start-agave.sh
Restart=always
RestartSec=1
Nice=-5
MemorySwapMax=0
[Install]
WantedBy=multi-user.target
S
cat > /etc/systemd/system/harmonic-scheduler.service <<'S'
[Service]
User=solana
ExecStart=/home/solana/bin/harmonic-scheduler --ledger /mnt/ledger --strategy fifo --num-workers 8
Environment=LANDED_CHECK=0
[Install]
WantedBy=multi-user.target
S
systemctl enable --now solana-validator harmonic-scheduler
IN
  sleep 2
  old_pid() { on systemctl show -P MainPID solana-validator; }
  active() { on systemctl is-active "$1" || true; }
  sv migrate-back && fail "migrate-back without a migration"
  schedulers() { echo "$(active harmonic-scheduler) $(active sv-builder) $(on pgrep -fc 'bash .*/harmonic-scheduler')"; }
  state() { echo "$(active solana-validator) $(active sv-validator) $(on cat /mnt/ledger/running-identity)"; }
  pid=$(old_pid)

  sv deploy && fail "deploy next to another validator"
  grep -q 'make migrate' "$work/out" || fail "refusal names migrate"
  step "deploy refuses a host with another validator"

  sv migrate "" DRYRUN=1 && fail "differences were ignored"
  for text in 'sv_ledger_dir: /mnt/ledger' 'commission_bps: ' 'shred-receiver-address: 192.0.2.9:20000 64.130.53.76:8001' \
    'no-port-check' 'sv_client: allnodes-harmonic' 'sv_builder: harmonic' 'cores: auto' 'variable METRICS' \
    'Nice: -5 -> gone' 'MemorySwapMax: 0 -> gone' 'harmonic-scheduler variable LANDED_CHECK: gone'; do
    grep -q -- "$text" "$work/out" || fail "report shows $text"
  done
  grep -q password "$work/out" && fail "the report shows a secret"
  step "every setting that would get lost is reported"

  cat > "$work/legacy.yml" <<'Y'
sv_ledger_dir: /mnt/ledger
sv_accounts_dir: /mnt/ramdisk/accounts
sv_snapshots_dir: /mnt/snapshots
sv_client_options: {commission_bps: 500}
sv_flags: {--shred-receiver-address: ["64.130.53.76:8001", "192.0.2.9:20000"]}
sv_builder: harmonic
sv_builder_options: {region: slc, strategy: fifo}
sv_xdp: {cores: auto}
sv_environment: {METRICS: password}
sv_service: {Nice: -5, MemorySwapMax: 0}
sv_migrate_accept: [--no-port-check, --limit-blockstore-size, LANDED_CHECK]
Y
  sv migrate "-e @$work/legacy.yml" DRYRUN=1 || fail "preview"
  expect "the preview changes nothing" "$(old_pid) $(on ls /opt)" "$pid "

  on systemctl stop harmonic-scheduler
  sv migrate "-e @$work/legacy.yml" DRYRUN=1 && fail "a builder process that does not run was ignored"
  grep -q 'harmonic-scheduler: not running -> runs beside the validator' "$work/out" || fail "report names the process"
  on bash -c 'mkdir -p /var/lib/sv-builder && echo maintenance > /var/lib/sv-builder/stop'
  sv migrate "-e @$work/legacy.yml" DRYRUN=1 || fail "preview with the sidecar kept off"
  grep -q 'harmonic-scheduler: not running -> stays off since .*: maintenance' "$work/out" || fail "report keeps it off"
  on rm /var/lib/sv-builder/stop
  on systemctl start harmonic-scheduler
  step "a builder process that does not run now is reported"

  on bash -c 'echo "[100, 100000]" > /tmp/leader-slots'
  sv migrate "-e @$work/legacy.yml -e sv_restart_wait_minutes=0" && fail "switched before a leader slot"
  grep -q 'solana-validator.service runs as before' "$work/out" || fail "refusal names the running service"
  expect "the old validator runs until a leader gap" "$(old_pid) $(state)" "$pid active inactive $staked"
  on rm /tmp/leader-slots

  on mkdir -p /etc/systemd/system/sv-validator.service.d
  on bash -c 'printf "[Unit]\nRequires=missing.service\n" > /etc/systemd/system/sv-validator.service.d/broken.conf'
  sv migrate "-e @$work/legacy.yml" && fail "a failed start was called a success"
  grep -q 'solana-validator.service runs again' "$work/out" || fail "the report says what runs"
  sleep 2
  expect "the old validator returns if the new one cannot start" "$(state) $(schedulers)" "active inactive $staked active inactive 1"
  on rm /etc/systemd/system/sv-validator.service.d/broken.conf

  sv migrate "-e @$work/legacy.yml" || fail migrate
  expect "migrate keeps the voting identity" "$(state)" "inactive active $staked"
  expect "and the settings of the old unit" "$(on systemctl show -P Nice sv-validator) $(on systemctl show -P MemorySwapMax sv-validator)" "-5 0"
  sleep 2
  expect "only the new scheduler runs" "$(schedulers) $(on systemctl is-enabled harmonic-scheduler || true)" "inactive active 1 disabled"
  on cat /tmp/harmonic-scheduler | grep -q -- '--strategy fifo' || fail "the strategy is kept"
  on systemctl start solana-validator && fail "the old service could still start"
  expect "the old service is blocked" "$(on systemctl is-enabled solana-validator || true) $(state)" "disabled inactive active $staked"
  sv deploy "-e @$work/legacy.yml" || fail "deploy after migrate"
  grep -Eq 'changed=0 ' "$work/out" || fail "deploy after migrate changed something"
  step "deploy after migrate changes nothing"
  on grep -q '^pool time.cloudflare.com' /etc/chrony/chrony.conf || fail "chrony follows the builder"
  step "chrony gets the settings of the builder"
  expect "XDP gets its capabilities" "$(on bash -c 'grep CapEff /proc/$(systemctl show -P MainPID sv-validator)/status')" \
    "$(printf 'CapEff:\t000000c000003000')"

  sv migrate "-e @$work/legacy.yml" || fail "second migrate"
  grep -q 'already runs this validator' "$work/out" || fail "second migrate explains itself"
  step "a second migrate changes nothing"
  sv migrate "-e @$work/legacy.yml -e sv_resume_staked=false" || fail "migrate of a failover host"
  expect "a repeat makes a failover host boot unstaked" "$(on readlink /etc/sv-manager/keys/identity.json)" /etc/sv-manager/keys/unstaked.json

  sv migrate-back "-e @$work/legacy.yml" || fail migrate-back
  sv migrate-back "-e @$work/legacy.yml" || fail "second migrate-back"
  expect "migrate-back returns to the old service" "$(state) $(schedulers)" "active inactive $staked active inactive 1"
  on systemctl start sv-validator && fail "two validators could run"
  expect "and blocks the new one" "$(on systemctl is-enabled sv-validator || true) $(state)" "disabled active inactive $staked"
}

settings() {
  sv deploy "-e sv_buildr=jito" && fail "a misspelled variable was ignored"
  grep -q 'did you mean sv_builder' "$work/out" || fail "the right name is suggested"
  step "a misspelled variable is refused"
  echo '{"sv_xdp": {"cores": "auto", "interface": "eth9"}}' > "$work/xdp.json"
  sv deploy "-e @$work/xdp.json" && fail "XDP on a missing interface"
  grep -q 'no network interface eth9' "$work/out" || fail "the missing interface is named"
  step "XDP needs an existing interface"
  on bash -c 'printf "#!/bin/sh\necho RX: 8192; echo Current hardware settings:; echo RX: 511; echo TX: 512\n" > /usr/local/sbin/ethtool'
  on chmod +x /usr/local/sbin/ethtool
  echo '{"sv_xdp": {"cores": "auto", "zero_copy": true}}' > "$work/xdp.json"
  sv deploy "-e @$work/xdp.json" && fail "zero-copy with odd rings"
  grep -q 'eth0 has 511\.' "$work/out" || fail "the ring size is named"
  step "zero-copy XDP needs rings that are a power of two"

  echo '{"sv_environment": {"TRICKY": "zebra \"b\" \\c $d"}}' > "$work/environment.json"
  sv deploy "-vv --diff -e @$work/environment.json" || fail "deploy with a variable"
  grep -q zebra "$work/out" && fail "the output shows a value"
  expect "the validator gets the exact value of a variable" \
    "$(on bash -c 'tr "\0" "\n" < /proc/$(systemctl show -P MainPID sv-validator)/environ | grep TRICKY')" 'TRICKY=zebra "b" \c $d'
  on touch /var/log/sv-manager/validator.log
  on logrotate --force /etc/logrotate.d/sv-manager
  sleep 1
  expect "log rotation tells the validator to reopen its log" "$(on cat /mnt/solana/ledger/reopened)" yes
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
  sv restart "-e @$work/builder.yml" || fail restart
  expect "and keeps it off across a restart" "$(on systemctl is-active sv-builder || true)" inactive
  sv builder-start "-e @$work/builder.yml" || fail builder-start
  expect "until builder-start" "$(on systemctl is-active sv-builder)" active

  # A published program, which leaves by itself once its stop file appears.
  docker exec -i "$name" bash -e <<'IN'
for version in 1 2; do
  mkdir -p /srv/dist/s3cret/v$version
  cat > /srv/dist/s3cret/v$version/program <<S
#!/bin/bash
cat "\$5" > /dev/null || exit 1
echo "v$version \$STUB_MODE \$*" > /mnt/solana/ledger/program-args
while sleep 1; do [ -e "\${@: -1}" ] && exit 79; done
S
done
systemd-run --quiet --unit dist python3 -m http.server 8088 --bind 127.0.0.1 --directory /srv/dist
IN
  printf 'client cert\n' > "$work/keys/node/client.crt"
  published() { # <version in the URL> <version of the checksum>
    printf 'sv_builder: stub-release\nsv_builder_options: {program_sha256: %s}\nsv_builder_secrets: {dist: "%s"}\n' \
      "$(on sha256sum "/srv/dist/s3cret/v$2/program" | cut -d' ' -f1)" "http://127.0.0.1:8088/s3cret/v$1" > "$work/published.yml"
  }
  published 9 1
  sv deploy "-e @$work/published.yml" && fail "a missing program was installed"
  grep -q 'Could not download program: .*404' "$work/out" || fail "the failure names the program"
  grep -q s3cret "$work/out" && fail "the failure shows the secret"
  step "a failed download names the program, not the secret"

  published 1 1
  sv deploy "-e @$work/published.yml" || fail "deploy of a published sidecar"
  sv restart "-e @$work/published.yml" || fail "restart into the published sidecar"
  sleep 2
  files=$(on bash -c 'echo /opt/sv-manager/releases/builder-files-*')
  expect "the sidecar gets its flags, files and settings" "$(on cat /mnt/solana/ledger/program-args)" \
    "v1 published run --identity $staked --cert $files/client.crt --stop-file /var/lib/sv-builder/stop"
  expect "its file belongs to the validator's user" "$(on stat -c '%U %a' "$files/client.crt")" "solana 600"
  expect "the builder sets the start limit" "$(on systemctl show -P StartLimitBurst sv-builder)" "3"
  on grep -rqs s3cret /opt/sv-manager /etc/systemd/system && fail "the secret is on the host"
  step "the secret stays off the host"

  on bash -c 'echo "tripped: lost the link" > /var/lib/sv-builder/stop'; sleep 3
  expect "a sidecar that stops itself is not restarted" "$(on systemctl show -P ExecMainStatus sv-builder) $(on systemctl is-active sv-builder || true)" "79 failed"
  published 2 2
  sv deploy "-e @$work/published.yml" || fail "deploy of a new program"
  pid=$(main_pid)
  sv restart "-e @$work/published.yml" || fail "restart into a new program"
  grep -q "only the block builder's sidecar changes" "$work/out" || fail "the restart says what it does"
  expect "a new program alone keeps the validator running, and off while it is stopped" \
    "$(main_pid) $(on systemctl is-active sv-builder || true)" "$pid inactive"
  sv status "-e @$work/published.yml" || fail status
  grep -q 'builder sidecar: inactive, off since .*: tripped: lost the link' "$work/out" || fail "status says why"
  step "status says why the sidecar is off"
  sv builder-start "-e @$work/published.yml" || fail builder-start
  sleep 2
  expect "builder-start runs the new program" "$(on systemctl is-active sv-builder) $(on cut -d' ' -f1 /mnt/solana/ledger/program-args)" "active v2"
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

# What a program sees: one JSON object per command. The settings say mainnet, the cluster is the stub.
agent() {
  local code
  call() { # <command> <what jq-like expression must hold> [VARIABLE=value ...]
    make "$1" OUTPUT=json INVENTORY="$work/inventory/testnet.yml" "${@:3}" > "$work/json" 2> "$work/out" || true
    python3 - "$work/json" "$2" <<'PY' || { cat "$work/json"; fail "$1: $2"; }
import json, sys
r = json.load(open(sys.argv[1]))
h = r["hosts"].get("node", {})
sys.exit(not eval(sys.argv[2]))
PY
  }
  field() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$work/json" "$1"; }
  local mainnet=ARGS="-e sv_cluster=mainnet"

  call deploy 'h["outcome"] == "refused" and h["reason"] == "needs_confirm" and not h["changes"]' "$mainnet"
  call deploy 'h["reason"] == "invalid_settings" and "did you mean sv_builder" in h["message"]' ARGS="-e sv_buildr=jito"
  call deploy 'h["reason"] == "invalid_settings"' ARGS="-e sv_plan={}"
  call deploy 'h["reason"] == "invalid_settings" and "sv_code is unknown" in h["message"]' ARGS="-e sv_code=1"
  step "a refusal has a reason and a message"
  call deploy 'r["outcome"] == "ok" and r["dry_run"] and r["confirm"] in h["next"]' DRYRUN=1 "$mainnet"
  code=$(field confirm)
  call deploy 'h["reason"] == "plan_changed" and not h["changes"]' CONFIRM=yes "$mainnet"
  call deploy 'h["reason"] == "plan_changed"' CONFIRM="$code" ARGS="-e sv_cluster=mainnet -e sv_rpc_port=8898"
  call restart 'h["reason"] == "plan_changed"' CONFIRM="$code" "$mainnet"
  step "a code fits only what was previewed"
  on mv /srv/v1.tar.gz /srv/moved.tar.gz
  call deploy 'h["outcome"] == "failed"' CONFIRM="$code" "$mainnet"
  on mv /srv/moved.tar.gz /srv/v1.tar.gz
  call deploy 'r["outcome"] == "ok" and r["confirm"]' DRYRUN=1 "$mainnet"
  code=$(field confirm)
  step "an interrupted first deploy can be repeated"
  call deploy 'r["outcome"] == "ok" and h["changes"] and "make activate NODE=node ENV=mainnet" in h["next"]' CONFIRM="$code" "$mainnet"
  step "the previewed change runs and names the next command"

  call activate 'r["outcome"] != "ok"' ARGS="-e sv_cluster=mainnet --start-at-task='Switch to the staked identity'"
  expect "no way around the confirmation" "$(identity)" "$unstaked"

  on touch /tmp/behind
  call activate 'r["outcome"] == "ok" and "not caught up" in h["messages"][0]' DRYRUN=1 "$mainnet"
  code=$(field confirm)
  call activate 'h["outcome"] == "waiting" and h["reason"] == "wait" and h["retry_after_seconds"] >= 60' CONFIRM="$code" WAIT=0 "$mainnet"
  expect "WAIT=0 gives up at once and changes nothing" "$(identity)" "$unstaked"
  on rm /tmp/behind
  call activate 'r["outcome"] == "ok"' CONFIRM="$code" WAIT=0 "$mainnet"
  expect "the same code works on the next attempt" "$(identity)" "$staked"

  call deploy 'r["outcome"] == "ok" and "not on this host yet" in str(h["messages"])' DRYRUN=1 ARGS="-e sv_cluster=mainnet -e stub=2"
  call deploy 'any("8898" in c.get("diff", "") for c in h["changes"])' DRYRUN=1 ARGS="-e sv_cluster=mainnet -e sv_rpc_port=8898"
  step "a preview shows the change"

  call restart 'r["outcome"] == "ok"' DRYRUN=1 "$mainnet"
  code=$(field confirm)
  on bash -c 'echo "[100, 100000]" > /tmp/leader-slots'
  call restart 'h["reason"] == "wait" and h["message"].endswith("Try again later.")' CONFIRM="$code" WAIT=0 "$mainnet"
  on rm /tmp/leader-slots
  call restart 'r["outcome"] == "ok"' CONFIRM="$code" WAIT=0 "$mainnet"
  call restart 'h["reason"] == "plan_changed"' CONFIRM="$code" WAIT=0 "$mainnet"
  step "one confirmation restarts once"

  call status 'h["report"]["staked"] and h["report"]["service"] == "active" and not h["report"]["restart_needed"]' "$mainnet"
  step "status is data"
}

doctor() {
  # The clock, the disks and the CPU are those of the machine that runs the test, so the command may refuse.
  judged() { # <check>=<level> ...
    make -s doctor INVENTORY="$work/inventory/testnet.yml" OUTPUT=json > "$work/json" 2> "$work/out" || true
    python3 - "$work/json" "$@" <<'PY' || { cat "$work/json" >> "$work/out"; fail "doctor: $*"; }
import json, sys
host = json.load(open(sys.argv[1]))["hosts"]["node"]
found = {check["check"]: check["level"] for check in host["report"]["checks"]}
bad = {"problem", "unknown"} & set(found.values())
assert (host.get("reason") == "unhealthy") == bool(bad), host
wrong = [pair for pair in sys.argv[2:] if found[pair.split("=")[0]] != pair.split("=")[1]]
sys.exit(f"{wrong}, found {found}" if wrong else 0)
PY
  }
  sv deploy || fail deploy
  judged service=ok sync=ok votes=problem keys=ok admission=ok
  grep -q 'make activate' "$work/json" || fail "doctor names the next step"
  step "nobody votes yet"
  sv activate || fail activate
  sv deploy "-e stub=2" && sv restart "-e stub=2" || fail "restart with a new version"
  on touch /tmp/votes-elsewhere  # the cluster's RPC does not see the vote of the stub
  judged service=ok sync=ok votes=ok keys=ok admission=ok blocks=ok version=ok
  step "a node is healthy after a planned restart"
  on touch /tmp/poor
  on systemctl kill -s KILL sv-validator; sleep 3
  judged service=warning admission=problem
  grep -q 'Send it 0.31 SOL' "$work/json" || fail "doctor names the missing sum"
  step "a crash and an empty vote account are found"
  on systemctl disable sv-validator
  on systemctl stop cluster-rpc
  judged service=problem votes=unknown admission=unknown
  step "a check that cannot be made is no success"
}

# The real collectors send to a real Prometheus, which shares the network of the host.
metrics() {
  mkdir "$work/prometheus"
  echo 'global: {}' > "$work/prometheus/prometheus.yml"
  local login=sv:secret-token  # made up, web.yml has its hash
  echo 'basic_auth_users: {sv: "$2y$05$bN7SKQBR8qrOBE0I72GSluUsdutn1luP8AWUS5Ufju1bk6OyW63Gy"}' > "$work/prometheus/web.yml"
  docker run -d --name "$name-b" --network "container:$name" -v "$work/prometheus:/etc/prometheus:ro" prom/prometheus:v3.17.0 \
    --config.file=/etc/prometheus/prometheus.yml --web.config.file=/etc/prometheus/web.yml --web.enable-remote-write-receiver >/dev/null
  query() { on curl -s -u "$login" --data-urlencode "query=$1" http://127.0.0.1:9090/api/v1/query |
    python3 -c 'import json, sys; print(" ".join(r["value"][1] for r in json.load(sys.stdin)["data"]["result"]))'; }
  to() { echo "{\"sv_metrics_url\": \"$1/api/v1/write\", \"sv_metrics_user\": \"sv\", \"sv_metrics_token\": \"$2\"}" > "$work/metrics.json"; }
  local with="-e @$work/metrics.json"

  sv deploy || fail "deploy without metrics"
  on test -e /etc/sv-manager/metrics && fail "installed without a URL"
  step "nothing is installed without a URL"
  to http://127.0.0.1:9090 wrong-token
  sv deploy "$with" && fail "a wrong token was accepted"
  grep -q 'wrong user or token (401)' "$work/out" || fail "refusal names the token"
  to http://192.0.2.1:9090 secret-token
  sv deploy "$with" && fail "the token would cross the network in the clear"
  grep -q 'https://' "$work/out" || fail "refusal names https"
  on test -e /etc/sv-manager/metrics && fail "installed after a refusal"
  step "a wrong receiver is refused before anything is installed"

  to http://127.0.0.1:9090 secret-token
  sv deploy "$with" DRYRUN=1 || fail "preview with metrics"
  on test -e /etc/sv-manager/metrics && fail "a preview installed something"
  grep -q 'secret-token' "$work/out" && fail "the preview shows the token"
  step "a preview changes nothing and hides the token"
  pid=$(main_pid)
  sv deploy "$with" || fail "deploy with metrics"
  grep -q 'secret-token' "$work/out" && fail "the output shows the token"
  on bash -c 'grep -l secret-toke[n] /proc/[0-9]*/cmdline' | grep . && fail "a command line shows the token"
  expect "the validator is not touched" "$(main_pid)" "$pid"
  sv deploy "$with" || fail "second deploy with metrics"
  grep -Eq 'changed=0 ' "$work/out" || fail "second deploy with metrics changed something"
  step "second deploy with metrics changes nothing"
  for _ in {1..40}; do
    [ "$(query 'solana_validator_leader_slots_by_epoch_total')" ] && [ "$(query 'node_load1')" ] && break
    sleep 5
  done
  expect "the vote account's balance arrives" "$(query 'solana_account_balance{validator="node",cluster="testnet",address=~"Vote.+"}')" 10
  expect "the state of the service arrives" "$(query 'node_systemd_unit_state{name="sv-validator.service",state="active"}')" 1
  expect "the health of the disks is read" "$(query 'node_textfile_scrape_error')" 0
  query 'count({validator="node"})' > "$work/series"
  step "$(cat "$work/series") series per host"
  on curl -s -u "$login" -G --data-urlencode 'match[]={validator="node"}' http://127.0.0.1:9090/api/v1/label/__name__/values > "$work/names"
  # A container has no NVMe disk, and this validator produced no block.
  python3 - "$work/names" monitoring/*.* <<'PY' || fail "the dashboard or an alert uses a metric that never arrives"
import json, re, sys
known = set(json.load(open(sys.argv[1]))["data"]) | {"solana_validator_fee_rewards", "solana_exporter"}
used = {name for path in sys.argv[2:] for name in re.findall(r"\b(?:solana|node)_[a-z0-9_]+\b", open(path).read())}
missing = used - known
sys.exit(f"missing: {missing}" if missing or not used else 0)
PY
  step "every metric of the dashboard and the alerts arrives"

  sv deploy "" DRYRUN=1 || fail "preview without metrics"
  sv deploy || fail "deploy without metrics again"
  expect "without the URL everything is removed" \
    "$(on bash -c 'ls -d /etc/sv-manager/metrics /etc/systemd/system/sv-{metrics,exporter,disk}* 2>/dev/null; systemctl is-active sv-metrics sv-exporter' | sort -u)" inactive
}

ledger=/mnt/solana/ledger
b() { docker exec "$name-b" "$@"; }
voters() { echo "$(identity) $(b cat $ledger/running-identity)"; }

# Two hosts of a failover pair, `node` votes and `b` is ready.
pair() {
  start_node "$name-b"
  docker exec "$name-b" bash -c 'echo 4 > /srv/unstaked-byte'
  cp -R "$work/keys/node" "$work/keys/b"
  python3 - "$work/inventory/testnet.yml" "$name-b" <<'PY'
import sys, yaml
path, container = sys.argv[1:]
inventory = yaml.safe_load(open(path))
hosts = inventory["all"]["hosts"]
hosts["node"]["sv_resume_staked"] = False
hosts["b"] = {**hosts["node"], "ansible_host": container}
yaml.safe_dump(inventory, open(path, "w"))
PY
  sv deploy "" NODE=all || fail deploy
  spare=$(b cat $ledger/running-identity)
  sv activate "" NODE=node || fail activate
  for host in on b; do $host touch /tmp/voted-before; done
}
history() { on su solana -c "echo first vote > $ledger/vote_history-$staked.bin"; }

hotswap() {
  pair
  sv hotswap "" NODE=b && fail "moved without a vote history"
  grep -q 'has no vote history' "$work/out" || fail "refusal names the history"
  spare_pid=$(b systemctl show -P MainPID sv-validator)
  sv upgrade "-e stub=2" NODE=all && fail "upgraded a pair that cannot hotswap"
  grep -q 'has no vote history' "$work/out" || fail "the upgrade names the history"
  expect "an upgrade refuses what the hotswap would refuse before it restarts" "$(b systemctl show -P MainPID sv-validator)" "$spare_pid"
  history
  step "a hotswap needs a voter with a history"
  sv hotswap "-e sv_resume_staked=true" NODE=b && fail "a host of the pair may boot staked"
  grep -q 'sv_resume_staked: false' "$work/out" || fail "refusal names the setting"
  step "no host of the pair may boot staked"
  sv hotswap "" NODE=b DRYRUN=1 || fail preview
  expect "the preview changes nothing" "$(voters)" "$staked $spare"

  sv hotswap "" NODE=b || fail hotswap
  grep -Eo 'Nobody voted for about [01]\.[0-9] s' "$work/out" || fail "nobody voted for too long"
  expect "the identity moves" "$(voters)" "$unstaked $staked"
  expect "with the very last vote" "$(b cat $ledger/vote_history-$staked.bin)" "last vote"
  expect "both hosts boot unstaked" "$(on readlink /etc/sv-manager/keys/identity.json) $(b readlink /etc/sv-manager/keys/identity.json)" \
    "/etc/sv-manager/keys/unstaked.json /etc/sv-manager/keys/unstaked.json"
  sv hotswap "" NODE=b || fail "second hotswap"
  grep -q 'votes already' "$work/out" || fail "a repeat has nothing to do"
  step "a repeat changes nothing"
  sv hotswap "" NODE=node || fail "hotswap back"
  expect "and moves back" "$(voters)" "$staked $spare"

  versions() { echo "$(running_version) $(name=$name-b running_version)"; }
  pids() { echo "$(main_pid) $(b systemctl show -P MainPID sv-validator)"; }
  sv upgrade "-e stub=2" NODE=b && fail "upgraded one host of a pair"
  grep -q 'node also has the vote account' "$work/out" || fail "refusal names the other host"
  step "an upgrade takes every host of the validator"
  sv upgrade "-e stub=2" NODE=all DRYRUN=1 || fail "preview of the upgrade"
  grep -q 'takes over voting from node' "$work/out" || fail "the preview tells the order"
  expect "the preview of the upgrade changes nothing" "$(voters) $(versions)" "$staked $spare 1 1"
  sv upgrade "-e stub=2" NODE=all || fail upgrade
  grep -Eo 'Nobody voted for about [01]\.[0-9] s' "$work/out" || fail "nobody voted for too long"
  expect "the spare upgrades and takes over, then the other host upgrades" "$(voters) $(versions)" "$unstaked $staked 2 2"
  before=$(pids)
  sv upgrade "-e stub=2" NODE=all || fail "repeated upgrade"
  expect "a repeat restarts nothing" "$(pids) $(voters)" "$before $unstaked $staked"

  sv deploy "-e stub=1" NODE=all && sv restart "-e stub=1" NODE=node || fail "an upgrade that stopped after the spare"
  before=$(main_pid)
  sv upgrade "-e stub=1" NODE=all || fail "upgrade that goes on"
  expect "a new run goes on where the last one stopped" "$(main_pid) $(voters) $(versions)" "$before $staked $spare 1 1"
}

# What can go wrong while the identity moves, and a dead host.
failover() {
  pair
  history
  b touch /tmp/refuse
  sv hotswap "" NODE=b && fail "a refusal was called a success"
  grep -q 'node votes again' "$work/out" || fail "the report says who votes"
  expect "the old host votes again if the new one refuses" "$(voters)" "$staked $spare"
  expect "and no outdated history stays behind" "$(b bash -c "ls $ledger | grep -c vote_history" || true)" 0
  b rm /tmp/refuse

  on touch /tmp/mute
  sv hotswap "" NODE=b && fail "went on although voting may not have stopped"
  grep -q 'does not confirm that voting has stopped' "$work/out" || fail "the report names the log"
  expect "without a confirmation the identity stays" "$(voters)" "$staked $spare"
  on rm /tmp/mute; sleep 2

  on su solana -c "flock $ledger/.sv-manager-hotswap sleep 25" & holder=$!
  sv hotswap "" NODE=b && fail "two hotswaps at once"
  grep -q 'another hotswap runs' "$work/out" || fail "refusal names the other hotswap"
  expect "only one hotswap at a time" "$(voters)" "$staked $spare"
  wait "$holder"

  (until [ "$(identity)" = "$unstaked" ]; do sleep 0.1; done; docker pause "$name-b" >/dev/null) & breaker=$!
  sv hotswap "" NODE=b && fail "a lost connection was called a success"
  wait "$breaker"; docker unpause "$name-b" >/dev/null
  grep -q 'It is unclear who votes' "$work/out" || fail "the report says what is unknown"
  expect "after a lost connection nobody votes" "$(voters)" "$unstaked $spare"
  sv activate "" NODE=node && fail "activated while the other host may still take the identity"
  grep -q 'may still start to vote' "$work/out" || fail "refusal names the other host"
  step "after a hotswap activate waits for the other host to give up"
  sv hotswap "" NODE=b && fail "moved an identity that nobody runs"
  grep -q 'If nobody votes, use' "$work/out" || fail "refusal names make activate"
  on su solana -c "echo 1 > $ledger/.sv-manager-hotswap"  # long ago
  sv activate "" NODE=node || fail "the way out that the report names"
  expect "and the named way out works" "$(voters)" "$staked $spare"

  docker rm -f "$name" >/dev/null
  b rm -f "$ledger/vote_history-$staked.bin"
  sv activate "" NODE=b || fail "failover"
  expect "a dead host is replaced without its history" "$(b cat $ledger/running-identity)" "$staked"
}

# A made-up patch for a stub client that is built from a git repository.
patches() {
  mkdir -p "$work/client" "$work/patches" "$work/clients" "$work/builders/stub"
  echo '{default_client: stub-client, clients: {stub-client: ">=4.4.0"}}' > "$work/builders/stub/builder.yaml"
  cp tests/e2e/stub/bin/agave-validator "$work/client/"
  git -C "$work/client" init -q && git -C "$work/client" add .
  git -C "$work/client" -c user.name=t -c user.email=t@t commit -qm x
  cat > "$work/clients/stub-client.yaml" <<Y
extends: jito
source:
  git: file://$work/client
  commits: {4.5.1: $(git -C "$work/client" rev-parse HEAD)}
  programs: [agave-validator]
  build: |
    [ ! -e /srv/slow ] || sleep 20
    [ ! -e /srv/broken ] || { echo "made-up compiler error"; exit 1; }
    mkdir -p target/release && cp agave-validator target/release/
Y
  write_patch() { # <text in the program> <what replaces it>
    sed "s/$1/$2/" "$work/client/agave-validator" > "$work/changed"
    { diff -u --label a/agave-validator --label b/agave-validator "$work/client/agave-validator" "$work/changed" || true; } > "$work/patches/made-up.patch"
  }
  start_node "$name-b"
  local node
  for node in "$name" "$name-b"; do
    docker cp -q "$work/client" "$node:/srv/stub-client"
    docker exec "$node" git config --system "url.file:///srv/stub-client.insteadOf" "file://$work/client"
  done
  cat > "$work/patched.yml" <<Y
sv_builder: stub
sv_builder_paths: ["$PWD/builders", "$work/builders"]
sv_client_paths: ["$PWD/clients", "$work/clients"]
sv_patches: [made-up]
Y
  local with="-e @$work/patched.yml"
  release() { on bash -c 'grep -o "/opt/sv-manager/releases/[^/]*" /opt/sv-manager/staged/start.sh | head -1'; }

  sv deploy || fail "deploy without patches"
  pid=$(main_pid)
  sv deploy "$with" DRYRUN=1 && fail "a missing patch was ignored"
  grep -q 'made-up.patch does not exist' "$work/out" || fail "the missing file is named"
  write_patch src:00000000 src:other
  sed -i.bak 's/^-.*src:0.*/-something else/' "$work/patches/made-up.patch"
  sv deploy "$with" DRYRUN=1 && fail "a patch that does not apply passed the preview"
  grep -q 'patch made-up does not apply' "$work/out" && grep -q 'agave-validator:' "$work/out" || fail "the patch and the file are named"
  expect "a preview finds a patch that does not apply" "$(on ls /var/lib/sv-build 2>/dev/null || true)" ""

  write_patch src:00000000 src:first
  sv deploy "$with" DRYRUN=1 || fail "preview with a patch"
  grep -q 'compiles it with the patches made-up on this host' "$work/out" || fail "the preview announces the build"
  code=$(grep -o 'CONFIRM=[0-9a-f]*' "$work/out" | head -1)
  write_patch src:00000000 src:second
  sv deploy "$with" "$code" && fail "a patch was exchanged after the preview"
  step "a code covers the content of a patch"

  on touch /srv/slow
  sv deploy "$with" WAIT=0 && fail "WAIT=0 waited for a build"
  grep -q 'Still compiling stub-client-4.5.1-' "$work/out" || fail "the refusal says what runs"
  unit=$(on bash -c 'systemctl list-units --plain --no-legend "sv-build-*" | cut -d" " -f1')
  expect "the build has its own user and never competes with the validator" \
    "$(on systemctl show -P User -P CPUSchedulingPolicy -P OOMScoreAdjust "$unit" | sort | tr '\n' ' ')" "1000 5 sv-build "
  sv deploy "$with" || fail "a repeated deploy picks the build up"
  expect "the validator went on meanwhile" "$(main_pid)" "$pid"
  sv deploy "$with" || fail "second deploy"
  grep -Eq 'changed=0 ' "$work/out" || fail "second deploy changed something"
  step "second deploy changes nothing"
  sv restart "$with" || fail restart
  sv status "$with" || fail status
  grep -q 'client: stub-client 4.5.1 with the patches made-up' "$work/out" || fail "status names the patches"
  expect "the patched program runs beside the official ones" \
    "$(on bash -c "$(release)/bin/agave-validator --version | grep -o src:second; ls $(release)/version")" "src:second
$(release)/version"

  write_patch src:00000000 src:third
  on touch /srv/broken; on rm /srv/slow
  before=$(release)
  sv deploy "$with" && fail "a failed build was called a success"
  grep -q 'made-up compiler error' "$work/out" || fail "the compiler's message is shown"
  expect "a failed build stages nothing" "$(release)" "$before"
  cat >> "$work/inventory/testnet.yml" <<Y
    b:
      ansible_connection: community.docker.docker
      ansible_host: $name-b
      ansible_user: root
Y
  on touch /srv/slow
  sv deploy "$with" NODE=node WAIT=0 && fail "WAIT=0 waited for a build"
  sleep 24
  sv deploy "$with" NODE=node WAIT=0 && fail "a failure between two calls was missed"
  grep -q 'made-up compiler error' "$work/out" || fail "a later call tells the failure"
  step "a build that failed between two calls is reported"
  mv "$work/patches" "$work/away"
  sv status "$with" NODE=node && sv activate "$with" NODE=node || fail "a machine without the patches"
  expect "a machine without the patches can activate" "$(identity)" "$staked"
  mv "$work/away" "$work/patches"
  sv deploy "$with -e sv_build_host=b" NODE=node || fail "build on another host"
  expect "another host compiles for this one" "$(on "$(release)/bin/agave-validator" --version | grep -o src:third)" src:third
  sv deploy "" NODE=node || fail "deploy without the patch"
  expect "without the patch the official release is staged" "$(release | grep -c stub-client || true)" 0
}

# The stand-in is compiled from a repository like the real one, and takes a file instead of flags.
stub_firedancer() { # [container]
  local node=${1:-$name}
  mkdir -p "$work/clients" "$work/builders/stub"
  echo '{default_client: stub-fd, clients: {stub-fd: ">=26.11.0"}}' > "$work/builders/stub/builder.yaml"
  docker cp -q tests/e2e/stub/firedancer "$node:/srv/stub-fd"
  docker exec "$node" bash -c 'cd /srv/stub-fd && git init -q && git add . && git -c user.name=t -c user.email=t@t commit -qm x'
  cat > "$work/clients/stub-fd.yaml" <<Y
extends: firedancer
source:
  git: file:///srv/stub-fd
  commits: {26.11.5: $(docker exec "$node" git -C /srv/stub-fd rev-parse HEAD)}
  native: true
  output: build
  programs: [firedancer]
  build: mkdir -p build && cp firedancer build/
Y
  cat > "$work/fd.yml" <<Y
sv_builder: stub
sv_builder_paths: ["$PWD/builders", "$work/builders"]
sv_client_paths: ["$PWD/clients", "$work/clients"]
sv_client_version: ""
sv_client_url: ""
sv_client_sha256: ""
Y
}

firedancer() {
  stub_firedancer
  local with="-e @$work/fd.yml"
  echo '{"sv_config": {"nonsense": {"a": 1}}}' > "$work/bad.json"
  sv migrate "$with" && fail "migrated to Firedancer"
  grep -q 'cannot switch to stub-fd' "$work/out" || fail "refusal of migrate names the reason"
  sv deploy "$with -e @$work/bad.json" && fail "a setting that the client does not know was accepted"
  grep -q 'does not accept this configuration: .*nonsense.a' "$work/out" || fail "the unknown setting is named"
  step "the client itself checks the configuration"

  sv deploy "$with" || fail deploy
  expect "it starts unstaked and prepares the host before" "$(on cat /tmp/configured) $(identity)" "init $unstaked"
  sv deploy "$with" || fail "second deploy"
  grep -Eq 'changed=0 ' "$work/out" || fail "second deploy changed something"
  step "second deploy changes nothing"
  on touch /tmp/votes-elsewhere
  sv activate "$with" && fail "activated while voting elsewhere"
  on rm /tmp/votes-elsewhere
  expect "a voting identity is not activated" "$(identity)" "$unstaked"
  pid=$(main_pid)
  on systemctl kill -s STOP sv-validator  # it accepts connections and answers none, like the real one while it loads
  sv restart "$with" || fail "restart while it loads"
  [ "$(main_pid)" != "$pid" ] || fail "nothing was restarted while it loads"
  step "a validator that is still loading can be restarted"
  sv activate "$with" || fail activate
  expect activate "$(identity)" "$staked"
  pid=$(main_pid)
  on touch /tmp/votes-elsewhere  # the RPC of the cluster sees no votes without it
  on systemctl kill -s STOP sv-validator
  sv restart "$with" && fail "restarted a voter that does not answer"
  grep -q 'is voting right now' "$work/out" || fail "refusal says that it votes"
  on systemctl kill -s CONT sv-validator
  on rm /tmp/votes-elsewhere
  expect "one that votes and does not answer is left alone" "$(main_pid)" "$pid"
  on systemctl kill -s KILL sv-validator; sleep 3
  expect "a crash keeps the staked identity" "$(identity)" "$staked"
  sv status "$with" || fail status
  grep -q 'client: stub-fd 26.11.5' "$work/out" && grep -q "$staked (staked)" "$work/out" || fail "status shows the client and the role"
  step status

  on bash -c 'echo "[100, 100000]" > /tmp/leader-slots'
  pid=$(main_pid)
  sv restart "$with -e sv_restart_wait_minutes=0" && fail "restarted before a leader slot"
  grep -q 'Nothing changed: the next gap' "$work/out" || fail "refusal names the next gap"
  expect "a restart waits for a leader gap" "$(main_pid)" "$pid"
  on rm /tmp/leader-slots
  sv restart "$with" || fail restart
  [ "$(main_pid)" != "$pid" ] || fail "nothing was restarted"
  expect "and keeps the identity" "$(identity)" "$staked"
  on logrotate --force /etc/logrotate.d/sv-manager
  expect "log rotation empties the log that it keeps open" "$(on stat -c %s /var/log/sv-manager/validator.log)" 0
  expect "its commands leave no logs behind" "$(on bash -c 'ls /tmp/fd-* 2>/dev/null | grep -vc keys' || true)" 0
}

# From one kind of client to the other and back.
change() {
  stub_firedancer
  local with="-e @$work/fd.yml"
  sv deploy "$with" && sv activate "$with" || fail "a voting Firedancer"
  on bash -c "echo '{\"unit\": \"old.service\", \"sidecar\": \"\", \"boots_as\": \"$staked\"}' > /opt/sv-manager/migrated-from.json"
  on systemctl stop sv-validator
  sv migrate-back "$with" && fail "the old service took over the votes"
  grep -q 'sv-validator.service is Firedancer' "$work/out" || fail "refusal of migrate-back names the reason"
  on rm /opt/sv-manager/migrated-from.json; on systemctl start sv-validator
  step "the service from before a migration does not go on with its votes"
  sv deploy || fail "deploy of another kind of client"
  sv restart && fail "another kind of client took over the votes"
  grep -q 'client is of another kind' "$work/out" || fail "refusal names the reason"
  expect "another kind of client never boots staked" "$(identity)" "$staked"
  sv deploy "-e sv_resume_staked=false" && sv restart "-e sv_resume_staked=false" || fail "change of the client"
  expect "it takes over unstaked, and the host is cleaned up" \
    "$(running_version) $(identity) $(on tail -1 /tmp/configured) $(on bash -c "ls $ledger | grep -c vote_history-$unstaked" || true)" "1 $unstaked fini 0"
  sv activate || fail "activate with the other client"
  sv deploy "$with -e sv_resume_staked=false" && sv restart "$with -e sv_resume_staked=false" && sv activate "$with" || fail "change back"
  expect "and back, with its votes" "$(identity) $(on cat "$ledger/used-history")" "$staked vote_history-$staked.bin"
}

# One host of the pair runs Agave, the other one Firedancer.
mixed() {
  pair
  history
  stub_firedancer "$name-b"
  python3 - "$work/inventory/testnet.yml" "$work/fd.yml" <<'PY'
import sys, yaml
path, client = sys.argv[1:]
inventory = yaml.safe_load(open(path))
inventory["all"]["hosts"]["b"].update(yaml.safe_load(open(client)))
yaml.safe_dump(inventory, open(path, "w"))
PY
  sv deploy "" NODE=b && sv restart "" NODE=b || fail "a spare of another kind"
  sv hotswap "-e sv_allow_untested=false" NODE=b && fail "an unproven pair was not refused"
  grep -q 'b runs Firedancer' "$work/out" || fail "refusal names the host"
  step "votes move between clients of two kinds only on request"

  b touch /tmp/votes-elsewhere  # Firedancer asks the RPC of the cluster, which sees no votes without it
  sv hotswap "" NODE=b || fail "hotswap to Firedancer"
  grep -Eo 'Nobody voted for about [0-9.]+ s' "$work/out"
  expect "Firedancer takes over" "$(voters)" "$unstaked $staked"
  expect "with the very last vote of Agave" "$(b cat $ledger/used-votes)" "last vote"
  on touch /tmp/refuse
  sv hotswap "" NODE=node && fail "a refusal was called a success"
  grep -q 'b votes again' "$work/out" || fail "the report says who votes"
  expect "Firedancer votes again if Agave refuses" "$(voters)" "$unstaked $staked"
  on rm /tmp/refuse
  sv hotswap "" NODE=node || fail "hotswap to Agave"
  grep -Eo 'Nobody voted for about [0-9.]+ s' "$work/out"
  expect "Agave takes over" "$(voters)" "$staked $spare"
  expect "with the votes of Firedancer" "$(on cat "$ledger/vote_history-$staked.bin")" "votes of firedancer"
}

# Jito's registry and one BAM node, both on the container's loopback.
bam() {
  on bash -ec 'mkdir -p /srv/registry/v1
echo "{\"nodes\": [{\"ip\": \"127.0.0.1\", \"grpc_port\": 8903, \"region\": \"here\"}]}" > /srv/registry/v1/nodes
systemd-run --quiet --unit bam-registry python3 -m http.server 8902 --bind 127.0.0.1 --directory /srv/registry
systemd-run --quiet --unit bam-node python3 -c "import socket; s = socket.create_server((\"127.0.0.1\", 8903))
while True: s.accept()[0].close()"'
  cat > "$work/builder.yml" <<B
sv_builder: bam
sv_builder_options: {registry_url: "http://127.0.0.1:8902/v1/nodes"}
B
  judged() { # <check>=<level> ...
    make -s doctor INVENTORY="$work/inventory/testnet.yml" ARGS="-e @$work/builder.yml" OUTPUT=json > "$work/json" 2> "$work/out" || true
    python3 - "$work/json" "$@" <<'PY' || { cat "$work/json" >> "$work/out"; fail "doctor: $*"; }
import json, sys
found = {c["check"]: c["level"] for c in json.load(open(sys.argv[1]))["hosts"]["node"]["report"]["checks"]}
wrong = [pair for pair in sys.argv[2:] if found[pair.split("=")[0]] != pair.split("=")[1]]
sys.exit(f"{wrong}, found {found}" if wrong else 0)
PY
  }
  bam_status() { sv status "-e @$work/builder.yml" || fail status; grep -o 'bam: [^"]*' "$work/out" | head -1; }

  on bash -c 'echo "{\"nodes\": [{\"ip\": \"192.0.2.1\", \"grpc_port\": 50056, \"region\": \"far\"}]}" > /srv/registry/v1/nodes'
  sv deploy "-e @$work/builder.yml" && fail "deployed although no BAM node answers"
  grep -q 'No BAM node answers' "$work/out" || fail "the refusal names the reason"
  step "a host that reaches no BAM node is refused"
  on bash -c 'echo "{\"nodes\": [{\"ip\": \"127.0.0.1\", \"grpc_port\": 8903, \"region\": \"here\"}]}" > /srv/registry/v1/nodes'
  sv deploy "-e @$work/builder.yml" || fail deploy
  on grep -q -- '--shred-receiver-address' /opt/sv-manager/current/start.sh || fail "the flags of Jito's example"
  expect "an unstaked node waits for leader slots" "$(bam_status)" "bam: waits: a BAM node accepts this identity once it has leader slots in this epoch"
  sv activate "-e @$work/builder.yml" || fail activate
  on bash -c 'echo [5, 6] > /tmp/leader-slots'
  expect "a leader connects" "$(bam_status)" "bam: connected, TPU 192.0.2.50:8009"
  judged bam=ok "identity balance=ok"

  sv builder-stop "-e @$work/builder.yml" || fail builder-stop
  expect "builder-stop turns BAM off in the running validator" "$(on cat /mnt/solana/ledger/bam-config)" "--bam-url"
  expect "status tells a stop from a failure" "$(bam_status)" "bam: off since \`make builder-stop\`, \`make builder-start\` turns it on"
  judged bam=warning
  sv builder-stop "-e @$work/builder.yml" || fail "builder-stop again"
  grep -q 'changed=0' "$work/out" || fail "a second stop changes nothing"
  before=$(main_pid)
  sv builder-start "-e @$work/builder.yml" || fail builder-start
  expect "builder-start turns it on without a restart" \
    "$(on cat /mnt/solana/ledger/bam-config) $(main_pid)" "--bam-url http://127.0.0.1:8902/v1/nodes $before"
  expect "and it connects again" "$(bam_status)" "bam: connected, TPU 192.0.2.50:8009"

  on touch /tmp/bam-down
  judged bam=problem
  step "a leader without BAM is a problem"

  for file in bam.py bam_boost.py solana.py; do docker cp -q "plugins/module_utils/$file" "$name:/tmp/$file"; done
  on python3 -E -s /tmp/bam.py /tmp/bam.prom /opt/sv-manager http://127.0.0.1:8899 http://127.0.0.1:8900 agave
  expect "the collector writes the state" "$(on grep -v '#' /tmp/bam.prom | tr '\n' ' ')" "sv_bam_stopped 0 sv_bam_scheduled 1 sv_bam_connected 0 "

  # BAM Boost with a stand-in for Jito's claim program, which may write only where its sandbox lets it.
  on bash -ec 'mkdir /srv/stub-boost && cd /srv/stub-boost && git init -q
cat > boost-cli <<"S"
#!/bin/bash
log=/opt/sv-manager/bam-boost
echo "$*" >> $log/calls
epoch=$(sed -n "s/.*--epoch \([0-9-]*\).*/\1/p" <<< "$*")
[ -e /srv/boost-fail ] && { echo "Error: blockhash not found" >&2; exit 1; }
grep -qx -- "$epoch" $log/claimed 2>/dev/null && { echo "Error: subsidy for this epoch has already been claimed." >&2; exit 1; }
echo "$epoch" >> $log/claimed
echo $(( $(cat $log/held 2>/dev/null || echo 0) + 7 )) > $log/held
S
cat > spl-token <<"S"
#!/bin/bash
log=/opt/sv-manager/bam-boost
echo "$*" >> $log/token-calls
[ "$1" = address ] && { echo "{\"associatedTokenAddress\": \"TokenAccount1111111111111111111111111111111\"}"; exit; }
[ -e /srv/forward-fail ] && { echo "Error: unable to confirm transaction" >&2; exit 1; }
echo 0 > $log/held
S
chmod +x boost-cli spl-token && git add . && git -c user.name=t -c user.email=t@t commit -qm x && git tag v1 && chmod -R a+rX .'
  staked=$(tests/e2e/stub/bin/solana-keygen pubkey "$work/keys/node/identity.json")
  on bash -c "for e in 0 1; do mkdir -p /srv/registry/trees/testnet/\$e
echo '[{\"pubkey\": \"Other\", \"amount\": 1}, {\"pubkey\": \"$staked\", \"amount\": 7}]' > /srv/registry/trees/testnet/\$e/merkle_tree.json; done"
  mkdir -p "$work/builders/bam"
  python3 - "$work/builders/bam/builder.yaml" <<'PY'
import sys, yaml
bam = yaml.safe_load(open("builders/bam/builder.yaml"))
bam["boost"]["source"].update(git="/srv/stub-boost", commit="v1", build="mkdir -p target/release && cp boost-cli target/release/jito-bam-boost-cli")
bam["boost"]["token_cli"].update(git="/srv/stub-boost", commit="v1", build="mkdir -p target/release && cp spl-token target/release")
bam["boost"]["trees"] = "http://127.0.0.1:8902/trees/{cluster}/{epoch}/merkle_tree.json"
yaml.safe_dump(bam, open(sys.argv[1], "w"))
PY
  cp "$work/builder.yml" "$work/without-boost.yml"
  wallet=Wa11et1111111111111111111111111111111111111 mint=J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn
  cat > "$work/builder.yml" <<B
sv_builder: bam
sv_builder_paths: ["$PWD/builders", "$work/builders"]
sv_builder_options: {registry_url: "http://127.0.0.1:8902/v1/nodes", boost: true, boost_forward_to: $wallet}
B
  sv deploy "-e @$work/builder.yml" || fail "deploy with boost"
  boost() { on systemctl start sv-bam-boost.service; }
  boost || { on journalctl -u sv-bam-boost --no-pager | tail; fail "the claim"; }
  expect "boost claims each open epoch whose tree lists the identity" "$(on sort -u /opt/sv-manager/bam-boost/claimed | tr '\n' ' ')" "0 1 "
  on grep -qF -- "--network testnet --epoch 1 --rpc-url http://127.0.0.1:8899 --signer /etc/sv-manager/keys/staked.json --commitment confirmed --jito-bam-boost-program-id BoostxbPp2ENYHGcTLYt1obpcY13HE4NojdqNWdzqSSb" /opt/sv-manager/bam-boost/calls || fail "the arguments of Jito's example"
  signer="--owner /etc/sv-manager/keys/staked.json --fee-payer /etc/sv-manager/keys/staked.json"
  expect "the JitoSOL goes on to the wallet" "$(on grep transfer /opt/sv-manager/bam-boost/token-calls) $(on cat /opt/sv-manager/bam-boost/held)" \
    "transfer $mint ALL $wallet $signer --fund-recipient --url http://127.0.0.1:8899 0"
  on grep -qxF -- "address --token $mint --owner $staked --verbose --output json --url http://127.0.0.1:8899" /opt/sv-manager/bam-boost/token-calls || fail "the account it reads"
  boost || fail "a second claim"
  judged "bam boost=ok"
  expect "a second run finds the epochs claimed and nothing to send" "$(on grep -c transfer /opt/sv-manager/bam-boost/token-calls)" 1
  on bash -c 'touch /srv/boost-fail /srv/forward-fail && echo 5 > /opt/sv-manager/bam-boost/held'
  boost && fail "a failed claim went unnoticed"
  judged "bam boost=warning"
  on python3 -E -s /tmp/bam.py /tmp/bam.prom /opt/sv-manager http://127.0.0.1:8899 http://127.0.0.1:8900 agave
  expect "a failed claim is a warning, and the collector counts it" "$(on grep '^sv_bam_boost_unclaimed' /tmp/bam.prom | tr '\n' ' ')" \
    "sv_bam_boost_unclaimed_epochs 2 sv_bam_boost_unclaimed_lamports 14 "
  expect "and JitoSOL that did not go on" "$(on grep '^sv_bam_boost_forward' /tmp/bam.prom) $(on cat /opt/sv-manager/bam-boost/held)" \
    "sv_bam_boost_forward_failed 1 5"
  cp "$work/without-boost.yml" "$work/builder.yml"
  sv deploy "-e @$work/builder.yml" || fail "deploy without boost"
  on test -e /etc/systemd/system/sv-bam-boost.timer && fail "the claim stays after it was turned off"
  step "turning boost off removes the claim"
}

"$scenario"

#!/bin/bash
# firedancer.sh [program]: compiles the real client (or takes a finished program) and lets it read what we render for it.
# It never runs as a validator here: that takes 24 cores and 256 GB.
set -euo pipefail
cd "$(dirname "$0")/../.."
work=$(mktemp -d)
trap 'docker run --rm -v "$work:/work" ubuntu:24.04 find /work -mindepth 1 -delete; rmdir "$work"' EXIT
python3 - "$work" <<'P'
import pathlib, sys
sys.path[:0] = ["plugins/module_utils", "tests/unit"]
from test_resolver import NODE, plan
work = pathlib.Path(sys.argv[1])
paths = {"identity_link": "/keys/identity.json", "ledger_dir": "/data/ledger", "accounts_dir": "/data/accounts", "snapshots_dir": "/data/snapshots", "log_dir": "/data"}
for builder in ("native", "jito"):
    for cluster in ("testnet", "mainnet"):
        # The address is needed because the container's own is private.
        result = plan(builder=builder, cluster=cluster, client="firedancer", user="solana", params={**NODE["params"], **paths},
                      config={"gossip": {"host": "8.8.8.8"}})
        (work / f"{builder}-{cluster}.toml").write_text(result["config"])
source = result["release"]["source"]
(work / "build.sh").write_text(f"""set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq && apt-get install -qq git ca-certificates {' '.join(source["packages"])} >/dev/null
git init -q /src && cd /src && git fetch -q --depth 1 {source["git"]} {source["commit"]} && git checkout -q FETCH_HEAD
({source["build"]}) > /work/log 2>&1 || {{ tail -40 /work/log; exit 1; }}
cp {source["output"]}/{source["programs"][0]} /work/firedancer
""")
P
if [ $# = 1 ]; then
  cp "$1" "$work/firedancer"
else
  docker run --rm -v "$work:/work" ubuntu:24.04 bash /work/build.sh
  echo "ok   the pinned commit compiles"
fi

cat > "$work/check.sh" <<'C'
set -euo pipefail
useradd --create-home solana
install -m 755 /work/firedancer /usr/local/bin/
mkdir -p /data && chown solana /data
# It plans for the processor it finds, so show it one with 64 threads.
mount -t tmpfs none /sys/devices/system
cpus=/sys/devices/system/cpu node=/sys/devices/system/node/node0
mkdir -p $node/hugepages/hugepages-{2048,1048576}kB
echo 0 | tee $node/hugepages/hugepages-{2048,1048576}kB/{nr,free}_hugepages $node/../{online,possible} >/dev/null
echo 0-63 > $node/cpulist
echo 10 > $node/distance
for i in {0..63}; do
  mkdir -p $cpus/cpu$i/topology $node/cpu$i
  echo "$((i % 32)),$((i % 32 + 32))" > $cpus/cpu$i/topology/thread_siblings_list
  echo 1 > $cpus/cpu$i/online
  ln -s $node $cpus/cpu$i/node0
done
for file in online possible present; do echo 0-63 > $cpus/$file; done
as_user() { runuser -u solana -- "$@"; }
fail() { echo "FAIL $1"; tail -20 /tmp/out; exit 1; }

firedancer --version
for config in /work/*.toml; do
  install -m 644 "$config" /tmp/config.toml
  as_user firedancer mem --config /tmp/config.toml > /tmp/out 2>&1 || fail "$(basename "$config") is refused"
  echo "ok   it accepts $(basename "$config"): $(grep 'Total Memory' /tmp/out | tr -s ' ')"
done
printf '[nonsense]\na = 1\n' >> /tmp/config.toml
as_user firedancer mem --config /tmp/config.toml > /tmp/out 2>&1 && fail "it accepts any setting"
grep -Eq '^WARNING .*\): .*nonsense.a' /tmp/out || fail "it does not name the wrong setting"
echo "ok   it names a wrong setting"

mkdir -m 700 -p /data/snapshots && chown solana:solana /data/snapshots
firedancer configure init snapshots --config /work/native-testnet.toml > /tmp/out 2>&1 || fail "it refuses our snapshot directory"
chmod 750 /data/snapshots
firedancer configure init snapshots --config /work/native-testnet.toml > /tmp/out 2>&1 && fail "any mode does for snapshots now"
echo "ok   it takes a snapshot directory with mode 0700 only"

as_user firedancer keys new /home/solana/key.json > /tmp/out 2>&1 || fail "keys new"
[ "$(stat -c %U:%a /home/solana/key.json)" = solana:600 ] || fail "the key is not private"
echo "ok   it creates a key"
as_user firedancer get-identity > /tmp/out 2>&1 && fail "get-identity without a validator"
grep -q 'No running validator' /tmp/out && grep -Eq '^Log at "/tmp/fd-[^"/]+"$' /tmp/out || fail "get-identity says something else"
echo "ok   get-identity finds no validator, and says where it logs"
firedancer set-identity --help > /tmp/out 2>&1 && grep -q -- --vote-history-file /tmp/out || fail "set-identity"
for word in configure run; do firedancer "$word" --help > /tmp/out 2>&1 || fail "$word"; done
echo "ok   it has every command that sv-manager uses"
C
docker run --rm --privileged -v "$work:/work:ro" ubuntu:24.04 bash /work/check.sh

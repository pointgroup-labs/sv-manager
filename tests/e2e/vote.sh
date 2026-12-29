#!/bin/bash
# `make vote-account` against solana-test-validator: the real vote program and CLI. The host in the inventory
# cannot be reached, so any task that tried to use the server would fail. Needs Agave's CLI 4.1+ on PATH.
set -euo pipefail
cd "$(dirname "$0")/../.."
work=$(mktemp -d)
port=${RPC_PORT:-18899}
url=http://127.0.0.1:$port
cleanup() {
  [ -n "${validator:-}" ] && kill "$validator" && wait "$validator" 2>/dev/null || true  # killed: 143
  rm -rf "$work"
}
trap cleanup EXIT

# Without what mainnet lacks too: a new vote account then has no BLS key, and block fees have no commission.
solana-test-validator --ledger "$work/ledger" --rpc-port "$port" --faucet-port $((port + 1001)) \
  --gossip-port $((port + 1002)) --dynamic-port-range $((port + 1003))-$((port + 1040)) --quiet --slots-per-epoch 64 \
  --deactivate-feature VoteAccount1nitia1izeV211111111111111111111 \
  --deactivate-feature BSJU9mabq6RAZb9cYsunqts1LfZ4Fp9GDAZxFWwevumX >/dev/null 2>&1 &
validator=$!
for _ in $(seq 60); do solana -u "$url" cluster-version >/dev/null 2>&1 && break; sleep 1; done

mkdir -p "$work/keys/node" "$work/inventory"
for key in identity new vote cold; do solana-keygen new --silent --no-bip39-passphrase -o "$work/$key.json"; done
cp "$work/identity.json" "$work/keys/node/identity.json"
key() { solana-keygen pubkey "$work/$1.json"; }
vote=$(key vote)
solana -u "$url" airdrop 100 "$(key identity)" >/dev/null
solana -u "$url" airdrop 10 "$(key new)" >/dev/null
solana -u "$url" -k "$work/identity.json" create-vote-account "$work/vote.json" "$work/identity.json" "$(key cold)" >/dev/null

cat > "$work/inventory/testnet.yml" <<Y
all:
  hosts:
    node:
      ansible_host: 192.0.2.1
      ansible_ssh_common_args: -o ConnectTimeout=3
      sv_cluster: testnet
      sv_vote_account: $vote
      sv_cluster_rpc: $url
Y
sv() { make -s vote-account INVENTORY="$work/inventory/testnet.yml" OUTPUT=json ARGS="${1:-}" "${@:2}" > "$work/out" 2>"$work/err"; }
fail() { echo "FAIL vote: $1"; cat "$work/out"; tail -20 "$work/err"; exit 1; }
step() { echo "ok   vote: $1"; }
expect() { [ "$2" = "$3" ] || fail "$1: expected '$3', got '$2'"; step "$1"; }
reason() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["hosts"]["node"].get("reason", ""))' "$work/out"; }
field() { # the vote account's field on the cluster
  curl -s "$url" -H 'Content-Type: application/json' \
    -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"getAccountInfo\",\"params\":[\"$vote\",{\"encoding\":\"jsonParsed\",\"commitment\":\"confirmed\"}]}" |
    python3 -c 'import json,sys; a=json.load(sys.stdin); print(a["result"]["value"]["data"]["parsed"]["info"].get(sys.argv[1], a))' "$1"
}

cat > "$work/settings.yml" <<Y
sv_vote: {inflation_rewards_commission_bps: 500, block_revenue_collector: vote_account}
sv_validator_info: {name: sv-manager e2e, website: "https://example.com"}
Y
expect "a new vote account has no BLS key" "$(field blsPubkeyCompressed)" None
sv "-e @$work/settings.yml" DRYRUN=1 && fail "a change without the withdrawer"
expect "the withdrawer has to sign the commission" "$(reason)" needs_withdrawer

sv "-e @$work/settings.yml -e sv_withdrawer=$work/identity.json" DRYRUN=1 && fail "another key as withdrawer"
expect "another key is not the withdrawer" "$(reason)" wrong_withdrawer

with="-e @$work/settings.yml -e sv_withdrawer=$work/cold.json"
echo '{"sv_vote": {"block_revenue_commission_bps": 5000}}' > "$work/fees.json"
sv "$with -e @$work/fees.json" DRYRUN=1 && fail "a commission on block fees"
expect "a commission on block fees waits for SIMD-0123" "$(reason)" not_on_cluster

sv "$with" DRYRUN=1 || fail "preview"
grep -q '5 %' "$work/out" || fail "the preview names the commission"
expect "a preview changes nothing" "$(field inflationRewardsCommissionBps)" 10000

sv "$with" || fail "change"
expect "the commission is set" "$(field inflationRewardsCommissionBps)" 500
expect "the fees of its blocks go to the vote account" "$(field blockRevenueCollector)" "$vote"
expect "the BLS key is the identity's" "$(field blsPubkeyCompressed)" "$(solana-keygen bls_pubkey "$work/identity.json")"
solana -u "$url" validator-info get --output json | grep -q 'sv-manager e2e' || fail "validator info"
step "the validator info is published"

sv "$with" || fail "repeat"
grep -q 'matches the inventory' "$work/out" || fail "a repeat finds nothing to change"
step "a repeat changes nothing"

cp "$work/new.json" "$work/keys/node/identity.json"
epoch() { solana -u "$url" epoch --commitment confirmed; }
next_epoch() { local now; now=$(epoch); until [ "$(epoch)" -gt "$now" ]; do sleep 0.5; done; }
# Early in an epoch of 25 s, the old identity takes the one change of voter that the epoch allows.
next_epoch
solana -u "$url" -k "$work/identity.json" vote-authorize-voter-checked "$vote" "$work/identity.json" \
  "$work/identity.json" --use-v2-instruction >/dev/null
sv "$with" && fail "a second change of voter in one epoch"
expect "a second change of voter waits for the next epoch" "$(reason)" wait
next_epoch
sv "$with" || fail "a new identity"
expect "the vote account follows a new identity" "$(field nodePubkey)" "$(key new)"
expect "its BLS key follows as well" "$(field blsPubkeyCompressed)" "$(solana-keygen bls_pubkey "$work/new.json")"
expect "the fees stay where the inventory sends them" "$(field blockRevenueCollector)" "$vote"

echo '{"sv_cluster": "mainnet", "sv_vote": {"inflation_rewards_commission_bps": 0}}' > "$work/mainnet.json"
mainnet="$with -e @$work/mainnet.json"
sv "$mainnet" && fail "mainnet without CONFIRM"
expect "mainnet needs a preview" "$(reason)" needs_confirm
sv "$mainnet" DRYRUN=1 || fail "mainnet preview"
code=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["confirm"])' "$work/out")
sv "$mainnet" CONFIRM="$code" || fail "confirmed change"
expect "CONFIRM makes the change it was given for" "$(field inflationRewardsCommissionBps)" 0

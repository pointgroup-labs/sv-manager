# Monitoring

A host can send its metrics to Grafana Cloud or to a Prometheus of your own. Grafana then shows them and tells you when
something is wrong, even if the whole server is gone. Nothing is installed until you set `sv_metrics_url`.

For a single check without Grafana, use `make doctor`.

## Set it up

1. Create a free [Grafana Cloud](https://grafana.com/products/cloud/) account. The details of its Prometheus show the
   remote write URL and the user name. Create a token there that can only write metrics (`metrics:write`).
2. Add to the inventory, for one host or for all:

   ```yaml
   sv_metrics_url: https://<host>/api/prom/push
   sv_metrics_user: "123456"
   sv_metrics_token: "{{ lookup('env', 'GRAFANA_TOKEN') }}"
   ```

3. Run `make deploy` with `GRAFANA_TOKEN` set in your shell. The validator is not restarted. A wrong address or token
   is refused.
4. In Grafana, open **Dashboards > New > Import** and upload [`monitoring/dashboard.json`](../monitoring/dashboard.json).
5. Open **Alerting > Alert rules**, choose **Import to Grafana-managed rules**, then **Prometheus YAML file**, and upload
   [`monitoring/alerts.yml`](../monitoring/alerts.yml).
6. Under **Alerting > Contact points**, add Telegram, Discord, PagerDuty or another channel, and make it the default in
   **Notification policies**. Send a test message.

To stop, remove `sv_metrics_url` and run `make deploy` again. It removes everything from the host.

## A receiver of your own

Any server that accepts Prometheus remote write works: Prometheus with `--web.enable-remote-write-receiver`,
VictoriaMetrics or Mimir. Keep it away from the validator, or it goes down together with what it watches. A token needs
`https://`. For a token without a user name leave `sv_metrics_user` empty. Prometheus reads `monitoring/alerts.yml`
directly as a rule file.

## What is sent

- About the validator, from [solana-exporter](https://github.com/asymmetric-research/solana-exporter): votes, slots,
  stake, balances, BLS key, blocks, fees and version.
- About the host, from [Grafana Alloy](https://grafana.com/docs/alloy/latest/): CPU, memory, disks, network, clock,
  the services of sv-manager and the wear of NVMe disks.

With Firedancer, solana-exporter asks `sv_cluster_rpc` instead, because Firedancer does not have all the methods it needs.
Set a provider of your own there: a public RPC limits how often it can be asked. The host adds seven of Firedancer's own
metrics; the version and the software of the node are missing from the dashboard.

Logs and keys are never sent. The host name in the inventory, addresses and balances are, so choose a receiver you trust.
A server with 128 threads sends about 3,000 series once a minute; the free plan of Grafana Cloud holds 10,000.

## Good to know

- The first deploy compiles solana-exporter, which takes a minute or two and about 2 GB of disk.
- The token stays on the host in a file that only root and the sender can read.
- If block fees go to the vote account, solana-exporter 3.2.0 ends at each block of the validator and starts again ten
  seconds later ([fix proposed](https://github.com/asymmetric-research/solana-exporter/pull/118)). Votes and balances
  still arrive, with gaps.
- `ServerSilent` keeps firing for a day after you retire a server on purpose. Silence it.
- Without Grafana, `agave-watchtower` from the Solana tools can watch a validator from another machine.

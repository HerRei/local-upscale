# LocalSR benchmark leaderboard

Public results from the app's Benchmark panel. The app (`desktop/src-tauri/src/commands.rs`
`fetch_benchmark_leaderboard` / `submit_benchmark_leaderboard`) uses ONE compile-time URL,
`LOCALSR_LEADERBOARD_URL`, for both the GET and the POST. Set it to
`https://leaderboard.localsr.com/v1/leaderboard`; the service answers GET and POST there
(and POST on `/v1/submissions`). People see the board at `https://leaderboard.localsr.com/`.

The board starts empty and only ever holds results that people chose to upload: no invented
entries from us, nothing seeded. Each result is checked for consistency (known presets and
devices, scores that match the times, a workload behind every score), not proven: anyone can
send a made-up result that adds up. Hiding or deleting it is the remedy (see Owner commands).
Submissions include no IP address, and the service writes no persistent IP address (or hash of one),
no cookie and no request log; it holds sender IPv4 addresses or IPv6 `/64` and `/48` network
prefixes only in memory (1-hour window) to rate-limit abuse.

Submissions use schema version 3 and Benchmark v4 (`localsr-benchmark-v4`, `suite_tier`
`standard`) only; older schemas (1 and 2) and older benchmark versions (v3 and v3.1) are refused
with HTTP 422. Each submission carries 1 to 32 workload rows with frozen model IDs per part
(`quick`, `best`, `cleanup`), allowlisted device types (`cpu`; GPU `mps`/`cuda`/`rocm`/`xpu`/
`directml`/`openvino`; NPU `coreml`/`npu`), per-bucket part rules (`cpu` runs all three, `gpu`
runs `quick` and `best`, `npu` runs `quick`), unique `(preset, device_type, device_slot)`, PSNR
floors (50 dB on GPU, 45 dB on NPU, `null` on CPU), robust CV at most 10% (`integrity.stable` reflects
the frozen 5% steady target), an allowlisted `thermal_state`,
`elapsed_seconds` between 10 and 86400, and `workload_check: "ok"`.

The engine checks [v4 stability](../../../docs/benchmark.md#stability) before rounding.
The server receives the percentages and the stable flag. Individual pass times stay local.

The server recomputes every part score (`floor(1000 * ref / s + 0.5)`), `overall`, and each
per-device bucket score (`cpu`, `gpu`, `npu`, without mixing rows across different devices) and
refuses any claim off by more than 1 or with a mismatched `null`. A score of 1,000 is a fixed
reference score; 2,000 means twice the speed on that test. Submissions also carry `sweep_revision`
(0 to 999; at least 1 when `arch_speeds` is non-empty) and 0 to 64 unique `arch_speeds` rows
(stored with the submission, not ranked and not shown on the page). Groups include the GPU backend
so the same GPU through two backends (for example CUDA and DirectML) stays separate.

## Install (not run yet)

```sh
sudo useradd --system --no-create-home --shell /usr/sbin/nologin localsr-leaderboard
sudo install -d -o localsr-leaderboard -g localsr-leaderboard -m 0750 /var/lib/localsr-leaderboard
sudo install -d /opt/localsr-leaderboard
sudo install -m 0644 localsr_leaderboard.py /opt/localsr-leaderboard/
sudo install -m 0644 localsr-leaderboard.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now localsr-leaderboard
curl -s http://127.0.0.1:8794/healthz
```

Source offer (AGPL-3.0 section 13): the page footer and `GET /source` link to the service's
source. Before `install`, replace `main` in the unit's `LOCALSR_LEADERBOARD_SOURCE` with the
commit you deploy (`git rev-parse HEAD`), so the link shows the code that runs; check it with
`curl -s http://127.0.0.1:8794/source`.

Caddy: `Caddyfile.leaderboard.snippet` is a site block for the mini's shared Caddy (the one
that terminates TLS for the relay), not a Caddy of its own. Append it to that Caddyfile like the
backend snippet, then `caddy validate` and `systemctl reload caddy`. It has no global options on
purpose. It proxies to `127.0.0.1:8794`, caps bodies at 16 KiB, reads each body completely before
it opens the upstream request (`request_buffers`), and has no `log` directive, so there is no
access log for this host.

Before going live, check the hop in front of the service:

- It must overwrite `X-Forwarded-For` with the visitor's address (`header_up X-Forwarded-For
{remote_host}` in the snippet), never append to what the visitor sent. If the shared Caddy
  trusts proxies (`trusted_proxies` in its global `servers` block), add `trusted_proxies_strict`.
- It must keep no access log and no runtime log line with client addresses for this host (the
  shared Caddy's global log filter must drop the request fields).

## Undo

```sh
sudo systemctl disable --now localsr-leaderboard
sudo rm /etc/systemd/system/localsr-leaderboard.service /opt/localsr-leaderboard/localsr_leaderboard.py
# optional, deletes every result for good:
sudo rm -r /var/lib/localsr-leaderboard
```

Builds that carry the URL then show "Could not reach leaderboard server" and keep the
local view; nothing else breaks.

## Backup

```sh
sudo -u localsr-leaderboard sqlite3 /var/lib/localsr-leaderboard/leaderboard.sqlite3 \
  ".backup '/var/lib/localsr-leaderboard/backup.sqlite3'"
```

The file holds only the submissions (hardware names, scores, times, versions) and
timestamps rounded to the hour. A backup taken before a `delete` still holds the deleted run:
after a deletion request, delete it from the backups too (or replace them with a fresh one).

## Owner commands

Run as the service user, e.g. `sudo -u localsr-leaderboard python3 /opt/localsr-leaderboard/localsr_leaderboard.py ...`.
Changes show on the page and in the JSON with the next request (browsers may keep a copy for up
to 60 seconds).

```sh
... list  --db /var/lib/localsr-leaderboard/leaderboard.sqlite3 "RTX 4090"   # ids of matching runs
... list  --db ... --oldest ""   # the 200 oldest runs, for pruning a full board
... hide  --db ... 12 13       # take runs off the board, keep them in the file
... unhide --db ... 12
... delete --db ... 12 13      # remove for good (also the path for a deletion request)
```

`delete` removes the rows, then clears the write-ahead log (`wal_checkpoint(TRUNCATE)`) and
rewrites the file (`VACUUM`), so no copy of the run stays in `leaderboard.sqlite3`, `-wal` or
`-shm`. It works while the service runs. If it says "not finished", a reader held the log for
a moment: run the same command again. Backups taken earlier are not touched (see Backup).

A person asking to be removed can say which hardware they ran; the entry carries no other
identity, so `list` by hardware text and delete the matching ids.

## Read-only mode (kill switch)

```sh
sudo touch /var/lib/localsr-leaderboard/READONLY     # submissions answer 503, the board stays up
sudo rm    /var/lib/localsr-leaderboard/READONLY     # back to normal
```

`LOCALSR_LB_READONLY=1` in the unit's environment does the same.

## Limits

Body at most 16 KiB (JSON only; a schema 3 run with 64 model type rows is at most about 14 KiB),
5 submissions per client and hour (capped at 4× that — 20/hour by default — per IPv6 /48 so one
/48 allocation rotating across /64 subnets stays well below the global cap and cannot lock out
other users), 60
accepted submissions per clock hour overall, identical results are stored once for 7 days. Tune
with `--per-client` and `--per-hour`. A client is an IPv4 address or an IPv6 /64 (one home gets
a whole /64); the service keeps only those prefix keys and the times of their last hits, in memory,
for at most 20000 clients, lost on restart and never written down.

At most 32 connections are handled at once (`--max-handlers`); more get a quick 503. A request
must arrive in full within 15 seconds. Caddy reads the whole body before it passes a request on.

At most 5000 stored runs, hidden ones included (`--max-rows`). Past that, new runs get 503 "full"
and the board stays as it is. Memory grows with the number of distinct machines: 5000 of them
peaked at about 100 MB with typical runs (a submission, then 32 reads at once; Python 3.15 on
macOS) and at about 290 MB when every run is close to the 16 KiB limit (the board rebuild,
measured 12-18), under the unit's `MemoryMax=512M`. To make room, delete runs (hiding does not free a place):
`list --oldest ""` shows the oldest ids, `delete` removes them. Raise `--max-rows` only together
with `MemoryMax`.

## Tests

From the repository root: `.venv/bin/python -m pytest tests/test_localsr_leaderboard.py tests/test_leaderboard_v4_local_e2e.py`.

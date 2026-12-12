# LocalSR benchmark leaderboard

Public results from the app's Benchmark panel. The app (`desktop/src-tauri/src/commands.rs`
`fetch_benchmark_leaderboard` / `submit_benchmark_leaderboard`) uses ONE compile-time URL,
`LOCALSR_LEADERBOARD_URL`, for both the GET and the POST. Set it to
`https://leaderboard.localsr.com/v1/leaderboard`; the service answers GET and POST there
(and POST on `/v1/submissions`). People see the board at `https://leaderboard.localsr.com/`.

The board starts empty and only ever holds results that people chose to upload. Nothing is
seeded. The service keeps no IP address, no hash of one, no cookie and no request log.

## Install (not run yet)

```sh
sudo useradd --system --no-create-home --shell /usr/sbin/nologin localsr-leaderboard
sudo install -d -o localsr-leaderboard -g localsr-leaderboard -m 0750 /var/lib/localsr-leaderboard
sudo install -d /opt/localsr-leaderboard
sudo install -m 0644 localsr_leaderboard.py /opt/localsr-leaderboard/
sudo install -m 0644 localsr-leaderboard.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now localsr-leaderboard
curl -s http://127.0.0.1:8792/healthz
```

Caddy: use `Caddyfile` (listens on 127.0.0.1:8793, 16 KB body limit, no access log, runtime
log discarded) and point the TLS front hop for `leaderboard.localsr.com` at it. Check that the
front hop writes no access log for this host either; the address would otherwise be recorded there.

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
timestamps rounded to the hour.

## Owner commands

Run as the service user, e.g. `sudo -u localsr-leaderboard python3 /opt/localsr-leaderboard/localsr_leaderboard.py ...`.
The page and the JSON refresh within 30 seconds.

```sh
... list  --db /var/lib/localsr-leaderboard/leaderboard.sqlite3 "RTX 4090"   # ids of matching runs
... hide  --db ... 12 13       # take runs off the board, keep them in the file
... unhide --db ... 12
... delete --db ... 12 13      # remove for good (also the path for a deletion request)
```

A person asking to be removed can say which hardware they ran; the entry carries no other
identity, so `list` by hardware text and delete the matching ids.

## Read-only mode (kill switch)

```sh
sudo touch /var/lib/localsr-leaderboard/READONLY     # submissions answer 503, the board stays up
sudo rm    /var/lib/localsr-leaderboard/READONLY     # back to normal
```

`LOCALSR_LB_READONLY=1` in the unit's environment does the same.

## Limits

Body at most 16 KB (Caddy and the service), JSON only, 5 submissions per client and hour (in
memory, lost on restart, never written down), 300 accepted submissions per clock hour overall,
identical results are stored once for 7 days. Tune with `--per-client` and `--per-hour`.

## Tests

From the repository root: `.venv/bin/python -m pytest tests/test_localsr_leaderboard.py`.

# smart-timeout

Most network libraries ask for a timeout in seconds, and most code hard-codes a
guess. `smart-timeout` replaces that guess with a value learned from how long
your own calls really take.

It isn't tied to any network library, has no dependencies, and is thread-safe.
It needs Python 3.11 or later.

## Install

```sh
pip install git+https://github.com/OpenSourceMasters/smart-timeout
```

## Use

```python
import requests
from smart_timeout import SmartTimeout

smart = SmartTimeout(default=10, floor=0.5, ceiling=60)

with smart.call("api.example.com/search") as timeout:
    response = requests.get("https://api.example.com/search", timeout=timeout)
```

The first calls use `default`. After 20 successes, the timeout follows the
measured durations.

In async code, use the same plain `with`:

```python
with smart.call("api.example.com/search") as timeout:
    response = await client.get("https://api.example.com/search", timeout=timeout)
```

If a `with` block doesn't fit your code, use `smart.get(key)`,
`smart.record(key, seconds)` and `smart.record_timeout(key, timeout)`.

### Choosing keys

Use one key for each *kind* of call. A quick lookup and a large report on the
same server need different timeouts, so a key per host is often too coarse. A
key per full URL is usually too fine to collect enough samples.

### Remembering across restarts

```python
smart = SmartTimeout(path="/var/lib/my-app/timeouts.json")
```

The file is loaded at startup and saved at normal interpreter exit. Being
killed by a signal, including an unhandled `SIGTERM`, skips that save, so
long-running services may want to call `smart.save()` now and then. Keys unused
for a week are not loaded. Give each process its own file: if several share
one, the last to save wins.

The file contains your key names, so keep secrets out of keys.

## How it works

1. **Learn:** keep the last 200 successful durations for each key.
2. **Suggest:** take the 99th percentile and double it for safety.
3. **Back off:** double the timeout after a call times out, then shrink it back
   gradually as calls succeed. Calls that time out together count once.
4. **Limit:** always stay between `floor` and `ceiling`.

An error counts as a timeout if it is a `TimeoutError`, or if the call had used
up its timeout when it failed. That covers `requests`, `httpx` and `urllib`
with no setup. If a library gives up slightly early with its own exception
type, pass that type in `timeout_errors`. Other errors, such as a refused
connection, teach it nothing.

`examples/slow-server-demo.py` simulates a server that slows down tenfold and
then recovers, with 500 calls per phase:

| Phase | Typical duration | Timed out: smart | Timed out: fixed 1 s | Timed out: fixed 10 s | Smart timeout afterwards |
|---|---|---|---|---|---|
| Fast | 0.2 s | 0 | 0 | 0 | 0.75 s |
| Slow | 2 s | 2 | 494 | 0 | 7.29 s |
| Fast again | 0.2 s | 0 | 0 | 0 | 0.74 s |

The fixed 10 s never fails here, but takes over ten times longer than the smart
timeout to notice a dead server in the fast phases.

## Options

| Option | Default | Meaning |
|---|---|---|
| `default` | `10.0` | Timeout until enough samples are collected |
| `floor`, `ceiling` | `0.5`, `60.0` | Limits the timeout never crosses |
| `quantile` | `0.99` | Which of the recent durations to build on |
| `safety` | `2.0` | Multiplier on top of the quantile |
| `window` | `200` | Recent durations kept per key |
| `min_samples` | `20` | Successes needed before leaving `default` |
| `timeout_errors` | `(TimeoutError,)` | Exceptions that always count as a timeout |
| `path` | `None` | JSON file to remember durations in |
| `max_age` | 7 days | Saved keys unused for this many seconds are not loaded |
| `max_keys` | `1000` | Most recently updated keys to keep |

## Limits worth knowing

- **A timeout doesn't tell you whether the request was processed.** The reply
  may simply have been lost. Retry only operations that are safe to repeat, for
  example by sending an idempotency key.
- **Put one attempt in each `with` block.** Retries inside it would be measured
  as one long call.
- **Longer timeouts can add load to a struggling server.** Set `ceiling` to the
  longest you would ever want to wait, and limit retries.
- **Libraries define "timeout" differently.** In `requests`, for example, it
  limits connecting and each wait for data, not the whole download.

## Development

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install --upgrade pip
pip install -e . --group dev
ruff check . && mypy && pytest
```

## License

MIT

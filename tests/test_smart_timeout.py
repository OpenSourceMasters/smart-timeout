import asyncio
import json
import subprocess
import sys
import threading
import time

import pytest

from smart_timeout import SmartTimeout


def learned(seconds=0.4, **options):
    smart = SmartTimeout(**options)
    for _ in range(smart.min_samples):
        smart.record("k", seconds)
    return smart


def test_default_until_enough_samples():
    smart = SmartTimeout(default=10)
    for _ in range(19):
        smart.record("k", 1)
    assert smart.get("k") == 10
    smart.record("k", 1)
    assert smart.get("k") == 2


def test_uses_the_quantile():
    smart = SmartTimeout(window=100, quantile=0.9, safety=1, floor=0.001)
    for n in range(1, 101):
        smart.record("k", n / 100)
    assert smart.get("k") == 0.9


def test_floor_and_ceiling():
    assert learned(0.0).get("k") == 0.5
    assert learned(500).get("k") == 60


def test_keys_are_independent():
    assert learned(1).get("other") == 10


def test_timeout_doubles_then_recovers():
    smart = learned(1)
    smart.record_timeout("k", 2)
    assert smart.get("k") == 4
    for _ in range(10):
        smart.record("k", 1)
    assert smart.get("k") == 2


def test_backoff_works_from_the_floor():
    smart = learned(0.001)
    smart.record_timeout("k")
    assert smart.get("k") == 1.0


def test_backoff_does_not_grow_past_the_ceiling():
    smart = learned(1)
    for _ in range(1000):
        smart.record_timeout("k")
    assert smart.get("k") == 60
    assert smart.stats("k").backoff == 32


def test_simultaneous_timeouts_back_off_once():
    smart = learned(1)
    for _ in range(50):
        smart.record_timeout("k", 2)
    assert smart.get("k") == 4


def test_call_records_success():
    smart = SmartTimeout()
    with smart.call("k") as timeout:
        assert timeout == 10
        time.sleep(0.02)
    assert smart.stats("k").samples == 1
    assert smart._entries["k"].samples[0] >= 0.02


def test_call_backs_off_and_reraises():
    smart = SmartTimeout()
    with pytest.raises(TimeoutError), smart.call("k"):
        raise TimeoutError
    assert smart.get("k") == 20
    assert smart.stats("k").samples == 0


def test_fast_failure_teaches_nothing():
    smart = SmartTimeout()
    with pytest.raises(ConnectionRefusedError), smart.call("k"):
        raise ConnectionRefusedError
    assert smart.stats("k") == (10, 0, 1)


def test_unknown_error_after_the_timeout_counts_as_a_timeout():
    smart = SmartTimeout(default=0.02, floor=0.01)
    with pytest.raises(RuntimeError), smart.call("k") as timeout:
        time.sleep(timeout * 1.5)
        raise RuntimeError("library-specific timeout")
    assert smart.get("k") == 0.04


def test_works_in_async_code_and_ignores_cancellation():
    smart = SmartTimeout(default=0.02, floor=0.01)

    async def slow():
        with smart.call("k") as timeout:
            async with asyncio.timeout(timeout):
                await asyncio.sleep(5)

    async def cancelled():
        with smart.call("c"):
            await asyncio.sleep(5)

    async def main():
        with pytest.raises(TimeoutError):
            await slow()
        task = asyncio.create_task(cancelled())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert smart.get("k") == 0.04
    assert smart.stats("c") == (0.02, 0, 1)


def test_threads():
    smart = SmartTimeout(window=10_000)

    def work():
        for _ in range(500):
            with smart.call("k"):
                pass

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert smart.stats("k").samples == 4000


def test_max_keys_drops_the_least_recently_updated():
    smart = SmartTimeout(max_keys=2)
    for key in ("a", "b", "a", "c"):
        smart.record(key, 1)
    assert [smart.stats(key).samples for key in "abc"] == [2, 0, 1]


def test_reading_an_unknown_key_stores_nothing():
    smart = SmartTimeout()
    smart.get("k")
    smart.stats("k")
    assert not smart._entries


def test_forget():
    smart = learned(1)
    smart.record("other", 1)
    smart.forget("k")
    assert (smart.stats("k").samples, smart.stats("other").samples) == (0, 1)
    smart.forget()
    assert smart.stats("other").samples == 0


def test_save_and_load(tmp_path):
    path = tmp_path / "new-folder" / "timeouts.json"
    smart = learned(1, path=path)
    smart.save()
    assert SmartTimeout(path=path).get("k") == 2
    assert [item.name for item in path.parent.iterdir()] == ["timeouts.json"]


def test_saved_at_interpreter_exit(tmp_path):
    path = tmp_path / "timeouts.json"
    code = (
        "import sys; from smart_timeout import SmartTimeout\n"
        "smart = SmartTimeout(path=sys.argv[1]); smart.record('k', 1)"
    )
    subprocess.run([sys.executable, "-c", code, str(path)], check=True)
    assert SmartTimeout(path=path).stats("k").samples == 1


def test_old_keys_are_not_loaded(tmp_path):
    path = tmp_path / "timeouts.json"
    learned(1, path=path).save()
    data = json.loads(path.read_text())
    data["keys"]["k"]["updated"] -= 8 * 24 * 3600
    path.write_text(json.dumps(data))
    assert SmartTimeout(path=path).stats("k").samples == 0


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{",
        "[]",
        "null",
        '{"format": 99, "keys": {}}',
        '{"format": 1, "keys": []}',
        '{"format": 1, "keys": {"k": {"updated": 9e99, "samples": [NaN]}}}',
        '{"format": 1, "keys": {"k": {"updated": 9e99, "samples": [-1]}}}',
        '{"format": 1, "keys": {"k": {"updated": 9e99, "samples": null}}}',
    ],
)
def test_damaged_file_starts_fresh(tmp_path, caplog, content):
    path = tmp_path / "timeouts.json"
    path.write_text(content)
    assert SmartTimeout(path=path).get("k") == 10
    assert "Starting fresh" in caplog.text


def test_save_needs_a_path():
    with pytest.raises(ValueError):
        SmartTimeout().save()


@pytest.mark.parametrize(
    "options",
    [
        {"floor": 0},
        {"floor": 20},
        {"ceiling": 5},
        {"ceiling": float("inf")},
        {"default": float("nan")},
        {"quantile": 0},
        {"quantile": 99},
        {"safety": 0.5},
        {"min_samples": 0},
        {"window": 5},
        {"max_age": 0},
        {"max_keys": 0},
    ],
)
def test_bad_options(options):
    with pytest.raises(ValueError):
        SmartTimeout(**options)


def test_bad_records():
    smart = SmartTimeout()
    for value in (-1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            smart.record("k", value)
    with pytest.raises(TypeError):
        smart.record(("host", 443), 1)

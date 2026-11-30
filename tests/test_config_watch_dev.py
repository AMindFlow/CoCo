"""Exercise the native observer against a temporary configuration path."""

import asyncio

import pytest

from controller import config_watch


async def wait_for_change(changed):
    async with asyncio.timeout(5):
        await changed.wait()
    changed.clear()


def test_config_file_can_be_created_when_the_watch_starts_before_its_parent(tmp_path):
    source = tmp_path / "agent" / "resources" / "orchestrator.json"

    async def exercise():
        async with config_watch.watch_config(source) as changed:
            source.parent.mkdir(parents=True)
            source.write_text('{"version":1}')
            await wait_for_change(changed)
            assert source.read_text() == '{"version":1}'

    asyncio.run(exercise())


def test_atomic_replace_and_in_place_changes_notify_the_event_loop(tmp_path):
    source = tmp_path / "orchestrator.json"
    source.write_text('{"version":1}')
    replacement = tmp_path / "new.json"

    async def exercise():
        async with config_watch.watch_config(source) as changed:
            replacement.write_text('{"version":2}')
            replacement.replace(source)
            await wait_for_change(changed)
            assert source.read_text() == '{"version":2}'

        async with config_watch.watch_config(source) as changed:
            source.write_text('{"version":3}')
            await wait_for_change(changed)
            assert source.read_text() == '{"version":3}'

    asyncio.run(exercise())


def test_source_can_be_recreated_after_its_directory_is_replaced(tmp_path):
    directory = tmp_path / "resources"
    directory.mkdir()
    source = directory / "orchestrator.json"
    source.write_text("previous")

    async def exercise():
        async with config_watch.watch_config(source) as changed:
            directory.rename(tmp_path / "old-resources")
            directory.mkdir()
            await wait_for_change(changed)
            source.write_text("replacement")
            await wait_for_change(changed)
            assert source.read_text() == "replacement"

    asyncio.run(exercise())


def test_observer_stops_and_does_not_deliver_late_events(tmp_path, monkeypatch):
    observer = config_watch.Observer()
    monkeypatch.setattr(config_watch, "Observer", lambda: observer)
    source = tmp_path / "orchestrator.json"
    source.write_text("initial")

    async def exercise():
        loop = asyncio.get_running_loop()
        ready = loop.create_future()

        async def start_observer():
            async with config_watch.watch_config(source) as changed:
                ready.set_result((changed, tuple(observer.emitters)))
                await asyncio.Future()

        task = asyncio.create_task(start_observer())
        changed, emitters = await asyncio.wait_for(ready, timeout=5)
        assert observer.is_alive()
        assert emitters and all(emitter.is_alive() for emitter in emitters)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not observer.is_alive()
        assert all(not emitter.is_alive() for emitter in emitters)
        changed.clear()
        source.write_text("after stop")
        await asyncio.sleep(0)
        assert not changed.is_set()

    asyncio.run(exercise())

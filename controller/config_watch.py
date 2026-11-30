"""Wake the authority's normal config refresh when a filesystem event is relevant."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .observability import operation_log


_FILE_CHANGES = {"closed", "created", "deleted", "modified", "moved"}
_DIRECTORY_CHANGES = {"created", "deleted", "moved"}


@asynccontextmanager
async def watch_config(path):
    """Yield an asyncio Event and stop the native observer before leaving the context."""
    path = Path(path).expanduser()
    source = path.parent.resolve() / path.name
    loop = asyncio.get_running_loop()
    changed = asyncio.Event()
    observer = Observer()
    watches = {}
    running = True

    class ConfigEvents(FileSystemEventHandler):
        def on_any_event(self, event):
            if event.is_directory:
                if event.event_type not in _DIRECTORY_CHANGES:
                    return
                targets = source.parents
            else:
                if event.event_type not in _FILE_CHANGES:
                    return
                targets = (source,)
            if any(name and Path(name) in targets for name in (event.src_path, event.dest_path)):
                loop.call_soon_threadsafe(notify, event.is_directory)

    handler = ConfigEvents()

    def ensure_watches():
        # Follow the path toward a missing parent without recursively monitoring
        # the rest of the ancestor. Also watch for replacement of our own root.
        closest = next(parent for parent in source.parents if parent.is_dir())
        desired = {}
        for directory in (closest, closest.parent):
            stat = directory.stat()
            desired[directory] = (stat.st_dev, stat.st_ino)
        for directory, (identity, watch) in tuple(watches.items()):
            if desired.get(directory) != identity:
                observer.unschedule(watch)
                del watches[directory]
        for directory, identity in desired.items():
            if directory not in watches:
                watch = observer.schedule(handler, str(directory))
                watches[directory] = (identity, watch)

    def notify(directory_changed):
        if running:
            if directory_changed:
                try:
                    ensure_watches()
                except OSError:
                    # A second rename can invalidate the directory before it is
                    # rearmed. The authority still performs its polling refresh.
                    operation_log("resources.watch.rearm_failed",
                                  {"project_id": "authority", "task_id": None, "operation_id": "resources.watch"})
            changed.set()

    def shutdown():
        observer.stop()
        if observer.ident is not None:
            observer.join()

    try:
        ensure_watches()
        observer.start()
        # Native observers can coalesce changes while their event stream starts.
        # Request an initial authoritative read; the daemon also keeps polling.
        changed.set()
        yield changed
    finally:
        running = False
        await asyncio.to_thread(shutdown)

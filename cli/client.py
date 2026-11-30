"""Authenticated IPC client; never opens SQLite."""
import asyncio
import json
import os
from pathlib import Path

from controller.daemon import default_home, MAX_FRAME
from controller.errors import DeliveryError


def connection_token(home):
    if os.environ.get("COCO_TOKEN"):
        return os.environ["COCO_TOKEN"]
    bindings = json.loads((Path(home) / "connections.json").read_text())
    return next(token for token, actor in bindings.items() if actor["role"] == "operator")


async def request(command, payload, *, home=None, token=None):
    home = Path(home or default_home())
    reader, writer = await asyncio.open_unix_connection(str(home / "delivery.sock"), limit=MAX_FRAME)
    try:
        writer.write(json.dumps({"token": token or connection_token(home), "command": command, "payload": payload}).encode() + b"\n")
        await writer.drain()
        response = json.loads(await reader.readline())
        if not response["ok"]:
            error = response["error"]
            fields = {key: error[key] for key in ("project_id", "task_id", "operation_id") if key in error}
            raise DeliveryError(error["code"], error["message"], details=fields)
        return response["data"]
    finally:
        writer.close()
        await writer.wait_closed()

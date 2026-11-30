"""Secrets split across reads must never land in the Runner spool."""

import asyncio

from controller.runner import drain


def test_runner_log_redacts_split_stream_credentials_and_clips_overlong_lines(tmp_path):
    secret = b"temporary-worker-credential"
    path = tmp_path / "stdout.log"

    async def feed():
        reader = asyncio.StreamReader(limit=95)
        writing = asyncio.create_task(drain(reader, path, limit=200, sensitive=(secret,)))
        for chunk in (b"before " + secret[:12], secret[12:] + b" after\napi_",
                      b'key="value with spaces" next\nurl=https://user:pass@host/path ',
                      b"neighbor\n" + b"x" * 126, b"api_key=too-long-value\nfinal\n"):
            reader.feed_data(chunk)
            await asyncio.sleep(0)
        reader.feed_eof()
        await writing

    asyncio.run(feed())
    assert path.read_bytes() == (b"before [REDACTED] after\napi_key=\"[REDACTED]\" next\n"
                                 b"url=https://[REDACTED]@host/path neighbor\n[oversized log line omitted]\nfinal\n")

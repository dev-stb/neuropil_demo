#!/usr/bin/env python3
"""Minimal npchat WebSocket client.

    python3 examples/ws_client.py ws://127.0.0.1:8000/ws/general alice

Sends a line per stdin line; prints received messages.
"""
import asyncio
import json
import sys

import websockets


async def main(url: str, sender: str) -> None:
    async with websockets.connect(url + f"?sender={sender}") as ws:
        async def reader():
            async for raw in ws:
                frame = json.loads(raw)
                if frame.get("type") == "message":
                    print(f"[{frame['room']}] {frame['sender']}: {frame['text']}")
                elif frame.get("type") == "history":
                    m = frame["message"]
                    print(f"(history) {m['sender']}: {m['text']}")

        async def writer():
            loop = asyncio.get_running_loop()
            while True:
                line = await loop.run_in_executor(None, sys.stdin.readline)
                if not line:
                    break
                text = line.rstrip("\n")
                if text:
                    await ws.send(json.dumps({"sender": sender, "text": text}))

        await asyncio.gather(reader(), writer())


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else "ws://127.0.0.1:8000/ws/general"
    sender = sys.argv[2] if len(sys.argv) > 2 else "anonymous"
    asyncio.run(main(url, sender))

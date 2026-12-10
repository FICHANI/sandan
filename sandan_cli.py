#!/usr/bin/env python3
"""sandan terminal — interactive WS REPL."""
import asyncio, json, threading, websockets

HOST, PORT = "127.0.0.1", 8000
PRINT_LOCK = threading.Lock()

def out(s=""):
    with PRINT_LOCK:
        print(s, flush=True)

async def main():
    token = open("data/token").read().strip()
    uri = f"ws://{HOST}:{PORT}/ws/term"

    async with websockets.connect(
        uri,
        additional_headers={
            "Authorization": f"Bearer {token}",
            "Origin": f"http://{HOST}:{PORT}",
        },
        ping_interval=None,     # server is single-threaded on receive; disable
        close_timeout=5,
    ) as ws:
        out(f"connected to {uri}")
        out("type 'help' for commands, 'quit' to exit\n")

        printing = False

        async def reader():
            try:
                async for raw in ws:
                    if not printing:
                        continue          # swallow history replay
                    try:
                        m = json.loads(raw)
                    except Exception:
                        out(raw); continue
                    kind = m.get("kind", "?")
                    plain = (m.get("plain") or "").rstrip()
                    if not plain:
                        plain = (m.get("html") or "")[:200]
                    lines = plain.splitlines() if plain else []
                    if not lines:
                        continue
                    out(f"  [{kind}] {lines[0]}")
                    for line in lines[1:]:
                        out(f"         {line}")
            except websockets.ConnectionClosed:
                out("\n[ws closed]")


        reader_task = asyncio.create_task(reader())
        loop = asyncio.get_running_loop()

        while True:
            try:
                line = await loop.run_in_executor(None, lambda: input("sandan> "))
            except (EOFError, KeyboardInterrupt):
                break
            line = line.strip()
            if not line:
                continue
            if line in ("quit", "exit"):
                break

            printing = True
            await ws.send(json.dumps({"type": "command", "text": line}))
            await asyncio.sleep(0.3)     # give the stream a moment to land

        reader_task.cancel()

try:
    asyncio.run(main())
except KeyboardInterrupt:
    print()
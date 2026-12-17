"""FastAPI entry point: REST controls + a WebSocket that streams the floor to the UI.

Run:  uvicorn main:app --reload --port 8000
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))
load_dotenv()  # also allow a .env in the folder you run from

from fastapi import FastAPI, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from database import Database  # noqa: E402
from orchestrator import Orchestrator  # noqa: E402


class Broadcaster:
    """Keeps every connected browser in sync."""

    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.lock = asyncio.Lock()

    async def add(self, ws: WebSocket) -> None:
        async with self.lock:
            self.clients.add(ws)

    async def remove(self, ws: WebSocket) -> None:
        async with self.lock:
            self.clients.discard(ws)

    async def send(self, msg: dict[str, Any]) -> None:
        if not self.clients:
            return
        data = json.dumps(msg, default=str)
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_text(data)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            await self.remove(ws)


broadcaster = Broadcaster()
db = Database(Path(__file__).with_name("trading_floor.db"))
floor: Orchestrator | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global floor
    await db.connect()
    floor = Orchestrator(db, broadcaster.send)
    await floor.start()
    yield
    await floor.stop()
    await db.close()


app = FastAPI(title="Pixel Trading Floor", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _floor() -> Orchestrator:
    assert floor is not None, "floor not started"
    return floor


# ---------------------------------------------------------------- REST
@app.get("/api/health")
async def health() -> dict[str, Any]:
    f = _floor()
    return {"ok": True, "ai_enabled": f.desks["news"].ai_enabled, "price_source": f.prices.source, "paused": f.paused}


@app.get("/api/state")
async def state() -> dict[str, Any]:
    return await _floor().snapshot()


@app.post("/api/shock")
async def shock() -> dict[str, bool]:
    asyncio.create_task(_floor().simulate_shock())
    return {"ok": True}


@app.post("/api/brief")
async def brief() -> dict[str, bool]:
    asyncio.create_task(_floor().generate_brief("manual"))
    return {"ok": True}


@app.post("/api/pause")
async def pause() -> dict[str, bool]:
    await _floor().set_paused(True)
    return {"paused": True}


@app.post("/api/resume")
async def resume() -> dict[str, bool]:
    await _floor().set_paused(False)
    return {"paused": False}


@app.get("/api/briefs/latest")
async def latest_brief() -> dict[str, Any]:
    return {"brief": await db.latest_brief()}


# ---------------------------------------------------------------- WebSocket
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    await ws.send_text(json.dumps(await _floor().snapshot(), default=str))
    await broadcaster.add(ws)
    try:
        while True:
            raw = await ws.receive_text()
            try:
                action = json.loads(raw).get("action")
            except (ValueError, AttributeError):
                continue
            f = _floor()
            if action == "shock":
                asyncio.create_task(f.simulate_shock())
            elif action == "brief":
                asyncio.create_task(f.generate_brief("manual"))
            elif action == "pause":
                await f.set_paused(True)
            elif action == "resume":
                await f.set_paused(False)
            elif action == "ping":
                await ws.send_text('{"type":"pong"}')
    except WebSocketDisconnect:
        pass
    finally:
        await broadcaster.remove(ws)


# ---------------------------------------------------------------- built frontend (optional, one-server mode)
DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if DIST.exists():
    app.mount("/", StaticFiles(directory=DIST, html=True), name="frontend")

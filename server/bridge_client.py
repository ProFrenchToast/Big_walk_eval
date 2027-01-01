"""TCP client for the BigWalk.EvalBridge mod.

Wire format: one JSON object per line, UTF-8, on 127.0.0.1:47800.
  request:  {"id": 7, "cmd": "get_state", "args": {...}}
  response: {"id": 7, "ok": true, "result": {...}}
            {"id": 7, "ok": false, "error": "message"}
Slots are 1-based, as in the harness. The mod maps them to the practice
mod's slot index (slot 1 = key "1" = practice index 0).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import itertools
import json
from typing import Any

from PIL import Image
from pydantic import BaseModel, Field

from big_walk_eval.protocol import GameEvent, Hand, Vec3


class BridgeError(RuntimeError):
    pass


def scale_png(png: bytes, width: int, height: int) -> bytes:
    image = Image.open(io.BytesIO(png)).convert("RGB").resize((width, height), Image.LANCZOS)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


class BridgeHeld(BaseModel):
    hand: Hand
    item_id: str
    item_type: str
    is_reward: bool | None = None


class BridgeBody(BaseModel):
    slot: int
    position: Vec3
    yaw_deg: float
    pitch_deg: float = 0.0
    held: list[BridgeHeld] = Field(default_factory=list)
    pose: dict[str, Any] = Field(default_factory=dict)


class BridgeState(BaseModel):
    paused: bool
    active_slot: int
    time_s: float | None = None
    camera_vfov_deg: float | None = None
    bodies: list[BridgeBody]


class BridgeHello(BaseModel):
    game_version: str | None = None
    bridge_version: str | None = None
    practice_version: str | None = None


class BridgeClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 47800, timeout_s: float = 30.0):
        self.host = host
        self.port = port
        self.timeout_s = timeout_s
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._ids = itertools.count(1)
        self._lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def connect(self) -> None:
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port, limit=64 * 1024 * 1024),
            self.timeout_s,
        )

    async def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
            with contextlib.suppress(ConnectionError):
                await self._writer.wait_closed()
        self._reader = self._writer = None

    async def call(self, cmd: str, **args: Any) -> dict[str, Any]:
        async with self._lock:
            if not self.connected:
                await self.connect()
            assert self._reader is not None and self._writer is not None
            request_id = next(self._ids)
            line = json.dumps({"id": request_id, "cmd": cmd, "args": args}) + "\n"
            try:
                self._writer.write(line.encode())
                await self._writer.drain()
                raw = await asyncio.wait_for(self._reader.readline(), self.timeout_s)
            except (ConnectionError, TimeoutError) as e:
                await self.close()
                raise BridgeError(f"bridge {cmd}: {e!r}") from e
            if not raw:
                await self.close()
                raise BridgeError(f"bridge closed the connection during {cmd}")
            response = json.loads(raw)
            if response.get("id") != request_id:
                await self.close()
                raise BridgeError(f"bridge answered id {response.get('id')}, expected {request_id}")
            if not response.get("ok"):
                raise BridgeError(f"bridge {cmd}: {response.get('error', 'unknown error')}")
            return response.get("result") or {}

    # ------------------------------------------------------------- commands

    async def hello(self) -> BridgeHello:
        return BridgeHello.model_validate(await self.call("hello"))

    async def pause(self) -> float | None:
        return (await self.call("pause")).get("time_s")

    async def resume(self) -> float | None:
        return (await self.call("resume")).get("time_s")

    async def get_state(self) -> BridgeState:
        return BridgeState.model_validate(await self.call("get_state"))

    async def switch_slot(self, slot: int) -> None:
        await self.call("switch_slot", slot=slot)

    async def spawn_bodies(self, n: int) -> int:
        return int((await self.call("spawn_bodies", n=n)).get("count", n))

    async def teleport(self, slot: int, position: Vec3, yaw_deg: float) -> None:
        await self.call("teleport", slot=slot, position=list(position), yaw_deg=yaw_deg)

    async def align_bodies(self) -> list[dict[str, Any]]:
        """Turn each body to face where its camera faces. Returns the yaw folded per slot."""
        return (await self.call("align_bodies")).get("folded", [])

    async def place_prop(
        self, item_type: str, position: Vec3, near: Vec3 | None = None, home: bool = False
    ) -> str:
        args: dict[str, Any] = {"item_type": item_type, "position": list(position)}
        if near is not None:
            args["near"] = list(near)
        if home:
            args["home"] = True
        return str((await self.call("place_prop", **args)).get("item_id", ""))

    async def screenshot(self, width: int, height: int) -> bytes:
        """The screen as PNG, scaled to width x height if the game window has another size."""
        result = await self.call("screenshot", width=width, height=height)
        png = base64.b64decode(result["png_base64"])
        if (result.get("width"), result.get("height")) in ((width, height), (None, None)):
            return png
        return scale_png(png, width, height)

    async def release_switches(self, slots: list[int] | None = None) -> list[dict[str, Any]]:
        """Make bodies (default: all) let go of held world switches. Returns the released ones."""
        args: dict[str, Any] = {} if slots is None else {"slots": slots}
        return list((await self.call("release_switches", **args)).get("released", []))

    async def hold_arms(self, slot: int, left: bool, right: bool) -> None:
        """Set which arms of an idle body point. They stay so until that body is active again."""
        await self.call("hold_arms", slot=slot, left=left, right=right)

    async def lower_arms(self) -> list[int]:
        """Lower the raised and pointing arms of every body. Returns the slots that had one up."""
        return list((await self.call("lower_arms")).get("lowered", []))

    async def return_blindfolds(self) -> list[dict[str, Any]]:
        """Take every blindfold (golden head) off its wearer and put it back on its stand."""
        return list((await self.call("return_blindfolds")).get("returned", []))

    async def reset_turnstiles(self) -> list[dict[str, Any]]:
        """Put every turnstile lock back to its start state. Returns the changed ones."""
        return list((await self.call("reset_turnstiles")).get("restored", []))

    async def set_time(self, hours: float | None) -> dict[str, Any]:
        """Lock the time of day at `hours` (0 to 24), or let the game clock run again (None)."""
        return await self.call("set_time", hours=hours)

    async def clear_chat(self) -> None:
        """Remove every text chat message from the heads and the HUD."""
        await self.call("clear_chat")

    async def chat_input(self) -> tuple[bool, str]:
        """Whether the local player's chat box is open, and its unsent text."""
        r = await self.call("chat_input")
        return bool(r["open"]), str(r["text"])

    async def load_snapshot(self, name: str) -> None:
        await self.call("load_snapshot", name=name)

    async def events(self) -> list[GameEvent]:
        result = await self.call("events")
        return [GameEvent.model_validate(e) for e in result.get("events", [])]

    async def look(self, dyaw_deg: float, dpitch_deg: float) -> None:
        await self.call("look", dyaw_deg=dyaw_deg, dpitch_deg=dpitch_deg)

    async def overview_shot(
        self, position: Vec3 | None, look_at: Vec3 | None, width: int, height: int
    ) -> bytes | None:
        result = await self.call(
            "overview_shot",
            position=list(position) if position else None,
            look_at=list(look_at) if look_at else None,
            width=width,
            height=height,
        )
        data = result.get("png_base64")
        return base64.b64decode(data) if data else None

    async def capture_start(
        self, directory: str, fps: int, width: int, height: int, slots: list[int]
    ) -> None:
        await self.call(
            "capture_start", directory=directory, fps=fps, width=width, height=height, slots=slots
        )

    async def capture_stop(self) -> dict[str, Any]:
        """Returns `frames` (frames written per slot) and `start_time_s` (game time)."""
        return await self.call("capture_stop")

    async def input(self, slot: int, event: dict[str, Any]) -> None:
        await self.call("input", slot=slot, **event)

"""The real game as a `GameClient`: the bridge mod for state, an input backend for input.

One `act` runs as: switch slot -> focus -> resume -> play the timeline -> pause -> capture.
Not safe for concurrent calls. The app runs one call at a time.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from big_walk_eval.look import vfov_to_hfov
from big_walk_eval.protocol import (
    Action,
    ActResult,
    BodyState,
    CaptureInfo,
    CaptureRequest,
    GameState,
    HealthResponse,
    HeldItem,
    HoldKeyAction,
    KeyAction,
    LookAction,
    ResetRequest,
    Vec3,
)
from big_walk_eval.timeline import build_timeline
from server.bridge_client import BridgeClient, BridgeError
from server.config import ServerConfig
from server.host_walk import host_walk
from server.input.backend import InputBackend
from server.input.player import TimelinePlayer

log = logging.getLogger(__name__)


class BridgeGame:
    def __init__(
        self,
        bridge: BridgeClient,
        input: InputBackend,
        config: ServerConfig,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.bridge = bridge
        self.input = input
        self.config = config
        self.clock = clock
        self.sleep = sleep
        self.player = TimelinePlayer(
            input,
            counts_per_degree=config.counts_per_degree,
            invert_y=config.invert_mouse_y,
            look_step_ms=config.look_step_ms,
            look_fn=bridge.look if config.look_mode == "bridge" else None,
            clock=clock,
            sleep=sleep,
        )
        self.names: dict[int, str] = {}
        self.held: dict[int, set[str]] = {}
        self.active: int | None = None
        self._capture: tuple[CaptureRequest, Path, list[int]] | None = None
        self._reward_type = ""
        self._crossing_timed_out: set[int] = set()
        self._blocked = set(config.blocked_keys)

    async def health(self) -> HealthResponse:
        try:
            hello = await self.bridge.hello()
        except (BridgeError, OSError):
            return HealthResponse(ok=False, backend="bridge", bridge_connected=False)
        mods = {"bridge": hello.bridge_version, "practice": hello.practice_version}
        return HealthResponse(
            ok=True,
            backend=f"bridge+{self.config.input_backend}",
            game_version=hello.game_version,
            bridge_connected=True,
            mods={k: v for k, v in mods.items() if v},
        )

    async def reset(self, request: ResetRequest) -> GameState:
        await self.stop_capture()
        if self.config.auto_host:
            await host_walk(self.bridge, self.config.save_name, self.config.player_count)
        await self._release_everything()
        await self.bridge.pause()
        if request.snapshot:
            # NEEDS GAME: the mod's load_snapshot is TODO(dump).
            await self.bridge.load_snapshot(request.snapshot)
        await self.bridge.spawn_bodies(len(request.bodies))
        # A world switch that an inactive body holds down stays held, and the OS
        # button release above does not reach it (tested: the cave telescope button).
        await self.bridge.release_switches()
        # An arm that the game locked in the air would stay up in the next episode.
        await self.bridge.lower_arms()
        # A crossing of a one-way turnstile closes it and opens the other one for good.
        await self.bridge.reset_turnstiles()
        # Messages from the last episode would still show over the heads.
        await self.bridge.clear_chat()
        # The game clock never resets, so long sessions would reach night.
        await self.bridge.set_time(self.config.time_of_day_hours)
        self.names = {b.slot: b.name for b in request.bodies}
        self.held = {b.slot: set() for b in request.bodies}
        self._reward_type = request.reward_item_type
        self.active = None
        self._crossing_timed_out = set()
        await self._drop_held()
        # A worn golden head is not a held item, so the drop above leaves it on.
        await self.bridge.return_blindfolds()
        await self._stand_up()
        for placement in request.props:
            await self.bridge.place_prop(
                placement.item_type, placement.position, placement.near, placement.home
            )
        # A teleport sticks only if the body is the local one and the game then runs
        # for a moment. Otherwise the next switch puts the body back where the network
        # last saw it (measured in the game: 0.3 s is not enough, 1.5 s is).
        # Teleport sets the yaw but keeps the camera pitch, so level the view as well.
        for body in request.bodies:
            await self._switch(body.slot)
            await self.bridge.teleport(body.slot, body.position, body.yaw_deg)
            await self.input.focus()
            await self.bridge.resume()
            try:
                await self.sleep(self.config.teleport_settle_s)
                await self._look_to(body.slot, body.yaw_deg, 0.0)
            finally:
                await self.bridge.pause()
        # Walking follows the body, and a look leaves part of the turn in the camera
        # only. Without this, W can walk sideways (see bridge/README.md, "Body yaw").
        await self.bridge.align_bodies()
        await self._switch(request.bodies[0].slot)
        await self.bridge.events()
        state = await self.state()
        for body in state.bodies:
            if body.pose.get("blindfold"):
                raise RuntimeError(f"{body.name} still wears {body.pose['blindfold']} after reset")
        return state

    async def switch(self, slot: int) -> None:
        await self._switch(slot)

    async def screenshot(self) -> bytes:
        return await self.bridge.screenshot(
            self.config.screenshot_width, self.config.screenshot_height
        )

    async def act(self, slot: int, actions: list[Action], budget_ms: int) -> ActResult:
        for action in actions:
            if isinstance(action, KeyAction | HoldKeyAction):
                bad = self._blocked.intersection(action.keys)
                if bad:
                    raise ValueError(f"blocked key {sorted(bad)[0]!r}")
        await self._switch(slot)
        timeline = build_timeline(actions, budget_ms, self.held[slot])
        await self.input.focus()
        wall0 = self.clock()
        t0 = await self.bridge.resume()
        try:
            await self.player.play(timeline)
        except BaseException:
            await self.input.release_all()
            self.held[slot] = set()
            raise
        finally:
            t1 = await self.bridge.pause()
            wall1 = self.clock()
        crossing_ms = await self._finish_crossing(slot)
        await self.bridge.align_bodies()
        self.held[slot] = set(timeline.held_buttons)
        if t0 is not None and t1 is not None:
            game_ms = round((t1 - t0) * 1000)
        else:
            game_ms = round((wall1 - wall0) * 1000)
        return ActResult(
            screenshot_png=await self.screenshot(),
            game_ms=game_ms + crossing_ms,
            truncated=timeline.truncated,
            events=await self.bridge.events(),
        )

    async def state(self) -> GameState:
        raw = await self.bridge.get_state()
        events = await self.bridge.events()
        bodies = [
            BodyState(
                slot=b.slot,
                name=self.names.get(b.slot, f"slot {b.slot}"),
                position=b.position,
                yaw_deg=b.yaw_deg,
                pitch_deg=b.pitch_deg,
                pose=b.pose,
                held=[
                    HeldItem(
                        hand=h.hand,
                        item_id=h.item_id,
                        item_type=h.item_type,
                        # The bridge marks gourds. A puzzle can name another reward type.
                        is_reward=bool(h.is_reward)
                        or (bool(self._reward_type) and h.item_type == self._reward_type),
                    )
                    for h in b.held
                ],
            )
            for b in raw.bodies
            if not self.names or b.slot in self.names
        ]
        return GameState(
            paused=raw.paused,
            active_slot=raw.active_slot,
            bodies=bodies,
            events=events,
            game_ms=round(raw.time_s * 1000) if raw.time_s is not None else 0,
            camera_hfov_deg=vfov_to_hfov(raw.camera_vfov_deg) if raw.camera_vfov_deg else None,
        )

    async def overview_shot(
        self, position: Vec3 | None = None, look_at: Vec3 | None = None
    ) -> bytes | None:
        return await self.bridge.overview_shot(
            position, look_at, self.config.screenshot_width, self.config.screenshot_height
        )

    async def start_capture(self, request: CaptureRequest) -> None:
        await self.stop_capture()
        slots = request.slots or sorted(self.names)
        for slot in slots:
            if slot not in self.names:
                raise ValueError(f"no body in slot {slot}")
        directory = Path(self.config.capture_dir).resolve() / request.episode_id
        directory.mkdir(parents=True, exist_ok=True)
        # The mod renders one camera per body and pipes frames to ffmpeg.
        await self.bridge.capture_start(
            str(directory), request.fps, request.width, request.height, slots
        )
        self._capture = (request, directory, slots)

    async def stop_capture(self) -> CaptureInfo | None:
        if self._capture is None:
            return None
        request, directory, slots = self._capture
        self._capture = None
        result = await self.bridge.capture_stop()
        info = CaptureInfo(
            episode_id=request.episode_id,
            directory=str(directory),
            fps=request.fps,
            width=request.width,
            height=request.height,
            slots={slot: self.names[slot] for slot in slots},
            frames=int(result.get("frames", 0)),
            start_game_ms=round(float(result.get("start_time_s") or 0.0) * 1000),
        )
        (directory / "capture.json").write_text(info.model_dump_json(indent=2))
        return info

    async def close(self) -> None:
        await self.stop_capture()
        await self._release_everything()
        await self.bridge.close()

    # ---------------------------------------------------------------- switching

    async def _switch(self, slot: int) -> None:
        if slot not in self.names:
            raise ValueError(f"no body in slot {slot}")
        if slot == self.active:
            return
        previous = self.active
        pointing = (False, False)
        if previous is not None:
            await self._close_chat()
            await self._finish_crossing(previous)
            pointing = await self._pointing_arms(previous)
        if not self.input.per_body:
            # Backend A: OS input reaches only the active body. Release the old
            # body's buttons before the swap and press the new body's buttons
            # after it. Carried props and held world switches stay with the old
            # body (both tested; see bridge/README.md).
            await self.input.release_all()
        await self._switch_slot(slot)
        await self.input.select_slot(slot)
        if not self.input.per_body:
            for button in sorted(self.held.get(slot, ())):
                await self.input.button_down(button)
        self.active = slot
        # The chat HUD adds the screen-edge blips for the new body a few frames after the
        # switch. Frames still run while the game is paused, so this uses no game time.
        await self.sleep(self.config.switch_settle_s)
        # The button release above also lowers a pointing arm. Raise it again after the
        # settle time, so that the old body's own "arm down" cannot arrive later.
        if previous is not None and any(pointing):
            await self.bridge.hold_arms(previous, *pointing)

    async def _pointing_arms(self, slot: int) -> tuple[bool, bool]:
        """Which arms (left, right) the active body points with a mouse button it keeps held."""
        if self.input.per_body or not self.held.get(slot):
            return False, False
        raw = await self.bridge.get_state()
        pose = next((b.pose for b in raw.bodies if b.slot == slot), {})
        return bool(pose.get("left_arm_pointing")), bool(pose.get("right_arm_pointing"))

    async def _finish_crossing(self, slot: int) -> int:
        """Let the active body get through a turnstile. Returns the game time used, in ms.

        The game lets a body out of a turnstile only while it is the local body. A switch
        during the crossing leaves it stuck inside. Call this while the game is paused.
        """
        if not await self._in_turnstile(slot):
            self._crossing_timed_out.discard(slot)
            return 0
        if slot in self._crossing_timed_out:
            return 0
        start = self.clock()
        await self.bridge.resume()
        try:
            while await self._in_turnstile(slot):
                if self.clock() - start >= self.config.turnstile_timeout_s:
                    # Something else holds the body, so do not wait again on every turn.
                    self._crossing_timed_out.add(slot)
                    log.warning("slot %d did not leave its turnstile in time", slot)
                    break
                await self.sleep(0.1)
            else:
                await self.sleep(self.config.turnstile_settle_s)
        finally:
            await self.bridge.pause()
        return round((self.clock() - start) * 1000)

    async def _in_turnstile(self, slot: int) -> bool:
        raw = await self.bridge.get_state()
        return any(b.slot == slot and b.pose.get("in_turnstile") for b in raw.bodies)

    async def _close_chat(self) -> None:
        """Send what the active body left in its open chat box, or close the empty box.

        The chat box is one field for the local player, and the open state also lives in
        the body's texter. A body that leaves it open hands the box and its text to the
        next body, and the old body takes the next body's Enter (seen in an agent run,
        2026-10-03). Enter here acts as the agent would have: it sends the draft.
        """
        is_open, _ = await self.bridge.chat_input()
        if not is_open:
            return
        await self.input.focus()
        await self.input.key_down("enter")
        await self.sleep(0.05)
        await self.input.key_up("enter")
        deadline = self.clock() + 1.0
        while (await self.bridge.chat_input())[0] and self.clock() < deadline:
            await self.sleep(0.05)

    async def _switch_slot(self, slot: int) -> None:
        if not self.config.switch_via_keys:
            await self.bridge.switch_slot(slot)
            return
        # Fallback: press the practice mod's slot key (1-9, 0 for slot 10).
        key = str(slot % 10)
        await self.input.focus()
        await self.input.key_down(key)
        await self.sleep(0.05)
        await self.input.key_up(key)
        deadline = self.clock() + self.config.switch_timeout_s
        while (await self.bridge.get_state()).active_slot != slot:
            if self.clock() > deadline:
                raise TimeoutError(f"the game did not switch to slot {slot}")
            await self.sleep(0.05)

    async def _stand_up(self) -> None:
        """Stand up every harness body that sits. A sitting body cannot walk, and a teleport
        keeps it sitting, so it would sit through every later episode."""
        raw = await self.bridge.get_state()
        for body in raw.bodies:
            if body.slot not in self.names or not body.pose.get("sitting"):
                continue
            await self._switch(body.slot)
            await self.input.focus()
            await self.bridge.resume()
            try:
                await self.input.key_down(self.config.sit_key)
                await self.sleep(0.05)
                await self.input.key_up(self.config.sit_key)
                await self.sleep(0.5)
            finally:
                await self.bridge.pause()

    async def _drop_held(self) -> None:
        """Make every harness body drop what it holds, with the drop button, while the game runs."""
        raw = await self.bridge.get_state()
        for body in raw.bodies:
            if body.slot not in self.names or not body.held:
                continue
            await self._switch(body.slot)
            await self.input.focus()
            await self.bridge.resume()
            try:
                await self.input.button_down(self.config.drop_button)
                await self.sleep(0.1)
                await self.input.button_up(self.config.drop_button)
                await self.sleep(0.5)
            finally:
                await self.bridge.pause()

    async def _look_to(self, slot: int, yaw_deg: float, pitch_deg: float) -> None:
        """Turn the active body's view to an absolute yaw and pitch. The game must be running."""
        raw = await self.bridge.get_state()
        body = next(b for b in raw.bodies if b.slot == slot)
        dyaw = (yaw_deg - body.yaw_deg + 180.0) % 360.0 - 180.0
        dpitch = pitch_deg - body.pitch_deg
        if abs(dyaw) < 0.5 and abs(dpitch) < 0.5:
            return
        look = LookAction(dyaw_deg=dyaw, dpitch_deg=dpitch)
        await self.player.play(build_timeline([look], 10_000, set()))

    async def _release_everything(self) -> None:
        await self.input.release_all()
        if self.input.per_body:
            for slot, buttons in self.held.items():
                await self.input.select_slot(slot)
                for button in sorted(buttons):
                    await self.input.button_up(button)
        self.held = {slot: set() for slot in self.held}


def make_bridge_game(config: ServerConfig) -> BridgeGame:
    bridge = BridgeClient(config.bridge_host, config.bridge_port, config.bridge_timeout_s)
    if config.input_backend == "bridge":
        from server.input.bridge_input import BridgeInputBackend

        backend: InputBackend = BridgeInputBackend(bridge)
    else:
        from server.input.sendinput import SendInputBackend

        backend = SendInputBackend(config.window_title)
    return BridgeGame(bridge, backend, config)

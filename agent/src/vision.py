"""Room-scoped camera subscription, inference workers, and overlays for the web client."""

import asyncio
import base64
import io
import itertools
import json
import logging
import math
import sqlite3
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone

import aiohttp
from livekit import rtc
from livekit.agents import APIError, APIStatusError, APITimeoutError
from PIL import Image

from caption_memory import CaptionMemory
from live_tv import FEEDS, LiveTV
from vlm import (
    DEFAULT_FPS,
    MODELS,
    FrameResult,
    GatewayError,
    Model,
    ModelRate,
    embed_text,
    open_model,
    predict,
)

logger = logging.getLogger("agent.vision")
TOPIC = "vision.overlay"
FRAME_TOPIC = "vision.frame"
MODELS_ATTRIBUTE = "vision.models"
CONFIGURE_RPC = "vision.configure"
EMBED_RPC = "vision.embedText"
CAMERA = rtc.TrackSource.SOURCE_CAMERA
TRACK_EVENTS = (
    "participant_connected",
    "participant_disconnected",
    "track_published",
    "track_subscribed",
    "track_unsubscribed",
    "track_unpublished",
    "track_muted",
    "track_unmuted",
)


def jpeg(event: rtc.VideoFrameEvent) -> bytes:
    frame = event.frame
    if frame.type != rtc.VideoBufferType.RGB24:
        frame = frame.convert(rtc.VideoBufferType.RGB24)
    image = Image.frombytes("RGB", (frame.width, frame.height), frame.data)
    image.thumbnail((960, 960))
    # RTC rotation describes the clockwise correction for display.
    if event.rotation:
        image = image.rotate(-90 * event.rotation, expand=True)
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=78)
    return out.getvalue()


@dataclass(frozen=True)
class Sample:
    track: rtc.VideoTrack
    frame_id: int
    observed_at: str
    image: str


@dataclass
class ModelRun:
    prompt: str
    rate: ModelRate
    busy: bool = False
    sampled_at: float = -math.inf
    last_decision: dict | None = None
    state: str = "starting"
    error: str = ""
    frames: asyncio.Queue[Sample] = field(
        default_factory=lambda: asyncio.Queue(maxsize=1)
    )
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None


class CameraVision:
    def __init__(self, room: rtc.Room, *, publisher: str = ""):
        self.memory = CaptionMemory()
        self.room = room
        self.caller = publisher
        self.broadcast = bool(publisher)
        self.on_video_changed: Callable[[bool], None] | None = None
        self.track: rtc.VideoTrack | None = None
        self.tv = (
            LiveTV(room.local_participant, self.set_video) if self.broadcast else None
        )
        self.models: dict[Model, ModelRun] = {}
        self.capture: asyncio.Task | None = None
        self.tasks: set[asyncio.Task] = set()
        self.sequence = itertools.count(1)
        self.status_lock = asyncio.Lock()
        self.has_embeddings = False
        self.search_lock = asyncio.Lock()

    def start(self) -> None:
        if self.tv:
            self.spawn(self.tv.run())
        else:
            for name in TRACK_EVENTS:
                self.room.on(name, self.refresh_camera)
        self.room.on("disconnected", self.clear_camera)
        self.room.on("reconnected", self.resync_camera)
        self.room.local_participant.register_rpc_method(EMBED_RPC, self.embed_query)
        self.room.local_participant.register_rpc_method(
            CONFIGURE_RPC, self.configure_from_ui
        )
        self.resync_camera()

    def set_video(self, track: rtc.VideoTrack | None) -> None:
        self.clear_camera()
        self.track = track
        if track is not None and self.on_video_changed:
            self.on_video_changed(True)
        self.spawn(self.publish_model_status())

    def refresh_camera(self, *_) -> None:
        if self.tv:
            return
        # Private sessions pin the first caller. The public queue supplies its owner.
        if not self.caller:
            self.caller = next(
                (
                    p.identity
                    for p in self.room.remote_participants.values()
                    if p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD
                ),
                "",
            )
        caller = self.room.remote_participants.get(self.caller)
        pubs = caller.track_publications.values() if caller else ()
        camera = next(
            (
                p
                for source in (CAMERA, rtc.TrackSource.SOURCE_SCREENSHARE)
                for p in pubs
                if p.source == source
                and p.kind == rtc.TrackKind.KIND_VIDEO
                and not p.muted
            ),
            None,
        )
        if camera and not camera.subscribed:
            camera.set_subscribed(True)
        track = camera.track if camera else None
        if self.track is not track:
            self.set_video(track)

    def resync_camera(self, *_) -> None:
        previous = self.track
        self.refresh_camera()
        if self.track is previous:
            self.spawn(self.publish_model_status())

    async def embed_query(self, data: rtc.RpcInvocationData) -> str:
        if not self.caller or data.caller_identity != self.caller or not self.track:
            raise rtc.RpcError(1, "Share a video source to search your frames.")
        if not self.has_embeddings:
            raise rtc.RpcError(
                2, f"Start {MODELS['embedding']['label']} to index frames first."
            )
        query = data.payload.strip()
        if not query or len(query) > 500:
            raise rtc.RpcError(2, "Enter a description of up to 500 characters.")
        if self.search_lock.locked():
            raise rtc.RpcError(2, "A search is already in progress.")
        async with self.search_lock:
            try:
                return await embed_text(query)
            except (
                aiohttp.ClientError,
                asyncio.TimeoutError,
                GatewayError,
                KeyError,
                IndexError,
                TypeError,
                ValueError,
            ) as exc:
                logger.warning(
                    "Could not embed a frame search (%s)", type(exc).__name__
                )
                raise rtc.RpcError(
                    4, "Frame search is unavailable. Try again."
                ) from exc

    async def configure_from_ui(self, data: rtc.RpcInvocationData) -> str:
        if not self.caller or data.caller_identity != self.caller:
            raise rtc.RpcError(1, "Only the video publisher can change models.")
        try:
            request = json.loads(data.payload)
        except ValueError as exc:
            raise rtc.RpcError(2, "Invalid model command.") from exc
        if (
            not isinstance(request, dict)
            or not self.track
            or request.get("track") != self.track.sid
        ):
            raise rtc.RpcError(
                3, "The video source has changed. Try again on the current source."
            )
        model, enabled, prompt = (
            request.get("model"),
            request.get("enabled"),
            request.get("prompt", ""),
        )
        if not isinstance(model, str) or model not in MODELS:
            raise rtc.RpcError(2, "Unknown video model.")
        if "fps" in request:
            run = self.models.get(model)
            if not run or run.state != "active":
                raise rtc.RpcError(2, "This model is no longer active.")
            fps = request["fps"]
            minimum = 1 if run.rate.maximum >= 2 else min(0.1, run.rate.maximum)
            if (
                type(fps) not in (int, float)
                or not minimum <= fps <= run.rate.maximum
                or (minimum == 1 and not float(fps).is_integer())
            ):
                raise rtc.RpcError(
                    2,
                    f"Choose a target between {minimum:g} and {run.rate.maximum:g} FPS.",
                )
            run.rate.requested = fps
            await self.publish_model_status()
            return ""
        if not isinstance(enabled, bool) or not isinstance(prompt, str):
            raise rtc.RpcError(2, "Invalid model command.")
        result = await self.configure(model, enabled, prompt)
        if "error" in result:
            raise rtc.RpcError(2, result["error"])
        return ""

    def clear_camera(self, *_) -> None:
        for run in self.models.values():
            if run.task:
                run.task.cancel()
        self.models.clear()
        if self.capture:
            self.capture.cancel()
            self.capture = None
        had_video = self.track is not None
        self.track = None
        if had_video and self.on_video_changed:
            self.on_video_changed(False)

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.task_finished)
        return task

    def task_finished(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if self.capture is task:
            self.capture = None
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Camera task failed", exc_info=error)

    async def aclose(self) -> None:
        self.room.local_participant.unregister_rpc_method(EMBED_RPC)
        self.room.local_participant.unregister_rpc_method(CONFIGURE_RPC)
        if self.tv:
            self.tv.close()
        else:
            for name in TRACK_EVENTS:
                self.room.off(name, self.refresh_camera)
        self.room.off("disconnected", self.clear_camera)
        self.room.off("reconnected", self.resync_camera)
        self.clear_camera()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.broadcast:
            await self.publish_model_status()

    def status(self) -> dict:
        inputs = {name: run.prompt for name, run in self.models.items() if run.prompt}
        decision = self.models.get("decision")
        return {
            "camera": "on" if self.track else "off",
            "models": {
                name: run.error or run.state for name, run in self.models.items()
            },
            **({"inputs": inputs} if inputs else {}),
            **(
                {"last_decision": decision.last_decision}
                if decision
                and decision.state == "active"
                and decision.last_decision is not None
                else {}
            ),
        }

    async def publish_model_status(self) -> None:
        # Attributes give late subscribers the current state. Serialize writes
        # because independent models can start and stop at the same time.
        async with self.status_lock:
            if self.room.isconnected():
                snapshot = {
                    "track": self.track.sid if self.track else "",
                    "catalog": MODELS,
                    "models": {
                        name: {
                            "prompt": run.prompt,
                            "state": run.state,
                            "error": run.error,
                            "fps": run.rate.target,
                            "maxFps": run.rate.maximum,
                            "fpsLimitSource": run.rate.source,
                        }
                        for name, run in self.models.items()
                    },
                }
                if self.tv:
                    snapshot.update(
                        sources=list(FEEDS),
                        selected=self.tv.name,
                        sourceError=self.tv.error,
                    )
                await self.room.local_participant.set_attributes(
                    {MODELS_ATTRIBUTE: json.dumps(snapshot)}
                )

    async def configure(self, model: Model, enabled: bool, prompt: str) -> dict:
        run = self.models.get(model)
        if not enabled:
            if run:
                del self.models[model]
                run.task.cancel()
                self.stop_capture_if_idle()
                await self.emit(model, "off")
                await asyncio.gather(run.task, return_exceptions=True)
            return self.status()
        if not self.track:
            return {
                **self.status(),
                "error": "Choose a video source first, then ask again.",
            }
        if "input" in MODELS[model]:
            prompt = (prompt or "").strip() or (run.prompt if run else "")
            if len(prompt) > 1000:
                return {
                    **self.status(),
                    "error": "Use a prompt of up to 1000 characters.",
                }
            if model == "highlight" and not prompt:
                return {**self.status(), "error": "Which object should be highlighted?"}
            prompt = prompt or MODELS[model]["input"]["default"]
        else:
            prompt = ""
        if run and run.prompt == prompt and not run.error:
            return self.status()
        previous = run.task if run else None
        if previous:
            previous.cancel()
        rate = ModelRate(model, requested=run.rate.requested if run else DEFAULT_FPS)
        run = self.models[model] = ModelRun(prompt, rate=rate)
        run.task = self.spawn(self.infer(model, run, previous))
        if not self.capture:
            self.capture = self.spawn(self.sample(self.track))
        # The plugin opens the connection lazily on the first sampled frame.
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(run.ready.wait(), 2)
        return self.status()

    def stop_capture_if_idle(self) -> None:
        if self.capture and not any(not run.error for run in self.models.values()):
            self.capture.cancel()
            self.capture = None

    async def sample(self, track: rtc.VideoTrack) -> None:
        stream = rtc.VideoStream(track, capacity=1)
        loop = asyncio.get_running_loop()
        try:
            async for event in stream:
                now = loop.time()
                due = [
                    (model, run)
                    for model, run in self.models.items()
                    if run.state == "active"
                    and not run.busy
                    and now >= run.sampled_at + 1 / run.rate.target
                ]
                if not due:
                    continue
                observed_at = datetime.now(timezone.utc).isoformat(
                    timespec="milliseconds"
                )
                data = await asyncio.to_thread(jpeg, event)
                frame_id = next(self.sequence)
                sample = Sample(
                    track,
                    frame_id,
                    observed_at,
                    "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii"),
                )
                dispatched = []
                for model, run in due:
                    if self.models.get(model) is not run or run.state != "active":
                        continue
                    # Keep the sampling clock independent of JPEG, socket and overlay
                    # delivery times. Skip missed ticks instead of building a backlog.
                    period = 1 / run.rate.target
                    run.sampled_at = (
                        now
                        if now >= run.sampled_at + 2 * period
                        else run.sampled_at + period
                    )
                    run.busy = True
                    run.frames.put_nowait(sample)
                    dispatched.append(model)
                if dispatched:
                    # One sampled JPEG serves all models due on this source frame.
                    # Results arrive separately, with the same frame identifier.
                    try:
                        await self.room.local_participant.send_bytes(
                            data,
                            topic=FRAME_TOPIC,
                            mime_type="image/jpeg",
                            compress=False,
                            attributes={
                                "track": track.sid,
                                "frame": str(frame_id),
                                "observedAt": observed_at,
                                "models": json.dumps(dispatched),
                            },
                            destination_identities=None
                            if self.broadcast
                            else [self.caller],
                        )
                    except rtc.StreamError:
                        logger.debug(
                            "Dropped preview frame during delivery", exc_info=True
                        )
        finally:
            await stream.aclose()

    async def deliver(
        self,
        model: Model,
        run: ModelRun,
        sample: Sample,
        result: FrameResult | None,
    ) -> None:
        track, frame_id = sample.track, sample.frame_id
        try:
            if self.track is not track or self.models.get(model) is not run:
                return
            if result is None:
                # A dropped sample completes only this model/frame, not the model run.
                # Older viewers ignore packets without a status sequence number.
                await self.room.local_participant.send_text(
                    json.dumps(
                        {
                            "track": track.sid,
                            "model": model,
                            "frame": frame_id,
                            "dropped": True,
                        }
                    ),
                    topic=TOPIC,
                    destination_identities=None if self.broadcast else [self.caller],
                )
                return
            if (
                model == "caption"
                and isinstance(result.content, str)
                and result.content.strip()
            ):
                try:
                    await asyncio.to_thread(
                        self.memory.record,
                        room=self.room.name,
                        observed_at=sample.observed_at,
                        track=track.sid,
                        frame=frame_id,
                        model=MODELS[model]["id"],
                        prompt=run.prompt,
                        caption=result.content,
                    )
                except (OSError, sqlite3.Error):
                    logger.exception("Could not save a video caption")
            if model == "embedding":
                self.has_embeddings = True
            if model == "decision":
                run.last_decision = result.content
            if run.rate.observe(result.latency_ms):
                await self.publish_model_status()
            if self.models.get(model) is run and self.track is track:
                await self.emit(model, "active", result=result, frame_id=frame_id)
        except rtc.StreamError:
            logger.debug("Dropped model result during delivery", exc_info=True)
        finally:
            run.busy = False

    async def emit(
        self,
        model: Model,
        state: str,
        result: FrameResult | None = None,
        error: str = "",
        frame_id: int | None = None,
    ) -> None:
        packet = {
            "model": model,
            "state": state,
            "track": self.track.sid,
            "seq": next(self.sequence),
            "result": result.content if result is not None else None,
            "frame": frame_id,
            "error": error,
        }
        if result is None:
            await self.publish_model_status()
        else:
            packet["latencyMs"] = round(result.latency_ms, 1)
        await self.room.local_participant.send_text(
            json.dumps(packet, separators=(",", ":")),
            topic=TOPIC,
            destination_identities=None if self.broadcast else [self.caller],
        )

    async def infer(
        self, model: Model, run: ModelRun, previous: asyncio.Task | None
    ) -> None:
        try:
            await self.emit(model, "starting")
            if previous:
                await asyncio.gather(previous, return_exceptions=True)
            async with open_model(model) as client:
                run.state = "active"
                run.ready.set()
                await self.emit(model, run.state)
                while True:
                    sample = await asyncio.wait_for(run.frames.get(), timeout=30)
                    result = await predict(client, model, run.prompt, sample.image)
                    # Finish any caption write before a public turn clears its memory.
                    self.spawn(self.deliver(model, run, sample, result))
        except Exception as exc:
            if self.models.get(model) is not run:
                return
            if isinstance(exc, GatewayError):
                run.error = str(exc)
            elif isinstance(exc, APIStatusError):
                run.error = f"VLM Run refused the request (HTTP {exc.status_code})."
            elif isinstance(exc, (asyncio.TimeoutError, APITimeoutError)):
                run.error = "Timed out waiting for the camera or VLM Run."
            elif isinstance(exc, APIError):
                run.error = "VLM Run could not start or continue this model."
            else:
                run.error = (
                    "Video inference was interrupted. Ask to enable the model again."
                )
            logger.warning(
                "%s inference failed (%s): %s", model, type(exc).__name__, run.error
            )
            run.state = "error"
            with suppress(rtc.StreamError):
                await self.emit(model, "error", error=run.error)
        finally:
            run.busy = False
            run.ready.set()
            self.stop_capture_if_idle()

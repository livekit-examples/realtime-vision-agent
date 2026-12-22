import asyncio
import json
import logging
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress

from livekit import api, rtc

from live_tv import DEFAULT_FEED

logger = logging.getLogger(__name__)
SLOT_SECONDS = 60
# Reserved by the web token issuer. Participant attributes are user-editable.
ADMIN_IDENTITY_PREFIX = "vision_admin_"
STANDARD = rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD
CloseTurn = Callable[[], Awaitable[None]]
SelectFeed = Callable[[str], None]


class TurnQueue:
    """One serialized permission writer for the public room."""

    def __init__(
        self,
        room,
        room_service,
        open_turn: Callable[
            [rtc.RemoteParticipant, Callable[[bool], None]],
            Awaitable[tuple[CloseTurn, SelectFeed]],
        ],
    ):
        self.room = room
        self.service = room_service
        self.open_turn = open_turn
        self.waiting: deque[str] = deque()
        self.downgrade: set[str] = set()
        self.active = ""
        self.active_sid = ""
        self.deadline: float | None = None
        self.turn_id = ""
        self.ends_at = 0
        self.close_turn: CloseTurn | None = None
        self.select_feed: SelectFeed | None = None
        self.sharing_video = False
        self.interaction_granted: bool | None = False
        self.changed = asyncio.Event()
        self.notify = asyncio.Event()
        self.stopping = False
        self.worker: asyncio.Task | None = None
        self.publisher: asyncio.Task | None = None

    def start(self):
        self.room.on("participant_connected", self.join)
        self.room.on("participant_disconnected", self.leave)
        self.room.on("participant_attributes_changed", self.request)
        for person in sorted(
            self.room.remote_participants.values(),
            key=lambda p: p.joined_at.timestamp() if p.joined_at else 0,
        ):
            self.join(person)
        self.worker = asyncio.create_task(self.run())
        self.publisher = asyncio.create_task(self.publish())
        self.notify.set()

    def enqueue(self, identity: str):
        if identity != self.active and identity not in self.waiting:
            self.waiting.append(identity)
            self.changed.set()
            self.notify.set()

    def join(self, person):
        if person.kind != STANDARD:
            return
        # Recover a grant left in the room by a restarted agent.
        if person.permissions.can_publish or person.permissions.can_publish_data:
            self.downgrade.add(person.identity)
        if person.identity == self.active and person.sid != self.active_sid:
            self.waiting.append(person.identity)
        else:
            self.enqueue(person.identity)
        self.changed.set()

    def leave(self, person):
        if person.identity in self.waiting:
            self.waiting.remove(person.identity)
        self.changed.set()
        self.notify.set()

    def request(self, changes, person):
        if person.kind != STANDARD:
            return
        if self.turn_id and person.sid == self.active_sid:
            if changes.get("vision.endTurn") == self.turn_id:
                self.deadline = 0
                self.changed.set()
            elif self.select_feed and "vision.source" in changes:
                # The nonce allows a retry of the same feed after a playback failure.
                parts = changes["vision.source"].split(":", 2)
                if len(parts) == 3 and parts[0] == self.turn_id:
                    self.select_feed(parts[2])
        if "vision.queueRequest" in changes:
            self.enqueue(person.identity)

    async def publish(self):
        while True:
            await self.notify.wait()
            self.notify.clear()
            members = self.room.remote_participants
            # Keep the room attribute small even for a crowded public event.
            waiting = [members[i].sid for i in self.waiting if i in members]
            status = {
                "active": self.active_sid,
                "id": self.turn_id,
                "endsAt": self.ends_at,
                "waiting": waiting[:512],
                "count": len(waiting),
            }
            try:
                await self.room.local_participant.set_attributes(
                    {"vision.turn": json.dumps(status, separators=(",", ":"))}
                )
            except Exception:
                logger.exception("Could not publish queue status")
                await asyncio.sleep(1)
                self.notify.set()

    def video_changed(self, sharing: bool):
        self.sharing_video = sharing
        self.changed.set()

    async def permission(self, identity: str, *, interact: bool = False):
        microphone = (
            interact
            and self.room.remote_participants[identity].attributes.get("vision.input")
            != "text"
        )
        await self.service.update_participant(
            api.UpdateParticipantRequest(
                room=self.room.name,
                identity=identity,
                permission=api.ParticipantPermission(
                    can_subscribe=True,
                    can_update_metadata=True,
                    can_publish=microphone,
                    can_publish_data=interact,
                    can_publish_sources=[api.TrackSource.MICROPHONE]
                    if microphone
                    else [],
                ),
            )
        )

    async def revoke(self, identity: str):
        try:
            await self.permission(identity)
        except api.TwirpError as exc:
            if exc.code != api.TwirpErrorCode.NOT_FOUND:
                raise
        self.downgrade.discard(identity)

    async def end_turn(self):
        if self.active:
            self.downgrade.add(self.active)
        self.active = self.active_sid = ""
        self.deadline = None
        self.turn_id = ""
        self.select_feed = None
        self.ends_at = 0
        self.sharing_video = False
        self.interaction_granted = False
        self.notify.set()
        if self.close_turn:
            close, self.close_turn = self.close_turn, None
            # Stop inference and revoke media concurrently. Both finish before
            # the next grant, even when the provider takes time to close.
            results = await asyncio.gather(
                close(),
                *(self.revoke(i) for i in list(self.downgrade)),
                return_exceptions=True,
            )
            for result in results:
                if isinstance(result, BaseException):
                    raise result

    async def step(self):
        loop = asyncio.get_running_loop()
        members = self.room.remote_participants
        owner = members.get(self.active)
        if self.active and (
            not owner
            or owner.sid != self.active_sid
            or (self.deadline is not None and loop.time() >= self.deadline)
        ):
            await self.end_turn()

        for identity in list(self.downgrade):
            await self.revoke(identity)

        if not self.active and self.waiting:
            identity = self.waiting[0]
            person = members.get(identity)
            if not person:
                self.waiting.popleft()
                self.notify.set()
                return
            close, select = await self.open_turn(person, self.video_changed)
            if members.get(identity) is not person or identity not in self.waiting:
                await close()
                return
            self.close_turn = close
            self.select_feed = select
            self.waiting.remove(identity)
            self.active, self.active_sid = identity, person.sid
            self.turn_id = uuid.uuid4().hex
            if not identity.startswith(ADMIN_IDENTITY_PREFIX):
                self.deadline = loop.time() + SLOT_SECONDS
                self.ends_at = round((time.time() + SLOT_SECONDS) * 1000)
            # Start once per grant so stopping or switching persists for this turn.
            select(DEFAULT_FEED)
            self.notify.set()

        if self.active and self.sharing_video != self.interaction_granted:
            desired = self.sharing_video
            # A timed-out update may already have changed the SFU grant.
            self.interaction_granted = None
            await self.permission(self.active, interact=desired)
            self.interaction_granted = desired

    async def run(self):
        while not self.stopping:
            self.changed.clear()
            try:
                await self.step()
            except Exception:
                logger.exception("Could not hand off the public turn, retrying")
                await asyncio.sleep(0.5)
                continue
            if self.downgrade or (self.waiting and not self.active):
                continue
            timeout = (
                max(0, self.deadline - asyncio.get_running_loop().time())
                if self.deadline is not None
                else None
            )
            with suppress(TimeoutError):
                await asyncio.wait_for(self.changed.wait(), timeout)

    async def aclose(self):
        self.room.off("participant_connected", self.join)
        self.room.off("participant_disconnected", self.leave)
        self.room.off("participant_attributes_changed", self.request)
        self.stopping = True
        self.changed.set()
        self.publisher.cancel()
        await asyncio.gather(self.worker, self.publisher, return_exceptions=True)
        await self.end_turn()
        for identity in list(self.downgrade):
            await self.revoke(identity)

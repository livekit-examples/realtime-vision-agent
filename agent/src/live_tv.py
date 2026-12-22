"""The worker is the only video publisher in the public room."""

import asyncio
import io
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import av
import requests
from livekit import rtc

logger = logging.getLogger(__name__)

# Only these labels cross the room boundary. Never open a URL supplied by a visitor.
DEFAULT_FEED = "DW English"
FEEDS = {
    DEFAULT_FEED: "https://dwamdstream102.akamaized.net/hls/live/2015525/dwstream102/stream03/streamPlaylist.m3u8",
    "Giant Panda Cam": "https://zssd-panda2024.hls.camzonecdn.com/CamzoneStreams/zssd-panda2024/Playlist.m3u8",
    "Seattle U District Cam": "https://61e0c5d388c2e.streamlock.net/live/University_NE_43_SEC.stream/playlist.m3u8",
    "Penguin Cam": "https://zssd-penguin.hls.camzonecdn.com/CamzoneStreams/zssd-penguin/Playlist.m3u8",
}
WIDTH, HEIGHT = 960, 540
MAX_SEGMENT_BYTES = 16 * 1024 * 1024


def feed_reader(session: requests.Session, url: str):
    # Use the same verified HTTPS client for the root, child playlists and segments.
    # The Linux PyAV wheel can lose the CA bundle when opening nested HLS URLs.
    origin = urlsplit(url).netloc

    def read(resource: str, flags: int, options: dict):
        target = urlsplit(resource)
        if flags != 1 or target.scheme != "https" or target.netloc != origin:
            raise OSError("Unexpected HLS resource")
        with session.get(
            resource, stream=True, allow_redirects=False, timeout=(5, 8)
        ) as response:
            if response.status_code != 200:
                raise OSError(f"HLS resource returned HTTP {response.status_code}")
            data = io.BytesIO()
            for chunk in response.iter_content(65536):
                if data.tell() + len(chunk) > MAX_SEGMENT_BYTES:
                    raise OSError("HLS resource exceeds size limit")
                data.write(chunk)
            data.seek(0)
            return data

    return read


def frames(name: str):
    url = FEEDS[name]
    # Run all libav operations off the room loop. Read only video, never feed audio.
    with (
        requests.Session() as session,
        av.open(
            url,
            io_open=feed_reader(session, url),
            timeout=(15, 10),
            options={
                "protocol_whitelist": "https,tls,tcp",
                # Python owns connection reuse. libav receives file-like byte buffers.
                "http_persistent": "0",
                "http_multiple": "0",
                "http_seekable": "0",
                "live_start_index": "-2",
                "analyzeduration": "500000",
                "probesize": "1000000",
            },
        ) as media,
    ):
        stream = media.streams.video[0]
        for other in media.streams:
            if other != stream:
                other.discard = av.stream.Discard.all
        # The 50 FPS news feed needs only every other frame at the model's 25 FPS ceiling.
        step = 2 if stream.average_rate and stream.average_rate >= 50 else 1
        for index, frame in enumerate(media.decode(stream)):
            if index % step:
                continue
            video = frame.reformat(width=WIDTH, height=HEIGHT, format="yuv420p")
            yield (
                frame.time,
                rtc.VideoFrame(
                    WIDTH,
                    HEIGHT,
                    rtc.VideoBufferType.I420,
                    video.to_ndarray().tobytes(),
                ),
            )


class LiveTV:
    def __init__(
        self,
        participant: rtc.LocalParticipant,
        on_change: Callable[[rtc.LocalVideoTrack | None], None],
    ):
        self.participant = participant
        self.on_change = on_change
        self.name = ""
        self.error = ""
        self.changed = asyncio.Event()
        self.closed = False

    def select(self, name: str):
        if self.closed or name == self.name or (name and name not in FEEDS):
            return
        self.name = name
        self.error = ""
        self.changed.set()
        self.on_change(None)

    def close(self):
        self.closed = True
        self.name = ""
        self.error = ""
        self.changed.set()

    async def run(self):
        # Limit blocked HLS opens/reads to one, even when a user switches rapidly.
        decoder = ThreadPoolExecutor(max_workers=1)
        try:
            while not self.closed:
                await self.changed.wait()
                self.changed.clear()
                if self.closed or not self.name:
                    continue
                try:
                    await self.play(decoder)
                except Exception:
                    logger.exception("Public feed failed")
                    if not self.closed and not self.changed.is_set():
                        self.error = (
                            f"{self.name} is unavailable. Try another feed or retry."
                        )
                        self.name = ""
                        self.on_change(None)
        finally:
            decoder.shutdown(wait=False, cancel_futures=True)

    async def play(self, decoder: ThreadPoolExecutor):
        name = self.name
        loop = asyncio.get_running_loop()
        reader = frames(name)
        changed = asyncio.create_task(self.changed.wait())
        source = rtc.VideoSource(WIDTH, HEIGHT)
        publication = None
        previous = None
        deadline = loop.time()
        try:
            while not self.changed.is_set():
                read = loop.run_in_executor(decoder, next, reader, None)
                await asyncio.wait((read, changed), return_when=asyncio.FIRST_COMPLETED)
                if self.changed.is_set():
                    if not read.cancel():
                        read.exception()
                    return
                item = read.result()
                if item is None:
                    raise EOFError("Live stream ended")
                timestamp, frame = item
                if not publication:
                    track = rtc.LocalVideoTrack.create_video_track(name, source)
                    publication = await self.participant.publish_track(
                        track,
                        rtc.TrackPublishOptions(
                            source=rtc.TrackSource.SOURCE_CAMERA, simulcast=False
                        ),
                    )
                    if self.changed.is_set():
                        return
                    self.on_change(track)
                    deadline = loop.time()
                # HLS arrives in bursts. Pace frames by media time without catching
                # up in a burst after a stall or waiting across a discontinuity.
                delta = (
                    timestamp - previous
                    if previous is not None and timestamp is not None
                    else 0
                )
                previous = timestamp
                deadline = max(loop.time(), deadline + (delta if 0 < delta < 1 else 0))
                await asyncio.sleep(max(0, deadline - loop.time()))
                if not self.changed.is_set():
                    source.capture_frame(frame)
        finally:
            changed.cancel()
            # Queue close behind any in-flight next(), never concurrently with it.
            decoder.submit(reader.close)
            try:
                if publication:
                    await self.participant.unpublish_track(publication.sid)
            finally:
                await source.aclose()

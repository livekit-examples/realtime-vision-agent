import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from livekit import rtc

from live_tv import FEEDS, LiveTV, feed_reader
from vision import CameraVision


def test_only_listed_streams_are_accepted():
    changed = Mock()
    player = LiveTV(Mock(), changed)
    assert list(FEEDS) == [
        "DW English",
        "Giant Panda Cam",
        "Seattle U District Cam",
        "Penguin Cam",
    ]
    assert all(url.startswith("https://") for url in FEEDS.values())
    for name in ("Camera", "Screen", "https://example.org/input.m3u8", "file:///test"):
        player.select(name)
    changed.assert_not_called()
    assert player.name == ""
    player.select("Penguin Cam")
    player.select("Camera")
    assert player.name == "Penguin Cam"
    player.close()
    player.select("DW English")
    assert player.name == ""


def test_feed_reader_restricts_nested_requests_to_the_selected_origin():
    session = MagicMock()
    read = feed_reader(session, "https://example.org/live/playlist.m3u8")
    for url in (
        "http://example.org/part.ts",
        "https://example.org@other.org/part.ts",
        "https://other.org/part.ts",
        "file:///part.ts",
    ):
        with pytest.raises(OSError, match="Unexpected HLS"):
            read(url, 1, {})
    session.get.assert_not_called()

    url = "https://example.org/live/part.ts"
    response = session.get.return_value.__enter__.return_value
    response.status_code = 200
    response.iter_content.return_value = [b"one", b"two"]
    assert read(url, 1, {}).read() == b"onetwo"
    session.get.assert_called_once_with(
        url, stream=True, allow_redirects=False, timeout=(5, 8)
    )

    with (
        patch("live_tv.MAX_SEGMENT_BYTES", 5),
        pytest.raises(OSError, match="size limit"),
    ):
        read(url, 1, {})
    response.status_code = 302
    with pytest.raises(OSError, match="HTTP 302"):
        read(url, 1, {})


def test_feed_reader_preserves_the_playlist_port():
    url = "https://example.org:444/live/playlist.m3u8"
    session = MagicMock()
    read = feed_reader(session, url)
    segment = url.replace("playlist.m3u8", "part.ts")
    with pytest.raises(OSError, match="Unexpected HLS"):
        read(segment.replace(":444", ""), 1, {})
    session.get.assert_not_called()
    response = session.get.return_value.__enter__.return_value
    response.status_code = 200
    response.iter_content.return_value = [b"video"]
    assert read(segment, 1, {}).read() == b"video"
    assert session.get.call_args.args[0] == segment


async def test_public_vision_ignores_participant_video_and_reads_worker_track():
    remote = Mock(
        kind=rtc.TrackKind.KIND_VIDEO, source=rtc.TrackSource.SOURCE_CAMERA, muted=False
    )
    caller = SimpleNamespace(track_publications={"fake": remote})
    room = Mock(remote_participants={"visitor": caller})
    room.isconnected.return_value = False
    local = room.local_participant
    local.publish_track = AsyncMock(return_value=SimpleNamespace(sid="trusted"))
    local.unpublish_track = AsyncMock()
    vision = CameraVision(room, publisher="visitor")
    changes = asyncio.Queue()
    vision.on_video_changed = changes.put_nowait

    def fake_frames(name):
        frame = rtc.VideoFrame(
            960, 540, rtc.VideoBufferType.I420, bytearray(960 * 540 * 3 // 2)
        )
        count = 0
        while True:
            yield count / 25, frame
            count += 1

    with patch("live_tv.frames", fake_frames):
        vision.start()
        try:
            vision.refresh_camera()
            assert vision.track is None
            vision.tv.select("Giant Panda Cam")
            assert await asyncio.wait_for(changes.get(), 2)
            track = vision.track
            assert track is local.publish_track.await_args.args[0]
            assert isinstance(track, rtc.LocalVideoTrack)
            # Exercise the same local SDK video path used by the model sampler.
            stream = rtc.VideoStream(track, capacity=1)
            try:
                event = await asyncio.wait_for(stream.__anext__(), 2)
                assert event.frame.width == 960
            finally:
                await stream.aclose()
            vision.tv.select("DW English")
            assert not await asyncio.wait_for(changes.get(), 2)
            assert await asyncio.wait_for(changes.get(), 2)
            assert vision.track is not track
            local.unpublish_track.assert_awaited_once_with("trusted")
            vision.tv.select("")
            assert not await asyncio.wait_for(changes.get(), 2)
            assert vision.track is None
        finally:
            await asyncio.wait_for(vision.aclose(), 2)
    assert local.unpublish_track.await_count == 2


async def test_stream_error_resets_selection_and_allows_retry():
    participant = Mock()
    changes = asyncio.Event()
    player = LiveTV(participant, lambda _: changes.set())

    def offline(name):
        raise OSError("unavailable")
        yield

    with patch("live_tv.frames", offline):
        task = asyncio.create_task(player.run())
        try:
            for _ in range(2):
                player.select("DW English")
                changes.clear()
                await asyncio.wait_for(changes.wait(), 2)
                assert not player.name
                assert "DW English" in player.error
                participant.publish_track.assert_not_called()
        finally:
            player.close()
            await asyncio.wait_for(task, 2)

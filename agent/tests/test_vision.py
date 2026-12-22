"""Drive the installed LiveKit VLM Run plugin against a local gateway."""

import asyncio
import base64
import io
import json
import os
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import WSMsgType, web
from aiohttp.helpers import ceil_timeout
from aiohttp.test_utils import TestServer
from livekit import rtc
from PIL import Image

from agent import set_video_model
from caption_memory import CaptionMemory
from vision import CAMERA, EMBED_RPC, FRAME_TOPIC, MODELS_ATTRIBUTE, TOPIC, CameraVision
from vlm import MODELS, ModelRate


class CameraStream:
    def __init__(self):
        self.frames = asyncio.Queue()
        self.closed = asyncio.Event()

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.frames.get()

    async def aclose(self):
        self.closed.set()


class TestVideoModels(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        patches = ExitStack()
        self.addCleanup(patches.close)
        self.creates = []
        self.received = asyncio.Queue()
        self.previews = asyncio.Queue()
        self.gates = {}
        self.max_fps = 20
        self.decisions = []
        self.manual = {}
        self.dropped = set()
        self.provisioning_errors = 0
        self.expire_next_read = False
        self.probability = 0.0
        self.packets = asyncio.Queue()
        self.closed = asyncio.Queue()
        patches.enter_context(patch.dict(os.environ, {"VLMRUN_API_KEY": "test-key"}))
        app = web.Application()
        self.vector = base64.b64encode(b"\x00\x00\x80\x3f" * 768).decode()
        self.queries = []

        async def embed(request):
            self.assertEqual(request.headers["Authorization"], "Bearer test-key")
            self.queries.append(await request.json())
            return web.json_response({"data": [{"embedding": self.vector}]})

        async def decide(request):
            self.assertEqual(request.headers["Authorization"], "Bearer test-key")
            self.assertEqual(request.headers["X-VLMRun-Client"], "livekit-agents/1.9.7")
            self.decisions.append(await request.json())
            return web.json_response(
                {"answers": {"check": {"type": "noul", "noul": self.probability}}}
            )

        app.router.add_post("/openai/embeddings", embed)
        app.router.add_post("/typesafe/v1/systemone", decide)
        app.router.add_get("/v1/ws", self.gateway)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        patches.enter_context(
            patch("vlm.GATEWAY", str(server.make_url("/")).rstrip("/"))
        )
        self.stream = CameraStream()
        self.reader = patches.enter_context(
            patch("vision.rtc.VideoStream", return_value=self.stream)
        )

        self.camera = Mock(
            kind=rtc.TrackKind.KIND_VIDEO,
            source=CAMERA,
            muted=False,
            subscribed=True,
            track=Mock(sid="cam"),
        )
        caller = SimpleNamespace(
            identity="caller",
            kind=rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD,
            track_publications={"cam": self.camera},
        )
        room = Mock(remote_participants={"caller": caller})
        room.name = "test-room"
        room.local_participant.send_text = AsyncMock(side_effect=self.publish)
        room.local_participant.send_bytes = AsyncMock(side_effect=self.preview)
        self.attributes = room.local_participant.set_attributes = AsyncMock()
        self.vision = CameraVision(room)
        self.vision.start()
        self.addAsyncCleanup(self.vision.aclose)

    async def test_source_changes_gate_agent_input(self):
        changed = self.vision.on_video_changed = Mock()
        self.camera.muted = True
        self.vision.refresh_camera()
        self.vision.refresh_camera()
        changed.assert_called_once_with(False)
        self.camera.muted = False
        self.vision.refresh_camera()
        changed.assert_called_with(True)
        self.vision.clear_camera()
        changed.assert_called_with(False)
        self.assertEqual(changed.call_count, 3)

    async def gateway(self, request):
        self.assertEqual(request.headers["Authorization"], "Bearer test-key")
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        create = await ws.receive_json()
        self.creates.append(create)
        model = create["model"]
        self.assertEqual(request.headers["X-VLMRun-Client"], "livekit-agents/1.9.7")
        self.assertEqual(create["type"], "session.create")
        self.assertEqual(create["version"], "v1alpha")
        if model == MODELS["caption"]["id"]:
            self.assertEqual(model, "google/gemma4-e2b-it")
            self.assertEqual(create["max_tokens"], 48)
            self.assertTrue(create["prompt"])
        if self.provisioning_errors:
            self.provisioning_errors -= 1
            await ws.send_json(
                {
                    "type": "error",
                    "error_type": "model_provisioning_error",
                    "retry_after": 0,
                    "message": "Starting replica",
                }
            )
            return ws
        if model == MODELS["caption"]["id"] and model not in self.manual:
            await ws.send_json({"type": "error", "message": "Account key required"})
            await ws.close(code=1008)
            return ws
        await ws.send_json({"type": "session.queued", "position": 1})
        await ws.send_json(
            {
                "type": "session.created",
                "max_fps": self.max_fps,
                "max_inflight": 1,
                "max_frame_bytes": 2097152,
            }
        )
        number = 0
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    self.assertEqual(msg.json()["type"], "session.close")
                    break
                self.assertEqual(msg.type, WSMsgType.BINARY)
                number += 1
                await self.received.put((model, msg.data))
                if self.expire_next_read:
                    self.expire_next_read = False
                    await ws.close(code=1000, message=b"expired")
                    break
                if model in self.manual:
                    self.manual[model] = ws
                    continue
                if gate := self.gates.get(model):
                    await gate.wait()
                if model in self.dropped:
                    await ws.send_json({"type": "frame.dropped", "frame": number})
                    continue
                if model == MODELS["embedding"]["id"]:
                    await ws.send_json(
                        {
                            "type": "realtime.delta.v1alpha",
                            "frame_id": number - 1,
                            "content": {
                                "object": "img.embed.vector",
                                "embedding": self.vector,
                            },
                        }
                    )
                    continue
                await ws.send_json(
                    {
                        "type": "realtime.delta.v1alpha",
                        "frame_id": number - 1,
                        "content": {
                            "object": "img.detect.bboxes",
                            "items": [{"label": "cup", "bbox_xywh": [0, 0, 1, 1]}],
                        },
                    }
                )
        finally:
            self.closed.put_nowait(model)
        return ws

    async def publish(self, text, *, topic, destination_identities):
        self.assertEqual(topic, TOPIC)
        self.assertEqual(destination_identities, ["caller"])
        await self.packets.put(json.loads(text))

    async def preview(
        self, data, *, topic, mime_type, destination_identities, attributes, compress
    ):
        self.assertEqual(
            (topic, mime_type, destination_identities),
            (FRAME_TOPIC, "image/jpeg", ["caller"]),
        )
        self.previews.put_nowait((data, attributes))

    def frame(self, red=255):
        frame = rtc.VideoFrame(
            80, 40, rtc.VideoBufferType.RGB24, bytes([red, 0, 0]) * (80 * 40)
        )
        self.stream.frames.put_nowait(
            rtc.VideoFrameEvent(frame, 0, rtc.VideoRotation.VIDEO_ROTATION_90)
        )

    async def test_saved_caption_uses_sample_time_and_survives_camera_stop(self):
        with (
            TemporaryDirectory() as directory,
            patch.dict(
                os.environ, {"VISION_MEMORY_DB": str(Path(directory) / "test.sqlite3")}
            ),
        ):
            self.vision.memory = CaptionMemory()
            name = MODELS["caption"]["id"]
            self.manual[name] = None
            await self.vision.configure("caption", True, "")
            async with ceil_timeout(4):
                before = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                self.frame()
                _, manifest = await self.previews.get()
                await self.received.get()
                await asyncio.sleep(0.05)
                reply_time = datetime.now(timezone.utc).isoformat(
                    timespec="milliseconds"
                )
                caption = "A person wearing a red hat walks past."
                await self.manual[name].send_json(
                    {
                        "type": "realtime.delta.v1alpha",
                        "item_id": 1,
                        "frame_id": 0,
                        "content": {"object": "img.transcribe.text", "text": caption},
                    }
                )
                while not (packet := await self.packets.get()).get("frame"):
                    pass
                self.assertEqual(packet["result"], caption)
                await self.vision.configure("caption", False, "")
            reopened = CaptionMemory()
            (match,) = reopened.search("test-room", ["hat", "cap"], "latest")["matches"]
            self.assertEqual(match["caption"], caption)
            self.assertLessEqual(before, match["first_seen"])
            self.assertLess(match["last_seen"], reply_time)
            self.assertEqual(
                reopened.search("other-room", ["hat"], "latest")["matches"], []
            )
            self.assertEqual(
                reopened.search("test-room", ["umbrella"], "latest")["matches"], []
            )
            with reopened.connect() as db:
                self.assertEqual(
                    db.execute("SELECT track, frame, model FROM captions").fetchall(),
                    [("cam", int(manifest["frame"]), name)],
                )

    async def test_shared_camera_independent_models_and_cleanup(self):
        await self.vision.configure("objects", True, "")
        await self.vision.configure("highlight", True, "cup")
        await self.vision.configure("objects", True, "")
        states = [
            json.loads(call.args[0][MODELS_ATTRIBUTE])["models"]
            .get("objects", {})
            .get("state")
            for call in self.attributes.await_args_list
        ]
        for state in ("starting", "active"):
            self.assertIn(state, states)
        self.reader.assert_called_once_with(self.camera.track, capacity=1)
        self.frame()
        async with ceil_timeout(3):
            images = dict([await self.received.get(), await self.received.get()])
            self.assertEqual(len(images), 2)
            self.assertEqual(len(set(images.values())), 1)
            with Image.open(io.BytesIO(next(iter(images.values())))) as image:
                self.assertEqual((image.format, image.size), ("JPEG", (40, 80)))
            self.assertCountEqual(
                [(c["model"], c.get("prompt")) for c in self.creates],
                [("roboflow/rfdetr-large", None), ("facebook/sam3.1", "cup")],
            )
            jpeg, manifest = await self.previews.get()
            self.assertEqual(jpeg, next(iter(images.values())))
            self.assertEqual(manifest["track"], "cam")
            self.assertCountEqual(
                json.loads(manifest["models"]), ["objects", "highlight"]
            )
            layers = {}
            while len(layers) < 2:
                packet = await self.packets.get()
                if packet["result"]:
                    self.assertEqual(packet["frame"], int(manifest["frame"]))
                    self.assertEqual(packet["track"], "cam")
                    layers[packet["model"]] = packet["result"]["items"][0]["label"]
            self.assertEqual(layers, {"objects": "cup", "highlight": "cup"})
            await self.vision.configure("objects", False, "")
            self.assertEqual(self.vision.status()["models"], {"highlight": "active"})
            snapshot = json.loads(self.attributes.await_args.args[0][MODELS_ATTRIBUTE])
            self.assertEqual(
                snapshot,
                {
                    "track": "cam",
                    "catalog": MODELS,
                    "models": {
                        "highlight": {
                            "prompt": "cup",
                            "fps": 8,
                            "maxFps": 15,
                            "fpsLimitSource": "catalog",
                            "state": "active",
                            "error": "",
                        }
                    },
                },
            )
            self.assertEqual(await self.closed.get(), MODELS["objects"]["id"])
            await asyncio.sleep(0.13)
            self.frame()
            self.assertEqual((await self.received.get())[0], MODELS["highlight"]["id"])
            self.camera.muted = True
            self.vision.refresh_camera()
            await self.stream.closed.wait()
            self.assertEqual(self.vision.status(), {"camera": "off", "models": {}})
            self.assertEqual(await self.closed.get(), MODELS["highlight"]["id"])
            snapshot = json.loads(self.attributes.await_args.args[0][MODELS_ATTRIBUTE])
            self.assertEqual(snapshot, {"track": "", "catalog": MODELS, "models": {}})

    async def test_delayed_and_dropped_model_stays_paired_with_input(self):
        await self.vision.configure("objects", True, "")
        await self.vision.configure("body", True, "")
        gate = self.gates[MODELS["body"]["id"]] = asyncio.Event()
        async with ceil_timeout(4):

            async def result_packet():
                while True:
                    packet = await self.packets.get()
                    if packet.get("result") is not None:
                        return packet

            try:
                self.frame(200)
                first_inputs = dict(
                    [await self.received.get(), await self.received.get()]
                )
                first, manifest = await self.previews.get()
                self.assertEqual(set(first_inputs.values()), {first})
                self.assertCountEqual(
                    json.loads(manifest["models"]), ["objects", "body"]
                )
                boxes = await result_packet()
                self.assertEqual(
                    (boxes["model"], boxes["frame"]),
                    ("objects", int(manifest["frame"])),
                )
                await asyncio.sleep(0.14)
                self.frame(10)
                second, newer = await self.previews.get()
                self.assertEqual(
                    await self.received.get(), (MODELS["objects"]["id"], second)
                )
                self.assertNotEqual(first, second)
                self.assertEqual(json.loads(newer["models"]), ["objects"])
                self.assertEqual((await result_packet())["frame"], int(newer["frame"]))
            finally:
                gate.set()
            body = await result_packet()
            self.assertEqual(
                (body["model"], body["frame"]), ("body", int(manifest["frame"]))
            )
            self.assertGreater(body["latencyMs"], boxes["latencyMs"])
            self.dropped.add(MODELS["body"]["id"])
            await asyncio.sleep(0.14)
            self.frame()
            await self.received.get()
            await self.received.get()
            self.assertEqual((await result_packet())["model"], "objects")
            await asyncio.sleep(0.03)
            # A drop explicitly completes this model on the second sampled JPEG.
            self.assertFalse(self.vision.models["body"].busy)

    async def test_busy_model_skips_stale_frames_and_recovers_after_drops(self):
        name = MODELS["highlight"]["id"]
        self.manual[name] = None
        await self.vision.configure("highlight", True, "ball")
        run = self.vision.models["highlight"]
        async with ceil_timeout(4):
            self.frame(10)
            jpeg, manifest = await self.previews.get()
            self.assertEqual(await self.received.get(), (name, jpeg))
            socket = self.manual[name]
            await asyncio.sleep(0.14)
            self.frame(80)
            await asyncio.sleep(0.05)
            self.assertTrue(self.previews.empty())
            self.assertTrue(self.received.empty())
            for response in [
                {"type": "frame.dropped", "frame": 1, "reason": "rate"},
                {"type": "error", "frame": 2, "message": "Invalid JPEG"},
            ]:
                await socket.send_json(response)
                while not (packet := await self.packets.get()).get("frame"):
                    pass
                self.assertTrue(packet["dropped"])
                self.assertEqual(packet["frame"], int(manifest["frame"]))
                await asyncio.sleep(0.14)
                self.frame(130)
                jpeg, manifest = await self.previews.get()
                self.assertEqual(await self.received.get(), (name, jpeg))
            await socket.send_json(
                {
                    "type": "realtime.delta.v1alpha",
                    "frame_id": 2,
                    "content": {"object": "img.segment.masks", "items": []},
                }
            )
            packet = await self.packets.get()
            self.assertEqual(packet["frame"], int(manifest["frame"]))
            self.assertEqual(packet["result"]["object"], "img.segment.masks")
            self.assertEqual(self.vision.status()["models"]["highlight"], "active")
            await asyncio.sleep(0.14)
            self.frame(220)
            await self.received.get()
            await self.vision.configure("highlight", False, "")
            self.assertEqual(await self.closed.get(), name)
            self.assertFalse(run.busy)
            self.assertEqual(len(self.creates), 1)

    async def test_plugin_observes_gateway_fps_on_one_connection(self):
        self.max_fps = 3
        await self.vision.configure("objects", True, "")
        async with ceil_timeout(4):
            self.frame()
            await self.received.get()
            start = asyncio.get_running_loop().time()
            while not (await self.packets.get()).get("frame"):
                pass
            await asyncio.sleep(0.14)
            self.frame()
            await self.received.get()
            self.assertGreaterEqual(asyncio.get_running_loop().time() - start, 0.30)
            self.assertEqual(len(self.creates), 1)

    async def test_live_fps_is_per_model_and_preserves_socket_and_prompt(self):
        await self.vision.configure("objects", True, "")
        await self.vision.configure("highlight", True, "cup")

        async def change(name, fps, caller="caller", track="cam"):
            await self.vision.configure_from_ui(
                rtc.RpcInvocationData(
                    "req",
                    caller,
                    json.dumps({"track": track, "model": name, "fps": fps}),
                    5,
                )
            )

        for value in [0, -1, 26, True, "3", 1.5]:
            with self.assertRaises(rtc.RpcError):
                await change("objects", value)
        for caller, track in [("spectator", "cam"), ("caller", "old")]:
            with self.assertRaises(rtc.RpcError):
                await change("objects", 10, caller, track)
        await change("objects", 16)
        await change("highlight", 15)
        with self.assertRaises(rtc.RpcError):
            await change("highlight", 16)
        await change("highlight", 1)
        status = json.loads(self.attributes.await_args.args[0]["vision.models"])[
            "models"
        ]
        self.assertEqual(
            (status["objects"]["fps"], status["highlight"]["fps"]), (16, 1)
        )
        self.assertEqual(status["highlight"]["prompt"], "cup")
        self.assertFalse(self.creates)
        end = asyncio.get_running_loop().time() + 1.25
        while asyncio.get_running_loop().time() < end:
            self.frame()
            await asyncio.sleep(0.01)
        models = []
        while not self.received.empty():
            models.append(self.received.get_nowait()[0])
        self.assertEqual(len(self.creates), 2)
        self.assertGreaterEqual(models.count(MODELS["objects"]["id"]), 14)
        self.assertEqual(models.count(MODELS["highlight"]["id"]), 2)
        await self.vision.configure("highlight", False, "")
        with self.assertRaises(rtc.RpcError):
            await change("highlight", 2)
        self.assertNotIn("highlight", self.vision.models)

    def test_decision_rate_estimate(self):
        rate = ModelRate("decision", requested=18)
        self.assertEqual((rate.target, rate.maximum, rate.source), (5, 5, "estimating"))
        for ms in (120, 125, 1000, 80):
            self.assertFalse(rate.observe(ms))
        self.assertTrue(rate.observe(125))
        self.assertEqual((rate.target, rate.maximum, rate.source), (5, 5, "measured"))
        self.assertFalse(rate.observe(400))
        rate = ModelRate("decision")
        for _ in range(5):
            rate.observe(1500)
        self.assertEqual((rate.target, rate.maximum), (0.6, 0.6))

    def test_slider_maxima_for_all_models(self):
        expected = {
            "objects": 25,
            "segments": 25,
            "body": 15,
            "hands": 15,
            "text": 19,
            "highlight": 15,
            "caption": 10,
            "embedding": 10,
            "decision": 5,
        }
        self.assertEqual(set(MODELS), set(expected))
        for model, maximum in expected.items():
            with self.subTest(model=model):
                rate = ModelRate(model, requested=60)
                self.assertEqual((rate.target, rate.maximum), (maximum, maximum))

    async def test_frame_and_text_embeddings_share_model_and_format(self):
        methods = dict(
            call.args
            for call in self.vision.room.local_participant.register_rpc_method.call_args_list
        )
        query = methods[EMBED_RPC]

        def search(text="a red bus", caller="caller"):
            return query(rtc.RpcInvocationData("req", caller, text, 10))

        with self.assertRaises(rtc.RpcError):
            await search()
        await self.vision.configure("embedding", True, "")
        async with ceil_timeout(4):
            self.frame()
            jpeg, manifest = await self.previews.get()
            self.assertEqual(
                await self.received.get(), ("google/embeddinggemma-2", jpeg)
            )
            while not (packet := await self.packets.get()).get("frame"):
                pass
        self.assertEqual(packet["frame"], int(manifest["frame"]))
        self.assertEqual(packet["result"]["embedding"], self.vector)
        self.assertEqual(json.loads(manifest["models"]), ["embedding"])
        self.assertIsNotNone(datetime.fromisoformat(manifest["observedAt"]).tzinfo)
        await self.vision.configure("embedding", False, "")
        for text, caller in [
            ("private", "viewer"),
            (" ", "caller"),
            ("x" * 501, "caller"),
        ]:
            with self.assertRaises(rtc.RpcError):
                await search(text, caller)
        self.assertFalse(self.queries)
        self.assertEqual(await search(), self.vector)
        self.assertEqual(
            self.queries,
            [
                {
                    "model": "google/embeddinggemma-2",
                    "input": "a red bus",
                    "dimensions": 768,
                    "encoding_format": "base64",
                }
            ],
        )
        self.assertEqual(self.creates[-1]["model"], "google/embeddinggemma-2")
        self.assertNotIn("prompt", self.creates[-1])

    async def test_decision_prompt_update_and_frame_alignment(self):
        async with ceil_timeout(5):
            for question, probability, answer in [
                ("Is a car visible?", 0.0, "No"),
                ("Is the light red?", 0.98, "Yes"),
            ]:
                self.probability = probability
                await self.vision.configure("decision", True, question)
                self.assertNotIn("last_decision", self.vision.status())
                self.frame(200 if probability else 30)
                jpeg, manifest = await self.previews.get()
                while not (packet := await self.packets.get()).get("frame"):
                    pass
                request = self.decisions[-1]
                self.assertEqual(request["model"], MODELS["decision"]["id"])
                self.assertEqual(
                    request["questions"],
                    {"check": {"type": "noul", "instructions": question}},
                )
                self.assertEqual(
                    request["state"],
                    "Answer the question using the current video frame.",
                )
                self.assertEqual(
                    request["content"],
                    [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": "data:image/jpeg;base64,"
                                + base64.b64encode(jpeg).decode(),
                                "detail": "low",
                            },
                        }
                    ],
                )
                self.assertEqual(packet["frame"], int(manifest["frame"]))
                self.assertEqual(
                    packet["result"],
                    {
                        "question": question,
                        "answer": answer,
                        "probability_yes": probability,
                    },
                )
                self.assertEqual(
                    self.vision.status()["last_decision"], packet["result"]
                )
            await self.vision.configure("decision", False, "")
            self.assertNotIn("last_decision", self.vision.status())

    async def test_cold_model_reopens_after_retry_after(self):
        self.provisioning_errors = 1
        await self.vision.configure("objects", True, "")
        async with ceil_timeout(4):
            self.frame()
            await self.received.get()
        self.assertEqual(len(self.creates), 2)
        self.assertEqual(self.creates[0], self.creates[1])

    async def test_expired_session_retries_same_sample_then_reuses_new_connection(self):
        self.expire_next_read = True
        await self.vision.configure("objects", True, "")
        async with ceil_timeout(4):
            for red, sends in [(10, 2), (200, 1)]:
                self.frame(red)
                jpeg, manifest = await self.previews.get()
                for _ in range(sends):
                    self.assertEqual(
                        await self.received.get(), (MODELS["objects"]["id"], jpeg)
                    )
                while not (packet := await self.packets.get()).get("frame"):
                    pass
                self.assertEqual(packet["frame"], int(manifest["frame"]))
                self.assertEqual(packet["result"]["object"], "img.detect.bboxes")
                await asyncio.sleep(0.14)
        self.assertEqual(len(self.creates), 2)
        self.assertTrue(self.previews.empty())
        self.assertTrue(self.packets.empty())

    async def test_invalid_decision_is_not_reported_as_a_no(self):
        self.probability = 1.2
        await self.vision.configure("decision", True, "Is there a car?")
        self.frame()
        async with ceil_timeout(3):
            while (packet := await self.packets.get()).get("state") != "error":
                pass
        self.assertIn("invalid yes/no probability", packet["error"])
        self.assertNotIn("last_decision", self.vision.status())
        self.assertEqual(len(self.decisions), 1)

    async def test_caption_and_decision_require_key(self):
        with patch.dict(os.environ, {"VLMRUN_API_KEY": ""}):
            for model in ("decision", "caption"):
                status = await self.vision.configure(model, True, "")
                self.assertIn("VLMRUN_API_KEY", status["models"][model])
        self.assertFalse(self.creates)
        self.assertFalse(self.decisions)

    async def test_camera_required_and_refused_model_can_be_disabled(self):
        self.camera.muted = True
        self.vision.refresh_camera()
        result = await self.vision.configure("hands", True, "")
        self.assertIn("error", result)
        self.assertFalse(self.creates)
        self.camera.muted = False
        self.vision.refresh_camera()
        await self.vision.configure("caption", True, "")
        self.frame()
        async with ceil_timeout(4):
            while (packet := await self.packets.get()).get("state") != "error":
                pass
        self.assertIn("VLM Run", packet["error"])
        snapshot = json.loads(self.attributes.await_args.args[0][MODELS_ATTRIBUTE])
        self.assertEqual(snapshot["models"]["caption"]["state"], "error")
        self.assertIsNone(self.vision.capture)
        await self.vision.configure("caption", False, "")
        self.assertEqual(self.vision.status()["models"], {})

    async def test_agent_highlight_targets_share_one_prompt_and_connection(self):
        ctx = SimpleNamespace(userdata=self.vision)
        await set_video_model(ctx, "highlight", True, "cars and street signs")
        status = await set_video_model(
            ctx, "highlight", True, highlight_targets=[" cars ", "street signs"]
        )
        expected = "cars, street signs"
        self.assertEqual(status["inputs"]["highlight"], expected)
        snapshot = json.loads(self.attributes.await_args.args[0][MODELS_ATTRIBUTE])
        self.assertEqual(snapshot["models"]["highlight"]["prompt"], expected)
        self.frame()
        await asyncio.wait_for(self.received.get(), 3)
        self.assertEqual(len(self.creates), 1)
        self.assertEqual(self.creates[0]["prompt"], expected)

        await set_video_model(
            ctx, "highlight", True, highlight_targets=["black and white dogs", "buses"]
        )
        self.frame()
        await asyncio.wait_for(self.received.get(), 3)
        self.assertEqual(len(self.creates), 2)
        self.assertEqual(self.creates[-1]["prompt"], "black and white dogs, buses")

    async def test_only_highlight_formats_spoken_lists(self):
        ctx = SimpleNamespace(userdata=SimpleNamespace(configure=AsyncMock()))
        for spoken in (
            "cars, trucks, and street signs",
            "cars and trucks and street signs",
        ):
            await set_video_model(ctx, "highlight", True, spoken)
            ctx.userdata.configure.assert_awaited_with(
                "highlight", True, "cars, trucks, street signs"
            )
        for model, text in (
            ("caption", "Describe the cars and street signs."),
            ("decision", "Are cars and street signs visible?"),
        ):
            await set_video_model(ctx, model, True, text)
            ctx.userdata.configure.assert_awaited_with(model, True, text)

    async def test_ui_and_agent_share_one_run_and_prompt(self):
        def command(
            model="highlight", enabled=True, prompt="cup", track="cam", caller="caller"
        ):
            return rtc.RpcInvocationData(
                "req",
                caller,
                json.dumps(
                    {
                        "track": track,
                        "model": model,
                        "enabled": enabled,
                        "prompt": prompt,
                    }
                ),
                5,
            )

        handler = self.vision.room.local_participant.register_rpc_method.call_args.args[
            1
        ]
        for invalid in (
            command(caller="other"),
            command(track="old"),
            command(model="invalid"),
            command(enabled="yes"),
            command(prompt=""),
        ):
            with self.assertRaises(rtc.RpcError):
                await handler(invalid)
        with self.assertRaises(rtc.RpcError):
            await handler(
                rtc.RpcInvocationData(
                    "req", "caller", json.dumps({"track": "cam", "speed": 2}), 5
                )
            )
        self.assertFalse(self.creates)
        await handler(command())
        self.assertEqual(self.vision.status()["models"], {"highlight": "active"})
        await self.vision.configure("highlight", True, "person")
        snapshot = json.loads(self.attributes.await_args.args[0][MODELS_ATTRIBUTE])
        self.assertEqual(snapshot["models"]["highlight"]["prompt"], "person")
        self.attributes.reset_mock()
        self.vision.resync_camera()
        await asyncio.sleep(0)
        refreshed = json.loads(self.attributes.await_args.args[0][MODELS_ATTRIBUTE])
        self.assertEqual(refreshed, snapshot)
        await handler(command(enabled=False))
        snapshot = json.loads(self.attributes.await_args.args[0][MODELS_ATTRIBUTE])
        self.assertFalse(snapshot["models"])

    async def test_catalog_before_sharing_and_switch_to_screen(self):
        caller = SimpleNamespace(
            identity="caller",
            kind=rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD,
            track_publications={},
        )
        room = Mock(remote_participants={"caller": caller})
        attributes = room.local_participant.set_attributes = AsyncMock()
        room.local_participant.send_text = AsyncMock()
        # A new room advertises the catalog even if the caller joins without video.
        vision = CameraVision(room)
        vision.start()
        self.addAsyncCleanup(vision.aclose)
        await asyncio.sleep(0)
        snapshot = json.loads(attributes.await_args.args[0][MODELS_ATTRIBUTE])
        self.assertEqual(snapshot, {"track": "", "catalog": MODELS, "models": {}})
        # The panel renders each group in the order received from the agent.
        self.assertEqual(
            [spec["label"] for spec in snapshot["catalog"].values()],
            [
                "Realtime decision",
                "Highlight",
                "Caption",
                "Embedding Gemma 2",
                "Object Detection",
                "Object Mask",
                "Body Pose",
                "Hand Pose",
                "Text Recognition",
            ],
        )

        screen = Mock(
            kind=rtc.TrackKind.KIND_VIDEO,
            source=rtc.TrackSource.SOURCE_SCREENSHARE,
            muted=False,
            subscribed=True,
            track=Mock(sid="screen"),
        )
        caller.track_publications["screen"] = screen
        vision.refresh_camera()
        await vision.configure("objects", True, "")
        snapshot = json.loads(attributes.await_args.args[0][MODELS_ATTRIBUTE])
        self.assertEqual(snapshot["track"], "screen")
        self.assertEqual(snapshot["models"]["objects"]["state"], "active")

        self.frame()
        await asyncio.wait_for(self.received.get(), 3)
        caller.track_publications["cam"] = self.camera
        vision.refresh_camera()
        await asyncio.wait_for(self.closed.get(), timeout=3)
        snapshot = json.loads(attributes.await_args.args[0][MODELS_ATTRIBUTE])
        self.assertEqual(snapshot, {"track": "cam", "catalog": MODELS, "models": {}})

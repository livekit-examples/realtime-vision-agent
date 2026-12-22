"""Run one LiveKit VLM Run plugin instance per enabled video model."""

import json
import math
import os
import time
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from typing import Literal

import aiohttp
from livekit.agents import APIConnectOptions, APIError, llm
from livekit.plugins import vlmrun

Model = Literal[
    "objects",
    "body",
    "hands",
    "text",
    "segments",
    "highlight",
    "caption",
    "embedding",
    "decision",
]
MODELS = json.loads(Path(__file__).with_name("video_models.json").read_text())
GATEWAY = "https://gateway.vlm.run"
VECTOR_FORMAT = {"dimensions": 768, "encoding_format": "base64"}
DEFAULT_FPS = 8
# Retrying a dropped frame would delay every newer sample on this model.
FRAME_OPTIONS = APIConnectOptions(timeout=15, max_retry=0)


@dataclass
class ModelRate:
    model: Model
    requested: float = DEFAULT_FPS
    maximum: float = field(init=False)
    source: str = field(init=False)
    samples: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.maximum = MODELS[self.model]["maxFps"]
        self.source = "estimating" if self.model == "decision" else "catalog"

    @property
    def target(self) -> float:
        return min(self.requested, self.maximum)

    @staticmethod
    def dial_maximum(fps: float) -> float:
        if fps >= 2:
            return math.floor(fps)
        # Slow reads still need a useful dial below one frame per second.
        scale = 10 if fps >= 0.1 else 100
        return math.floor(fps * scale) / scale or fps

    def observe(self, latency_ms: float) -> bool:
        # Calibrate System One using sequential calls, excluding time between samples.
        if self.source != "estimating" or latency_ms <= 0:
            return False
        self.samples.append(latency_ms)
        if len(self.samples) < 5:
            return False
        self.maximum = min(self.maximum, self.dial_maximum(1000 / median(self.samples)))
        self.source = "measured"
        return True


@dataclass
class FrameResult:
    content: dict | str
    latency_ms: float


class GatewayError(Exception):
    pass


def api_key() -> str:
    # VLM Run accepts this anonymous key on public models.
    return os.getenv("VLMRUN_API_KEY") or "vlmrun"


def checked_vector(vector: object) -> str:
    # Each group of three float32 values occupies 16 base64 characters.
    if (
        not isinstance(vector, str)
        or len(vector) != VECTOR_FORMAT["dimensions"] * 16 // 3
    ):
        raise GatewayError("VLM Run returned an invalid embedding.")
    return vector


async def embed_text(query: str) -> str:
    """Text-only searches use the embeddings endpoint. The vision LLM requires an image."""
    async with (
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as client,
        client.post(
            f"{GATEWAY}/openai/embeddings",
            headers={"Authorization": f"Bearer {api_key()}"},
            json={"model": MODELS["embedding"]["id"], "input": query, **VECTOR_FORMAT},
        ) as response,
    ):
        response.raise_for_status()
        data = await response.json()
    return checked_vector(data["data"][0]["embedding"])


def _decision_body(body: dict) -> str:
    # Agents 1.9.7 puts evaluate(input=...) in the text-only state field.
    # System One needs the JPEG in content. This serializer is scoped to
    # the decision client and uses only the image belonging to this request.
    image = {"url": body["state"], "detail": "low"}
    return json.dumps(
        {
            **body,
            "state": "Answer the question using the current video frame.",
            "content": [{"type": "image_url", "image_url": image}],
        }
    )


@asynccontextmanager
async def open_model(model: Model) -> AsyncIterator[vlmrun.LLM | vlmrun.DecisionModel]:
    key = api_key()
    spec = MODELS[model]
    if model in ("decision", "caption") and key == "vlmrun":
        raise GatewayError(f"Set VLMRUN_API_KEY on the agent to use {spec['label']}.")
    if model == "decision":
        async with (
            aiohttp.ClientSession(json_serialize=_decision_body) as http,
            aclosing(
                vlmrun.DecisionModel(
                    model=spec["id"], api_key=key, base_url=GATEWAY, http_session=http
                )
            ) as decisions,
        ):
            yield decisions
        return

    async with (
        aiohttp.ClientSession() as http,
        vlmrun.LLM(
            model=spec["id"],
            api_key=key,
            base_url=GATEWAY,
            http_session=http,
            max_tokens=48 if model == "caption" else None,
        ) as vision,
    ):
        yield vision


async def _vision_result(
    client: vlmrun.LLM, model: Model, prompt: str, image: str
) -> dict | str | None:
    # A fresh context keeps prompts independent and never reuses a previous frame.
    ctx = llm.ChatContext.empty()
    if prompt:
        ctx.add_message(role="system", content=prompt)
    ctx.add_message(role="user", content=[llm.ImageContent(image=image)])
    for attempt in range(2):
        try:
            reply = await client.chat(
                chat_ctx=ctx, conn_options=FRAME_OPTIONS
            ).collect()
            break
        except APIError as exc:
            body = exc.body if isinstance(exc.body, dict) else {}
            if body.get("frame") is not None or "frame dropped:" in exc.message:
                return None
            # A cold model can ask the plugin to wait before opening again.
            if attempt or not exc.retryable:
                raise
    if model == "caption":
        return reply.text
    try:
        content = json.loads(reply.text)
    except ValueError as exc:
        raise GatewayError("VLM Run returned invalid frame content.") from exc
    if not isinstance(content, dict) or not isinstance(content.get("object"), str):
        raise GatewayError("VLM Run returned invalid frame content.")
    if model == "embedding":
        if content["object"] != "img.embed.vector":
            raise GatewayError("VLM Run returned an unexpected embedding type.")
        checked_vector(content.get("embedding"))
    return content


async def predict(
    client: vlmrun.LLM | vlmrun.DecisionModel, model: Model, prompt: str, image: str
) -> FrameResult | None:
    start = time.monotonic()
    if isinstance(client, vlmrun.DecisionModel):
        reply = await client.evaluate(
            input=image,
            decisions={"check": llm.Probability(prompt)},
            conn_options=FRAME_OPTIONS,
        )
        result = reply.results.get("check")
        if not isinstance(result, llm.ProbabilityResult):
            raise GatewayError("VLM Run returned an invalid yes/no probability.")
        content = {
            "question": prompt,
            "answer": "Yes" if result.value >= 0.5 else "No",
            "probability_yes": result.value,
        }
    else:
        content = await _vision_result(client, model, prompt, image)
        if content is None:
            return None
    return FrameResult(content, (time.monotonic() - start) * 1000)

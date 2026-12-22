# Video worker

This worker uses LiveKit Agents 1.9.7 and the [VLM Run plugin](https://pypi.org/project/livekit-plugins-vlmrun/1.9.7/). Use the [local setup](../README.md#run-the-worker-locally) to develop or the [LiveKit Cloud guide](../docs/livekit-cloud.md) to deploy. Run `lk` and `uv` commands from this directory.

## How a turn works

1. The [web token endpoint](../web/app/api/token/route.ts) dispatches `vision-agent` with `vision-queue` metadata. [`agent.py`](src/agent.py) creates the shared room session and connects the assistant to the current publisher.
2. [`turn_queue.py`](src/turn_queue.py) assigns turns in arrival order. It verifies the participant and turn ID before acting on source selections or a request to pass. A new turn starts DW English once. Leaving, passing, or timing out closes the active models and revokes publishing permissions before handoff.
3. [`live_tv.py`](src/live_tv.py) decodes an allowed HTTPS playlist and publishes a video-only track. The browser sends a feed name. All playlist and segment URLs are resolved by the worker. To change the picker, edit `FEEDS` and update [the feed tests](tests/test_live_tv.py).
4. [`vision.py`](src/vision.py) samples the published track, shares a JPEG across models due for the same frame, and announces model state through `vision.models`. [`vlm.py`](src/vlm.py) runs the plugin on the same JPEG. Each result carries the sample’s ID so the browser can pair it with the correct frame.
5. [`caption_memory.py`](src/caption_memory.py) stores searchable captions in local SQLite. Each public turn clears the room's previous captions. Set `VISION_MEMORY_DB` to override the default path. The browser keeps its own temporary frame search index.

## Models

[`video_models.json`](src/video_models.json) controls display order, provider IDs, prompts, and FPS ceilings. Each enabled model processes one frame at a time. Models run concurrently and skip frames while busy. Actual rates depend on source FPS, inference time, and gateway limits.

- `vlmrun.LLM` opens a realtime WebSocket on the first frame and reuses it for subsequent frames. The plugin handles connection renewal, frame matching, and gateway pacing.
- Realtime decision uses `vlmrun.DecisionModel` with a probability question. In 1.9.7 the plugin sends System One requests over HTTP and accepts text input. A dedicated request serializer attaches each JPEG as an image part.
- Frame search uses the plugin for image embeddings and the gateway’s HTTP embeddings endpoint for text queries. Both use 768-dimensional base64 vectors.

| Model | Try it |
| --- | --- |
| Realtime decision | Ask “Is there a person on screen?” |
| Highlight | Enter `cars, street signs` or say “Highlight cars and street signs.” |
| Caption | Describe each sampled scene and ask about earlier observations during the turn. |
| Embedding Gemma 2 | Start indexing, then type a description into **Search frames**. |
| Object Detection and Object Mask | Compare boxes with segmentation masks. |
| Body Pose and Hand Pose | Track body or hand joints. |
| Text Recognition | Read text visible in the video. |

## Tests

```sh
uv sync --locked
uv run ruff check
uv run ruff format --check
uv run pytest -q
```

## Conversation simulations

[`scenarios.yaml`](scenarios.yaml) checks the assistant’s replies and tool calls. These simulations use Cloud inference. For playback and queue behavior, use the [two-tab check](../docs/livekit-cloud.md#5-verify-the-complete-flow).

```sh
lk agent simulate text --user-auth --scenarios scenarios.yaml --yes
```

The [simulation workflow](../.github/workflows/simulations.yml) is opt-in. To run it on pushes to `main` and manual dispatch, set repository variable `RUN_LIVEKIT_SIMULATIONS=true` and add `LIVEKIT_URL`, `LIVEKIT_API_KEY`, and `LIVEKIT_API_SECRET` as Actions secrets. The ordinary [checks](../.github/workflows/checks.yml) need no provider credentials.

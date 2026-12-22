# Realtime Video Agent

Watch a public video feed together and control nine vision models by voice or text. Try **“Highlight cars and street signs”**, ask **“Is a person visible?”**, or start **Caption** and ask when something appeared. The [LiveKit](https://livekit.io/) agent publishes the video, manages turns, and sends sampled frames to [VLM Run](https://docs.vlm.run/gateway/realtime). The Next.js app draws the results and shows the queue.

**[Run on LiveKit Cloud](docs/livekit-cloud.md)** · [Run the worker locally](#run-the-worker-locally) · [Agent internals](agent/README.md) · [Web app and configuration](web/README.md)

## Try a turn

1. Choose **Voice** or **Text** and click **Join queue**. The spinner stays visible until you see your queue position or **Your turn**.
2. DW English starts automatically at the beginning of each 60-second turn. Switch to Giant Panda Cam, Seattle U District Cam, or Penguin Cam. To stop playback, select the active feed again or tap the stop button on mobile. Playback stays off until you select a feed or the next turn starts.
3. Open **Video models** or use chat. In voice mode, turn on the microphone to speak. Try **Highlight** with `cars, street signs`, or send **Realtime decision** a yes/no question. Active models move to the top. Adjust each model’s target frame rate independently.
4. Use **Synced frames** for results drawn on the exact sampled frame. **Live video** favors smooth motion. Select **Pass turn** to stay and watch, then **Join queue again** for another turn.

Everyone in the room can see the shared video, results, and chat and hear an enabled microphone. The microphone starts off. Visitors cannot publish camera or desktop video or enter arbitrary stream URLs. Third-party streams can go offline or replay recorded footage.

## Project layout

| Directory | Responsibility |
| --- | --- |
| [`agent/`](agent/) | Python worker, public feeds, turn queue, model sessions, caption memory, Docker image, and tests |
| [`web/`](web/) | Next.js frontend, server-side room tokens, video overlays, local frame search, and tests |

Use one LiveKit Cloud project for both parts. The [Cloud guide](docs/livekit-cloud.md) walks through deploying the worker and running the web app locally against it. The web app runs separately from the worker.

## Run the worker locally

Use this workflow to edit Python code while LiveKit Cloud handles the room. You need a [LiveKit Cloud project](https://cloud.livekit.io/), the [LiveKit CLI](https://docs.livekit.io/intro/basics/cli/), [uv](https://docs.astral.sh/uv/), Node.js 26, and pnpm 9.15.9. Use a [VLM Run key](https://docs.vlm.run/gateway/realtime) for the full catalog. Caption and Realtime decision require one.

### 1. Prepare the checkout

```sh
git clone https://github.com/livekit-examples/realtime-vision-agent.git
cd realtime-vision-agent
lk cloud auth --user-auth
lk project list --user-auth
cp -n agent/.env.example agent/.env.local
cp -n web/.env.example web/.env.local
```

In both local files, fill in `LIVEKIT_URL`, `LIVEKIT_API_KEY`, and `LIVEKIT_API_SECRET` from the same project. Set `VLMRUN_API_KEY` only in `agent/.env.local`. Set `AGENT_DEPLOYMENT=dev` in `web/.env.local` for the local worker.

### 2. Start the agent in terminal one

```sh
cd agent
uv sync --locked
uv run python src/agent.py download-files
lk agent dev --user-auth --deployment dev
```

### 3. Start the web app in terminal two

From the repository root, run the following commands.

```sh
cd web
pnpm install --frozen-lockfile
pnpm dev
```

Open [localhost:3000](http://localhost:3000). Join in two tabs to try the queue and handoff. To use a deployed worker instead, clear `AGENT_DEPLOYMENT` and restart the web server.

## Checks

From the repository root, the local checks run without provider keys.

```sh
(cd agent && uv sync --locked && uv run ruff format --check && uv run ruff check && uv run pytest -q)
(cd web && pnpm install --frozen-lockfile && pnpm lint && pnpm typecheck && pnpm test && pnpm build)
```

[Conversation simulations](agent/README.md#conversation-simulations) are a separate, optional Cloud check that uses inference. Keep environment files, project bindings, and local caption databases out of commits.

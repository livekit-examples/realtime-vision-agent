# Run the video agent on LiveKit Cloud

Deploy the Python worker from `agent/`, then run the Next.js app from `web/` on your machine. A local browser is enough to exercise the full demo. No web hosting account is required.

## 1. Choose a project

Use a project where you can deploy agents and manage secrets. Obtain the **WebSocket URL**, **API key**, and **API secret** from [LiveKit Cloud](https://cloud.livekit.io/). You will use these in the Next.js server. The deployed worker receives its own LiveKit credentials from Cloud.

Install the [LiveKit CLI](https://docs.livekit.io/intro/basics/cli/), Node.js 24 and pnpm 9.15.9. The commands below use the `--user-auth` option available in CLI 2.20.2. The worker image includes Python 3.14 and uv.

```sh
git clone https://github.com/livekit-examples/realtime-vision-agent.git
cd realtime-vision-agent
lk cloud auth --user-auth
lk project list --user-auth
export LK_PROJECT='replace-with-your-project-name'
```

Replace the example name with the project shown by the CLI. Keep this shell open. If you have already cloned the repo, start at the sign-in command from the repository root.

## 2. Give the worker its inference key

```sh
cd agent
cp -n .env.cloud.example .env.cloud
```

Edit `agent/.env.cloud` and set `VLMRUN_API_KEY` to your [VLM Run](https://docs.vlm.run/gateway/realtime) key. Only this file goes to the CLI as a secrets file. Leave the three `LIVEKIT_*` credentials out of it. Keep both `.env.cloud` and `.env.local` private.

The worker uses LiveKit Inference for the conversation and VLM Run for vision. A successful video stream does not verify access to a model. Check your provider accounts before opening the demo to visitors.

## 3. Deploy from the agent directory

Choose one path. Run these commands inside `agent/` so the build uses the included [Dockerfile](../agent/Dockerfile).

### First deployment in a new project

```sh
lk agent create --user-auth --project "$LK_PROJECT" --secrets-file .env.cloud
```

Choose a region when prompted. This creates and deploys the agent and writes `agent/livekit.toml`. Keep that file locally for subsequent commands. Its Cloud resource ID is distinct from the dispatch name `vision-agent` used by the code.

### Use an existing deployment

If the project already has this agent and this checkout lacks `livekit.toml`, link the checkout to its existing agent ID first. Get the ID from the project's Agents page. Creating a second worker with the same dispatch name can route visitors to different versions.

```sh
lk agent config --user-auth --project "$LK_PROJECT" --id 'CA_REPLACE_WITH_EXISTING_ID'
```

Review the generated binding before deploying. For a code-only update, keep the existing secrets.

```sh
lk agent deploy --user-auth --deployment production
```

If you also need to set or rotate the VLM Run key, use `lk agent update-secrets --user-auth --secrets-file .env.cloud`. Updating secrets restarts the worker.

### Check the rollout

```sh
lk agent status --user-auth
lk agent logs --user-auth --deployment production
```

Wait for **Running** on the intended version. Use Ctrl+C to stop following logs. For future code updates, run `lk agent deploy --user-auth --deployment production` from the same bound directory.

## 4. Connect the local web app

In a second terminal at the repository root, prepare the local environment.

```sh
cd web
cp -n .env.example .env.local
```

Fill in `web/.env.local` using the project from step 1.

```dotenv
LIVEKIT_URL=wss://YOUR_PROJECT.livekit.cloud
LIVEKIT_API_KEY=YOUR_PROJECT_API_KEY
LIVEKIT_API_SECRET=YOUR_PROJECT_API_SECRET
AGENT_DEPLOYMENT=
```

Leave `AGENT_DEPLOYMENT` empty for the production worker. Leave `VISION_ROOM_NAME` empty for the default room, or set a unique value for an isolated smoke test. Never add the VLM Run key to the frontend. The LiveKit secret is used only by the server's [token endpoint](../web/app/api/token/route.ts).

```sh
pnpm install --frozen-lockfile
pnpm dev
```

Open [http://localhost:3000](http://localhost:3000). The worker deployment and the web server have separate lifecycles. Restart the web server after changing its environment.

## 5. Verify the complete flow

1. Choose **Text** and click **Join queue**. Once the worker grants your turn, DW English should play without a click on a feed.
2. Start **Highlight** with `people, cars` or **Caption**. Check the active model, frame rate, and result. **Synced frames** displays an overlay on its matching frame.
3. Open a second tab in **Voice** mode and join. Confirm a queue position appears. Stop video in the first tab. It should stay off until you choose another feed or pass the turn.
4. Select **Pass turn**. DW English should start for the second tab with its microphone off. Turn the mic on to try **“Highlight cars and street signs.”** Use **Join queue again** in the first tab to rejoin.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Join fails before entering the room | The Next.js server needs all three LiveKit values. Use `pnpm dev` for local testing. A production build restricts token issuance by default. |
| Stuck joining or no queue updates | Check `lk agent status --user-auth`, then worker logs. Verify that the web credentials and agent belong to the same project, and that the deployment value is empty for production. |
| Viewers land in different rooms | Match `VISION_ROOM_NAME` and deployment settings across web servers. Test with a fresh room name after a rollout if an existing room still has an older worker. |
| Video plays but chat or the mic is disabled | Only the current publisher can interact while a video is playing. Text mode keeps microphone publishing off. |
| Feed unavailable | Switch feeds or retry. The worker only opens the four configured HTTPS playlists. |
| Caption or Realtime decision fails | Verify the Cloud agent has `VLMRUN_API_KEY`, check provider access, and inspect the worker logs. Editing `web/.env.local` cannot update a worker secret. |

See LiveKit's [authentication guide](https://docs.livekit.io/reference/developer-tools/livekit-cli/auth/), [deployment commands](https://docs.livekit.io/reference/developer-tools/livekit-cli/agent/deployment/), [build guide](https://docs.livekit.io/deploy/agents/builds/), and [agent secrets](https://docs.livekit.io/deploy/agents/secrets/) for provider-specific details.

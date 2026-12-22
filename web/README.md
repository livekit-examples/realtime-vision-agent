# Video frontend

The Next.js app serves both the room UI and the [token endpoint](app/api/token/route.ts). Use Node.js 26 and pnpm 9.15.9. Run from this directory.

```sh
cp -n .env.example .env.local
pnpm install --frozen-lockfile
```

Set the required values below, then run `pnpm dev` and open [localhost:3000](http://localhost:3000). Pair it with the [local worker](../README.md#run-the-worker-locally) or [LiveKit Cloud](../docs/livekit-cloud.md).

## Server environment

| Variable                                | When to set it                                                                                             |
| --------------------------------------- | ---------------------------------------------------------------------------------------------------------- |
| `LIVEKIT_URL`                           | Required. The WebSocket URL for the worker's project.                                                      |
| `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | Required. The Next.js server signs viewer tokens for this project. Keep both out of browser code.          |
| `AGENT_DEPLOYMENT`                      | Empty for the deployed production worker. Use `dev` for `lk agent dev --deployment dev`.                   |
| `VISION_ROOM_NAME`                      | Optional. Use a unique name to isolate a demo. Otherwise the room is shared by environment and deployment. |
| `VISION_ADMIN_LINK_SHA256`              | Optional. Enables private, unlimited admin turns.                                                          |
| `LIVEKIT_TOKEN_AUTH`                    | Leave empty locally. The production token endpoint is disabled by default.                                 |

Restart the server after environment changes. Never set `NEXT_PUBLIC_` prefixes on credentials. `VLMRUN_API_KEY` belongs on the Python worker only.

## Where to make changes

- [Welcome view](components/app/welcome-view.tsx) and [view controller](components/app/view-controller.tsx) handle mode selection, joining, and retry.
- [Turn status](components/app/vision/turn.ts) translates the worker's queue updates into UI states. [Vision session](components/app/vision/vision-session.tsx) applies permissions and source changes.
- [Model panel](components/app/vision/model-panel.tsx) reads the [worker catalog](../agent/src/video_models.json) in order and groups active models first.
- [Video preview](components/app/vision/video-preview.tsx) renders live video or matched frames. [Frame search](components/app/vision/frame-search.tsx) searches a temporary browser index for the current turn.

## Optional admin access

An admin waits in the same queue and can stay in control until passing the turn or disconnecting. An admin has the same feed and microphone restrictions as any visitor.

To generate a private link for local use, run this once in a trusted terminal.

```sh
node --input-type=module <<'JS'
import { createHash, randomUUID } from 'node:crypto';
const key = randomUUID();
console.log('VISION_ADMIN_LINK_SHA256=' + createHash('sha256').update(key).digest('hex'));
console.log('http://localhost:3000/admin#' + key);
JS
```

Put only the digest line in `web/.env.local` and restart the server. Keep the full URL private. Remove the variable to disable new admin links. Rotating the digest invalidates the old link for future token requests.

## Hosting

Use `web/` as the project root for a Next.js host. A server runtime is required for `/api/token`. No hosting project is linked in this checkout.

The current route issues tokens in development or when `IS_VERCEL_PREVIEW=true` outside production. For a Vercel production deployment, it requires `LIVEKIT_TOKEN_AUTH=public` or `vercel`. Both values enable the endpoint. If access should be restricted, configure deployment protection separately. The `vercel` setting alone does not authenticate a visitor. A local `pnpm start` without a hosting configuration serves the UI with token issuance disabled.

## Checks

```sh
pnpm lint
pnpm typecheck
pnpm test
pnpm build
```

The frontend retains the starter’s [MIT notice](LICENSE) and the [Commit Mono font license](fonts/LICENSE-FONT).

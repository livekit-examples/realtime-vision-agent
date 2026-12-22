import { AccessToken, RoomConfiguration } from 'livekit-server-sdk';
import { createHash, randomUUID, timingSafeEqual } from 'node:crypto';
import { AGENT_NAME, TEXT_MODE } from '@/lib/vision';

function validAdminLink(req: Request) {
  const expected = process.env.VISION_ADMIN_LINK_SHA256 ?? '';
  const bearer = req.headers
    .get('authorization')
    ?.match(/^Bearer ([\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12})$/i);
  if (!bearer || !/^[a-f0-9]{64}$/i.test(expected)) return false;
  const digest = createHash('sha256').update(bearer[1].toLowerCase()).digest();
  return timingSafeEqual(digest, Buffer.from(expected, 'hex'));
}

export async function POST(req: Request) {
  const mode = process.env.LIVEKIT_TOKEN_AUTH;
  const enabled =
    process.env.VERCEL_ENV === 'production'
      ? mode === 'public' || mode === 'vercel'
      : process.env.NODE_ENV === 'development' || process.env.IS_VERCEL_PREVIEW === 'true';
  if (!enabled) return new Response('Room token issuance is disabled.', { status: 403 });

  const admin = new URL(req.url).searchParams.get('admin') === '1';
  if (admin && !validAdminLink(req)) return new Response('Invalid admin link.', { status: 401 });

  const { LIVEKIT_URL: serverUrl, LIVEKIT_API_KEY, LIVEKIT_API_SECRET } = process.env;
  if (!serverUrl || !LIVEKIT_API_KEY || !LIVEKIT_API_SECRET) {
    return new Response('Configure LiveKit credentials in web/.env.local.', { status: 500 });
  }

  // Only the input mode comes from the request. The server owns dispatch, identity and grants.
  const body = await req.json().catch(() => null);
  if (!body || typeof body !== 'object') return new Response('Invalid request.', { status: 400 });
  const textOnly = body.room_config?.agents?.[0]?.metadata === TEXT_MODE;
  const deployment = process.env.AGENT_DEPLOYMENT || undefined;
  const environment = process.env.VERCEL_ENV || process.env.NODE_ENV;
  const roomName =
    process.env.VISION_ROOM_NAME || `vision-public-${environment}-${deployment || 'default'}`;
  const participantName = 'user';
  const token = new AccessToken(LIVEKIT_API_KEY, LIVEKIT_API_SECRET, {
    identity: `${admin ? 'vision_admin_' : 'voice_assistant_user_'}${randomUUID()}`,
    name: participantName,
    ttl: '15m',
    attributes: { 'vision.input': textOnly ? 'text' : 'voice' },
  });
  token.addGrant({
    room: roomName,
    roomJoin: true,
    canSubscribe: true,
    canPublish: false,
    canPublishData: false,
    canUpdateOwnMetadata: true,
    canManageAgentSession: false,
  });
  token.roomConfig = new RoomConfiguration({
    agents: [{ agentName: AGENT_NAME, deployment, metadata: 'vision-queue' }],
  });
  return Response.json(
    { serverUrl, roomName, participantName, participantToken: await token.toJwt() },
    { headers: { 'Cache-Control': 'no-store' } }
  );
}

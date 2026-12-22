// Match SLOT_SECONDS in the worker. The room's endsAt determines the actual handoff.
export const PUBLIC_TURN_SECONDS = 60;

type Turn = {
  active: string;
  id: string;
  waiting: string[];
  count: number;
  endsAt: number;
};

export function readTurn(attribute?: string): Turn | null {
  if (!attribute) return null;
  try {
    const turn = JSON.parse(attribute);
    if (
      typeof turn?.active !== 'string' ||
      typeof turn.id !== 'string' ||
      !Array.isArray(turn.waiting) ||
      !turn.waiting.every((sid: unknown) => typeof sid === 'string') ||
      !Number.isInteger(turn.count) ||
      turn.count < turn.waiting.length ||
      !Number.isFinite(turn.endsAt)
    )
      return null;
    return turn;
  } catch {
    return null;
  }
}

// The worker owns the queue. Joining a room or sending a request is not yet a grant.
export function queueStatus(turn: Turn | null, sid: string, requested: boolean) {
  if (!turn) {
    return { state: 'pending', label: requested ? 'Joining queue…' : 'Connecting to the queue…' };
  }
  if (turn.id && turn.active === sid) return { state: 'active', label: 'Your turn' };

  const position = turn.waiting.indexOf(sid) + 1;
  if (position) return { state: 'waiting', label: `Queue position ${position}` };
  if (!requested) return { state: 'watching', label: 'Watching' };

  // The worker only lists the first 512 waiting participants in a large room.
  if (turn.count > turn.waiting.length) return { state: 'waiting', label: 'In queue' };
  return { state: 'pending', label: 'Joining queue…' };
}

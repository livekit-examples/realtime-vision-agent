import { create, insert, remove, search } from '@orama/orama';

const DIMENSIONS = 768;
const MAX_FRAMES = 1500;
const MAX_PHOTO_BYTES = 96 * 1024 * 1024;

type Sample = { photo: Blob; observedAt: number };
type PartialFrame = { sample?: Sample; vector?: number[] };
export type FrameMatch = Sample & { id: string; score: number };

function decodeVector(encoded: string) {
  const bytes = atob(encoded);
  if (bytes.length !== DIMENSIONS * 4) throw new Error('Unexpected embedding size.');
  const view = new DataView(Uint8Array.from(bytes, (char) => char.charCodeAt(0)).buffer);
  const vector = Array.from({ length: DIMENSIONS }, (_, i) => view.getFloat32(i * 4, true));
  if (!vector.every(Number.isFinite) || !vector.some(Boolean)) {
    throw new Error('Invalid embedding.');
  }
  return vector;
}

function createDatabase() {
  return create({ schema: { embedding: `vector[${DIMENSIONS}]` } as const });
}

// One in-memory database per publisher turn. Keep JPEGs out of the vector search results
// until the top hits are known, so searching never copies or decodes the photo collection.
export class FrameIndex {
  private db = createDatabase();
  private pending = new Map<string, PartialFrame>();
  private photos = new Map<string, Sample>();
  private bytes = 0;
  private listeners = new Set<() => void>();

  size = () => this.photos.size;
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  addPhoto(track: string, frame: number, photo: Blob, observedAt: string) {
    const time = Date.parse(observedAt);
    if (Number.isFinite(time)) this.pair(track, frame, { sample: { photo, observedAt: time } });
  }

  addVector(track: string, frame: number, encoded: string) {
    this.pair(track, frame, { vector: decodeVector(encoded) });
  }

  drop(track: string, frame: number) {
    this.pending.delete(`${track}:${frame}`);
  }

  private pair(track: string, frame: number, part: PartialFrame) {
    const id = `${track}:${frame}`;
    if (this.photos.has(id)) return;
    const pair = { ...this.pending.get(id), ...part };
    if (!pair.sample || !pair.vector) {
      this.pending.set(id, pair);
      // Bound incomplete pairs if either LiveKit stream is lost.
      if (this.pending.size > 64) this.pending.delete(this.pending.keys().next().value!);
      return;
    }
    this.pending.delete(id);
    // Orama's built-in index and document store insert and remove synchronously.
    insert(this.db, { id, embedding: pair.vector });
    this.photos.set(id, pair.sample);
    this.bytes += pair.sample.photo.size;
    while (this.photos.size > MAX_FRAMES || this.bytes > MAX_PHOTO_BYTES) {
      const [oldest, sample] = this.photos.entries().next().value!;
      remove(this.db, oldest);
      this.photos.delete(oldest);
      this.bytes -= sample.photo.size;
    }
    this.listeners.forEach((notify) => notify());
  }

  async find(encoded: string): Promise<FrameMatch[]> {
    const { hits } = await search(this.db, {
      mode: 'vector',
      vector: { property: 'embedding', value: decodeVector(encoded) },
      similarity: 0,
      includeVectors: true,
      limit: this.photos.size,
    });
    const matches: FrameMatch[] = [];
    for (const { id, score } of hits) {
      const sample = this.photos.get(id);
      // Avoid filling the gallery with adjacent frames of the same moment.
      if (!sample || matches.some((hit) => Math.abs(hit.observedAt - sample.observedAt) < 1000))
        continue;
      matches.push({ ...sample, id, score });
      if (matches.length === 6) break;
    }
    return matches;
  }

  clear() {
    this.db = createDatabase();
    this.pending.clear();
    this.photos.clear();
    this.bytes = 0;
    this.listeners.forEach((notify) => notify());
  }
}

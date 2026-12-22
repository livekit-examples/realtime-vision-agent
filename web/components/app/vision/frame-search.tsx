import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { LoaderCircle, Search, X } from 'lucide-react';
import { Button } from '@/components/ui/button';
import type { FrameIndex, FrameMatch } from './frame-index';

const time = new Intl.DateTimeFormat(undefined, { timeStyle: 'medium' });

function FrameThumbnail({ match }: { match: FrameMatch }) {
  const [url, setUrl] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const label = time.format(match.observedAt);
  useEffect(() => {
    const src = URL.createObjectURL(match.photo);
    setUrl(src);
    return () => URL.revokeObjectURL(src);
  }, [match.photo]);
  if (!url) return null;
  return (
    <>
      <button
        type="button"
        className="bg-muted hover:ring-primary focus-visible:ring-ring relative overflow-hidden rounded-md hover:ring-2 focus-visible:ring-2"
        aria-label={`Enlarge frame at ${label}`}
        onClick={() => dialog.current?.showModal()}
      >
        {/* The source is a local JPEG blob, never an image optimization request. */}
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={url} alt="" className="aspect-video w-full object-contain" />
        <span className="absolute bottom-0 left-0 rounded-tr bg-black/75 px-1 font-mono text-[10px] text-white">
          {label}
        </span>
      </button>
      <dialog
        ref={dialog}
        aria-label={`Frame at ${label}`}
        className="bg-card text-foreground m-auto max-w-[92vw] overflow-hidden rounded-xl p-2 shadow-lg backdrop:bg-black/70"
      >
        <div className="flex items-center justify-between gap-4 pb-2 pl-2 text-sm">
          <span>
            {label} · Cosine similarity {match.score.toFixed(3)}
          </span>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label="Close frame"
            onClick={() => dialog.current?.close()}
          >
            <X />
          </Button>
        </div>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          src={url}
          alt={`Matched video frame at ${label}`}
          className="max-h-[75dvh] rounded-lg object-contain"
        />
      </dialog>
    </>
  );
}

export function FrameSearch({
  index,
  running,
  embed,
}: {
  index: FrameIndex;
  running: boolean;
  embed?: (text: string) => Promise<string>;
}) {
  const count = useSyncExternalStore(index.subscribe, index.size, index.size);
  const [query, setQuery] = useState('');
  const [matches, setMatches] = useState<FrameMatch[]>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const request = useRef(0);

  if (!running && !count) return null;
  async function submit() {
    if (!embed || !count || !query.trim() || busy) return;
    const current = ++request.current;
    setBusy(true);
    setError('');
    setMatches(undefined);
    try {
      const vector = await embed(query.trim());
      if (current !== request.current) return;
      const found = await index.find(vector);
      if (current === request.current) setMatches(found);
    } catch {
      if (current === request.current) setError('Could not search frames. Try again.');
    } finally {
      if (current === request.current) setBusy(false);
    }
  }
  return (
    <div className="space-y-2">
      <div className="text-muted-foreground flex items-center justify-between gap-1 text-xs">
        <span>
          {count.toLocaleString()} {count === 1 ? 'frame' : 'frames'} · This turn
        </span>
        {count > 0 && (
          <button
            type="button"
            className="hover:text-foreground underline underline-offset-2"
            onClick={() => {
              request.current++;
              index.clear();
              setError('');
              setBusy(false);
              setQuery('');
              setMatches(undefined);
            }}
          >
            Clear frames
          </button>
        )}
      </div>
      <form
        role="search"
        aria-label="Search frames"
        className="flex gap-1.5"
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
      >
        <input
          type="search"
          aria-label="Search frames"
          className="border-input focus-visible:ring-ring min-w-0 flex-1 rounded-lg border bg-transparent px-2.5 text-sm focus-visible:ring-2"
          value={query}
          placeholder="Search frames…"
          maxLength={500}
          onChange={(event) => {
            setQuery(event.target.value);
            setMatches(undefined);
            setError('');
          }}
          disabled={busy}
        />
        <Button
          type="submit"
          size="icon"
          aria-label="Find matching frames"
          disabled={!embed || !count || !query.trim() || busy}
        >
          {busy ? <LoaderCircle className="motion-safe:animate-spin" /> : <Search />}
        </Button>
      </form>
      {!embed && count > 0 && (
        <p className="text-muted-foreground text-xs">Share video to search this turn’s frames.</p>
      )}
      {error && (
        <p role="alert" className="text-destructive text-xs">
          {error}
        </p>
      )}
      {matches && (
        <div className="space-y-1.5">
          <p role="status" className="text-muted-foreground text-xs">
            {matches.length ? 'Closest frames' : 'No matching frames.'}
          </p>
          <div className="grid grid-cols-2 gap-1.5">
            {matches.map((match) => (
              <FrameThumbnail key={match.id} match={match} />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

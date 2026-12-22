import { useEffect, useState } from 'react';
import { LoaderCircle, ScanEye } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { REPOSITORY_URL } from '@/lib/vision';
import { PUBLIC_TURN_SECONDS } from './vision/turn';

interface WelcomeViewProps {
  admin?: boolean;
  joining: boolean;
  textOnly: boolean;
  onTextOnlyChange: (value: boolean) => void;
  onStartCall: () => void;
}

export const WelcomeView = ({
  admin,
  joining,
  textOnly,
  onTextOnlyChange,
  onStartCall,
}: WelcomeViewProps) => {
  // The server renders these controls before React can accept a click.
  const [ready, setReady] = useState(false);
  useEffect(() => setReady(true), []);
  const busy = !ready || joining;
  const pendingLabel = !ready ? 'Loading…' : 'Joining queue…';
  return (
    <div>
      <section className="bg-background flex flex-col items-center justify-center text-center">
        <ScanEye aria-hidden className="mb-4 size-16 stroke-[1.5]" />
        <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">Realtime Video Agent</h1>
        <p className="text-muted-foreground mx-auto mt-2 max-w-sm px-3 text-sm">
          {admin
            ? 'Join the queue for an unlimited admin turn.'
            : `Watch together and take a ${PUBLIC_TURN_SECONDS}-second turn.`}{' '}
          DW English starts automatically. You can switch feeds. Everyone sees the video, chat, and
          results and can hear you if you turn on your microphone.
        </p>
        <div
          role="group"
          aria-label="Session mode"
          className="bg-muted mt-5 inline-flex gap-1 rounded-full p-1"
        >
          {['Voice', 'Text'].map((mode) => (
            <Button
              key={mode}
              disabled={busy}
              size="sm"
              className="rounded-full px-5"
              variant={textOnly === (mode === 'Text') ? 'outline' : 'ghost'}
              aria-pressed={textOnly === (mode === 'Text')}
              onClick={() => onTextOnlyChange(mode === 'Text')}
            >
              {mode}
            </Button>
          ))}
        </div>

        <Button
          size="lg"
          onClick={onStartCall}
          disabled={busy}
          aria-busy={busy}
          className="mt-6 w-64 rounded-full font-mono text-xs font-bold tracking-wider uppercase disabled:opacity-100"
        >
          {busy && <LoaderCircle aria-hidden className="size-4 motion-safe:animate-spin" />}
          {busy ? pendingLabel : 'Join queue'}
        </Button>
        <span role="status" className="sr-only">
          {busy && pendingLabel}
        </span>
      </section>

      <div className="fixed bottom-5 left-0 flex w-full items-center justify-center">
        <p className="text-muted-foreground max-w-prose pt-1 text-xs leading-5 font-normal text-pretty md:text-sm">
          Learn how to run this{' '}
          <a
            target="_blank"
            rel="noopener noreferrer"
            href={`${REPOSITORY_URL}#readme`}
            className="underline"
          >
            video agent
          </a>
          .
        </p>
      </div>
    </div>
  );
};

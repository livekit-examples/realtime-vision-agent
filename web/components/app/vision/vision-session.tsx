'use client';

import { useEffect, useMemo, useState } from 'react';
import { Track } from 'livekit-client';
import { ChevronDown, LoaderCircle, ScanEye, Square, Tv } from 'lucide-react';
import { toast } from 'sonner';
import {
  useAgent,
  useLocalParticipant,
  useLocalParticipantPermissions,
  useSessionContext,
  useSessionMessages,
  useTracks,
} from '@livekit/components-react';
import { AgentChatTranscript } from '@/components/agents-ui/agent-chat-transcript';
import { AgentControlBar } from '@/components/agents-ui/agent-control-bar';
import { AgentDisconnectButton } from '@/components/agents-ui/agent-disconnect-button';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/shadcn/utils';
import { FrameIndex } from './frame-index';
import { FrameSearch } from './frame-search';
import { InferenceRates } from './inference-rates';
import { IosAudioOutput, isIosDevice } from './ios-audio-output';
import { ModelPanel, readSnapshot } from './model-panel';
import { PUBLIC_TURN_SECONDS, queueStatus, readTurn } from './turn';
import { VideoPreview } from './video-preview';

export function VisionSession({ textOnly }: { textOnly: boolean }) {
  const session = useSessionContext();
  const { messages } = useSessionMessages(session);
  const agent = useAgent(session);
  const { localParticipant, microphoneTrack, isMicrophoneEnabled } = useLocalParticipant();
  const turnAttribute = agent.attributes?.['vision.turn'];
  const turn = useMemo(() => readTurn(turnAttribute), [turnAttribute]);
  const permissions = useLocalParticipantPermissions();
  const [requestedTurn, setRequestedTurn] = useState(true);
  const queue = queueStatus(turn, localParticipant.sid, requestedTurn);
  const myTurn = queue.state === 'active';
  const joiningQueue = queue.state === 'pending';
  const turnId = turn?.id ?? '';
  // The index survives model stops, preview switches and source changes within a turn.
  const frameIndex = useMemo(
    () => (myTurn && turnId ? new FrameIndex() : undefined),
    [myTurn, turnId]
  );
  const [syncedPublisherTurn, setSyncedPublisherTurn] = useState<string | null>(null);
  const synced = !myTurn || syncedPublisherTurn === turnId;
  useEffect(() => {
    if (myTurn) setRequestedTurn(false);
  }, [myTurn]);
  const awaitingConfirmation = joiningQueue && !!turn;
  useEffect(() => {
    if (!awaitingConfirmation) return;
    const timeout = setTimeout(() => {
      setRequestedTurn(false);
      toast.error('Could not confirm your queue position. Try joining again.');
    }, 15_000);
    return () => clearTimeout(timeout);
  }, [awaitingConfirmation]);

  async function rejoinQueue() {
    setRequestedTurn(true);
    try {
      await localParticipant.setAttributes({ 'vision.queueRequest': crypto.randomUUID() });
    } catch {
      setRequestedTurn(false);
      toast.error('Could not join the queue. Try again.');
    }
  }

  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!turn?.endsAt) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 250);
    return () => clearInterval(timer);
  }, [turn?.endsAt]);
  const remaining = Math.min(
    PUBLIC_TURN_SECONDS,
    Math.max(0, Math.ceil(((turn?.endsAt ?? 0) - now) / 1000))
  );
  const attribute = agent.attributes?.['vision.models'];
  const snapshot = useMemo(() => readSnapshot(attribute), [attribute]);
  const tracks = useTracks([Track.Source.Camera]);
  // Only render the track announced by the agent for this feed.
  const shown = tracks.find(
    (ref) =>
      !!turn?.active &&
      ref.participant.identity === agent.identity &&
      ref.publication.trackSid === snapshot?.track &&
      !ref.publication.isMuted
  );
  const publication = shown?.publication;
  const track = publication?.trackSid;
  const canInteract = Boolean(
    myTurn && session.isConnected && permissions?.canPublishData && track
  );
  const canUseMic = canInteract && !textOnly;
  useEffect(() => {
    const mic = localParticipant.getTrackPublication(Track.Source.Microphone)?.audioTrack;
    if (!canUseMic && mic) {
      // Release the device even if the user previously muted this publication.
      mic.stop();
      void localParticipant.unpublishTrack(mic).catch(() => {});
    }
  }, [canUseMic, localParticipant, microphoneTrack, isMicrophoneEnabled]);

  const [chatOpen, setChatOpen] = useState(textOnly);
  const [modelsExpanded, setModelsExpanded] = useState(false);
  const [rates] = useState(() => new InferenceRates());
  useEffect(() => {
    rates.reset();
  }, [track, agent.identity, rates]);
  const activeModels = Object.entries(snapshot?.track === track ? (snapshot?.models ?? {}) : {})
    .filter(([, run]) => run.state === 'active')
    .sort(([a], [b]) => a.localeCompare(b));
  const modelNames = synced ? activeModels.map(([name]) => name).join(',') : '';
  const previewKey = JSON.stringify([
    track,
    agent.identity,
    turnId,
    synced,
    synced && activeModels.map(([name, run]) => [name, run.prompt]),
  ]);
  const sources = snapshot?.sources ?? [];
  const selected = snapshot?.selected ?? '';
  const pending = !!selected && !track;
  async function toggle(source: string) {
    if (!myTurn || !sources.includes(source)) return;
    const name = source === selected ? '' : source;
    try {
      await localParticipant.setAttributes({
        'vision.source': `${turnId}:${crypto.randomUUID()}:${name}`,
      });
    } catch {
      toast.error('Could not change the feed. Try again.');
    }
  }
  const sendModelCommand = (
    command: { model: string; enabled: boolean; prompt: string } | { model: string; fps: number }
  ) => {
    if (!canInteract || !agent.identity || !track) throw new Error('Waiting for the video source.');
    return localParticipant.performRpc({
      destinationIdentity: agent.identity,
      method: 'vision.configure',
      payload: JSON.stringify({ track, ...command }),
    });
  };

  return (
    <section className="bg-background fixed inset-0 flex flex-col px-2 pt-[calc(env(safe-area-inset-top)+2.5rem)] pb-[max(.5rem,env(safe-area-inset-bottom))] sm:px-6 md:pt-20 md:pb-8">
      <div className="mx-auto flex min-h-0 w-full max-w-5xl flex-1 flex-col">
        <header className="mb-2 flex shrink-0 items-baseline justify-between gap-3 md:mb-4">
          <h1 className="text-xl font-semibold tracking-tight sm:text-3xl">Realtime Video Agent</h1>
          <div className="flex items-center gap-2">
            {isIosDevice() && (
              <IosAudioOutput canUseMic={canUseMic} micOn={canUseMic && isMicrophoneEnabled} />
            )}
            <span
              role="status"
              className="text-muted-foreground flex items-center gap-2 font-mono text-[10px] tracking-wider uppercase"
            >
              <span
                className={cn('size-2 rounded-full bg-current', agent.isConnected && 'bg-primary')}
              />
              {turn && !turn.active ? 'Idle' : agent.state}
            </span>
          </div>
        </header>
        <div className="bg-muted mb-2 flex min-h-10 shrink-0 items-center gap-2 rounded-xl px-3 text-sm">
          <span role="status" className="mr-auto">
            {joiningQueue && (
              <LoaderCircle
                aria-hidden
                className="text-primary mr-2 inline-block size-4 motion-safe:animate-spin"
              />
            )}
            {queue.label}
            {turn?.active && (
              <span className="text-muted-foreground ml-2 tabular-nums">
                {turn.endsAt ? `${remaining}s left` : 'Unlimited admin turn'}
              </span>
            )}
          </span>
          {queue.state === 'watching' ? (
            <Button size="sm" variant="outline" onClick={rejoinQueue}>
              Join queue again
            </Button>
          ) : (
            turn && <span className="text-muted-foreground text-xs">{turn.count} waiting</span>
          )}
          {myTurn && turn?.id && (
            <Button
              size="sm"
              variant="outline"
              onClick={async () => {
                try {
                  await localParticipant.setAttributes({ 'vision.endTurn': turnId });
                } catch {
                  toast.error('Could not pass your turn. Try again.');
                }
              }}
            >
              Pass turn
            </Button>
          )}
        </div>
        <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto max-md:[container-type:size] md:grid md:grid-cols-[minmax(0,1fr)_19rem] md:grid-rows-[minmax(0,1fr)] md:content-stretch md:gap-4 md:overflow-hidden">
          <div className="flex min-w-0 shrink-0 flex-col gap-3 md:min-h-0">
            <div className="bg-card flex min-h-0 flex-col rounded-2xl border p-2 md:flex-1">
              {myTurn && (
                <div
                  aria-label="Video source"
                  className="flex items-center gap-1 pb-2 lg:flex-wrap lg:justify-between lg:pt-1 lg:pb-2.5"
                >
                  <label className="bg-muted relative flex min-w-0 flex-1 items-center gap-2 rounded-lg px-3 lg:hidden">
                    {pending ? (
                      <LoaderCircle className="size-4 motion-safe:animate-spin" />
                    ) : (
                      <Tv className="size-4 shrink-0" />
                    )}
                    <select
                      aria-label="Video source"
                      value={selected}
                      className="h-11 min-w-0 flex-1 appearance-none bg-transparent pr-5 text-base"
                      onChange={(event) => void toggle(event.target.value)}
                    >
                      <option value="" disabled>
                        Choose a live feed
                      </option>
                      {sources.map((name) => (
                        <option key={name}>{name}</option>
                      ))}
                    </select>
                    <ChevronDown
                      aria-hidden
                      className="pointer-events-none absolute right-3 size-4"
                    />
                  </label>
                  {sources.map((name) => (
                    <Button
                      key={name}
                      variant={selected === name ? 'secondary' : 'ghost'}
                      size="sm"
                      className="hidden gap-1.5 rounded-full px-2.5 text-xs has-[>svg]:px-2.5 lg:inline-flex"
                      aria-pressed={selected === name}
                      aria-busy={pending && selected === name}
                      onClick={() => void toggle(name)}
                    >
                      {selected === name &&
                        (pending ? (
                          <LoaderCircle className="size-3.5 motion-safe:animate-spin" />
                        ) : (
                          <Tv className="size-3.5" />
                        ))}
                      {name}
                    </Button>
                  ))}
                  {selected && (
                    <Button
                      variant="ghost"
                      size="icon"
                      className="size-11 rounded-lg lg:hidden"
                      aria-label={pending ? 'Cancel video source' : 'Stop live feed'}
                      onClick={() => void toggle(selected)}
                    >
                      {pending ? <LoaderCircle className="motion-safe:animate-spin" /> : <Square />}
                    </Button>
                  )}
                </div>
              )}
              {turn?.active && (
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-1 pb-2">
                  {myTurn ? (
                    <div
                      role="group"
                      aria-label="Your video preview"
                      className="bg-muted flex gap-1 rounded-lg p-1"
                    >
                      {(
                        [
                          ['Live video', false],
                          ['Synced frames', true],
                        ] as const
                      ).map(([label, useSync]) => (
                        <Button
                          key={label}
                          type="button"
                          size="sm"
                          variant={synced === useSync ? 'default' : 'ghost'}
                          aria-pressed={synced === useSync}
                          onClick={() => setSyncedPublisherTurn(useSync ? turnId : null)}
                        >
                          {label}
                        </Button>
                      ))}
                    </div>
                  ) : (
                    <span className="text-sm font-medium">Synced frames</span>
                  )}
                  <span className="text-muted-foreground text-xs">
                    {myTurn
                      ? 'Your preview only. Viewers always see synced frames.'
                      : 'Each frame is shown with its inference results.'}
                  </span>
                </div>
              )}
              {myTurn && snapshot?.sourceError && (
                <p role="alert" className="text-destructive px-2 pb-2 text-xs">
                  {snapshot.sourceError}
                </p>
              )}
              <div className="bg-muted/60 relative overflow-hidden rounded-xl md:flex-1">
                {shown ? (
                  <VideoPreview
                    key={previewKey}
                    synced={synced}
                    modelNames={modelNames}
                    frameIndex={frameIndex}
                    trackRef={shown}
                    agentIdentity={agent.identity}
                    rates={rates}
                  />
                ) : (
                  <div className="text-muted-foreground flex h-36 w-full flex-col items-center justify-center gap-3 bg-[radial-gradient(var(--border)_1px,transparent_1px)] bg-size-[16px_16px] md:h-full">
                    <ScanEye aria-hidden className="size-9 stroke-1" />
                    <p className="text-sm">
                      {pending
                        ? `Connecting to ${selected}…`
                        : joiningQueue
                          ? 'Checking your queue position…'
                          : myTurn
                            ? !sources.length
                              ? 'Waiting for live feeds…'
                              : textOnly
                                ? 'Choose a live feed to chat with the agent.'
                                : 'Choose a live feed to use the microphone and chat.'
                            : 'Waiting for a live feed'}
                    </p>
                  </div>
                )}
                {publication && (
                  <span className="pointer-events-none absolute top-2 left-2 hidden rounded-full bg-black/65 px-2.5 py-1 font-mono text-[10px] tracking-wider text-white uppercase md:block">
                    {publication.trackName}
                  </span>
                )}
              </div>
            </div>
            {(chatOpen || !canInteract) && (messages.length > 0 || agent.state === 'thinking') && (
              <div className="bg-card h-48 min-h-20 rounded-2xl border p-2 md:h-1/3">
                <AgentChatTranscript
                  messages={messages}
                  agentState={agent.state}
                  className="**:data-[slot=message-scroller-content]:p-2"
                />
              </div>
            )}
          </div>
          <ModelPanel
            key={track ?? 'idle'}
            expanded={modelsExpanded}
            onExpandedChange={setModelsExpanded}
            track={track}
            snapshot={snapshot}
            rates={rates}
            frameSearch={
              frameIndex && (
                <FrameSearch
                  key={turnId}
                  index={frameIndex}
                  running={snapshot?.models.embedding?.state === 'active'}
                  embed={
                    canInteract && agent.identity
                      ? (query) =>
                          localParticipant.performRpc({
                            destinationIdentity: agent.identity!,
                            method: 'vision.embedText',
                            payload: query,
                            responseTimeout: 12000,
                          })
                      : undefined
                  }
                />
              )
            }
            configure={(model, enabled, prompt) => sendModelCommand({ model, enabled, prompt })}
            setFps={(model, fps) => sendModelCommand({ model, fps })}
            canConfigure={canInteract}
            connected={session.connectionState === 'connected' && agent.isConnected}
          />
        </div>
        {canInteract ? (
          <AgentControlBar
            variant="livekit"
            className="mx-auto mt-2 w-full max-w-2xl shrink-0 md:mt-4"
            controls={{
              chat: true,
              leave: true,
              microphone: canUseMic,
              camera: false,
              screenShare: false,
            }}
            isChatOpen={chatOpen}
            onIsChatOpenChange={setChatOpen}
            isConnected={session.isConnected}
            disconnectLabel="Leave room"
          />
        ) : (
          <AgentDisconnectButton className="mx-auto mt-2" variant="outline">
            Leave room
          </AgentDisconnectButton>
        )}
      </div>
    </section>
  );
}

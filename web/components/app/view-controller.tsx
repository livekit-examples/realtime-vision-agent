'use client';

import { useState } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { toast } from 'sonner';
import { useSessionContext } from '@livekit/components-react';
import { VisionSession } from './vision/vision-session';
import { WelcomeView } from './welcome-view';

interface ViewControllerProps {
  admin: boolean;
  textOnly: boolean;
  onTextOnlyChange: (value: boolean) => void;
}

export function ViewController({ admin, textOnly, onTextOnlyChange }: ViewControllerProps) {
  const [joining, setJoining] = useState(false);
  const { isConnected, start, end } = useSessionContext();

  async function join() {
    setJoining(true);
    try {
      // Everyone joins as a viewer. Microphone access is opt-in during a turn.
      await start({ tracks: {} });
    } catch (err) {
      await end();
      toast.error(err instanceof Error ? err.message : 'Could not join the queue.');
    } finally {
      setJoining(false);
    }
  }

  return (
    <AnimatePresence mode="wait" initial={false}>
      {isConnected ? (
        <VisionSession key="vision" textOnly={textOnly} />
      ) : (
        <motion.div key="welcome" exit={{ opacity: 0 }} transition={{ duration: 0.2 }}>
          <WelcomeView
            admin={admin}
            joining={joining}
            textOnly={textOnly}
            onTextOnlyChange={onTextOnlyChange}
            onStartCall={join}
          />
        </motion.div>
      )}
    </AnimatePresence>
  );
}

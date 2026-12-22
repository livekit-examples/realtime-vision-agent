import Image from 'next/image';
import { GithubLogoIcon } from '@phosphor-icons/react/dist/ssr';
import { REPOSITORY_URL } from '@/lib/vision';

export function AppHeader() {
  return (
    <header className="fixed top-[env(safe-area-inset-top)] left-0 z-50 flex h-10 w-full items-center justify-between px-2 sm:px-6 md:top-0 md:h-20">
      <div className="flex items-center gap-2">
        <a
          target="_blank"
          rel="noopener noreferrer"
          href="https://livekit.io"
          className="scale-100 transition-transform duration-300 hover:scale-110"
        >
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/lk-logo.svg" alt="LiveKit Logo" className="block size-6 dark:hidden" />
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/lk-logo-dark.svg" alt="LiveKit Logo" className="hidden size-6 dark:block" />
        </a>
        <span aria-hidden="true" className="text-muted-foreground font-mono text-sm">
          +
        </span>
        <a
          href="https://www.vlmrun.com/about"
          target="_blank"
          rel="noopener noreferrer"
          aria-label="Video models by VLM Run"
          className="transition-transform duration-300 hover:scale-110"
        >
          <Image
            src="/vlm-run-logo.svg"
            alt="VLM Run"
            width={34}
            height={26}
            className="block dark:brightness-0 dark:invert"
          />
        </a>
      </div>
      <div className="flex items-center gap-3">
        <span className="text-foreground hidden font-mono text-xs font-bold tracking-wider uppercase md:inline">
          Built with{' '}
          <a
            target="_blank"
            rel="noopener noreferrer"
            href="https://docs.livekit.io/agents"
            className="underline underline-offset-4"
          >
            LiveKit Agents
          </a>
        </span>
        <a
          href={REPOSITORY_URL}
          target="_blank"
          rel="noopener noreferrer"
          aria-label="View source on GitHub"
          title="View source on GitHub"
          className="hover:bg-accent focus-visible:ring-ring inline-flex size-10 items-center justify-center rounded-full transition-colors focus-visible:ring-2 focus-visible:outline-none"
        >
          <GithubLogoIcon
            aria-hidden
            weight="fill"
            className="bg-foreground text-background size-7 rounded-full p-0.5"
          />
        </a>
      </div>
    </header>
  );
}

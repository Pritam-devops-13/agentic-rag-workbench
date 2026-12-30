"use client";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { AskBox } from "@/features/channels/ask-box";
import { ChannelHeader } from "@/features/channels/channel-header";
import { Transcript } from "@/features/channels/transcript";
import { useChannel } from "@/hooks/use-channels";
import type { Channel } from "@/lib/channels";

type Props = {
  channelId: string;
  workspaceName: string;
  /** The signed-in person's address, to name their own question while it is being answered. */
  me: string | null;
  onRenamed: (channel: Channel) => void;
  /** The channel was deleted. */
  onDeleted: (id: string) => void;
  /** A question was answered and kept, so the list's counts are out of date. */
  onAsked: () => void;
};

/** One open channel: title, transcript and the box to ask in. Render it under `key={channelId}`. */
export function ChannelView({ channelId, workspaceName, me, onRenamed, onDeleted, onAsked }: Props) {
  const channel = useChannel(channelId, me);
  const { failure } = channel;

  if (failure?.kind === "not_found") {
    return <div className="empty-state empty-state--small"><h3>Channel not found</h3><p>{failure.message}</p></div>;
  }
  if (!channel.channel) {
    if (failure) {
      return (
        <div className="empty-state empty-state--small" role="alert">
          <h3>This channel could not be opened</h3>
          <p>{failure.message}</p>
          <Button variant="secondary" onClick={channel.retry}>Try again</Button>
        </div>
      );
    }
    return <div className="document-skeletons" role="status" aria-label="Opening the channel">{[0, 1, 2].map((n) => <div className="document-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div>;
  }

  const { can } = channel.channel;
  const empty = channel.messages.length === 0 && channel.unsaved.length === 0 && channel.pending === null;

  return (
    <section className="channel-pane" aria-label={`Channel ${channel.channel.title}`}>
      <ChannelHeader
        channel={channel.channel}
        workspaceName={workspaceName}
        saving={channel.saving}
        failure={channel.actionFailure}
        onRename={async (title) => {
          const renamed = await channel.rename(title);
          if (renamed) onRenamed(renamed);
          return renamed;
        }}
        onDelete={async () => {
          const deleted = await channel.remove();
          if (deleted) onDeleted(channelId);
          return deleted;
        }}
      />
      <div className="chat-panel channel-panel">
        {empty ? (
          <div className="message-list">
            <div className="chat-empty">
              <h2>No questions yet</h2>
              <p>Every message in a channel is a question put to this workspace&apos;s documents. It is answered with citations and kept here, so everyone in the workspace can read it. It is not a chat between people.</p>
            </div>
          </div>
        ) : (
          <Transcript messages={channel.messages} hasMore={channel.hasMore} loadingEarlier={channel.loadingEarlier} earlierFailure={channel.earlierFailure} onLoadEarlier={channel.loadEarlier} pending={channel.pending} me={me} unsaved={channel.unsaved} />
        )}
        {channel.askFailure && <p className="chat-error" role="alert">{channel.askFailure.message}</p>}
        {channel.updatesFailed && <p className="chat-error" role="status">New messages could not be checked for. Trying again.</p>}
        <AskBox
          canAsk={can?.ask === true}
          busy={channel.pending !== null}
          onAsk={async (question) => {
            const answered = await channel.ask(question);
            if (answered) onAsked();
            return answered;
          }}
        />
      </div>
    </section>
  );
}

import { onScopeDispose, ref } from "vue";

import { fetchChatAudio } from "@/services/chat";

export function useChatPlayback(getAudio: (id: string) => Promise<string | null>) {
  const activeMessageId = ref<string>();
  const failedMessageId = ref<string>();
  let context: AudioContext | undefined;
  let source: AudioBufferSourceNode | undefined;
  let playback: AbortController | undefined;
  let pending: string[] = [];

  function stopCurrent(): void {
    playback?.abort();
    playback = undefined;
    if (source) {
      source.onended = null;
      source.stop();
      source.disconnect();
      source = undefined;
    }
    activeMessageId.value = undefined;
    failedMessageId.value = undefined;
  }

  function stop(): void {
    pending = [];
    stopCurrent();
  }

  function playNext(): void {
    if (playback || context?.state !== "running") return;
    const id = pending.shift();
    if (id) void play(id);
  }

  function unlock(): void {
    try {
      context ??= new AudioContext();
      if (context.state === "running") playNext();
      else void context.resume().then(playNext, () => undefined);
    } catch {
      // Manual playback can still report an error if Web Audio is unavailable.
    }
  }

  function enqueue(id: string): void {
    if (activeMessageId.value === id || pending.includes(id)) return;
    pending.push(id);
    unlock();
  }

  function replay(id: string): void {
    if (activeMessageId.value === id) {
      stop();
      return;
    }
    pending = pending.filter((queued) => queued !== id);
    stopCurrent();
    void play(id);
  }

  async function play(id: string): Promise<void> {
    const request = new AbortController();
    playback = request;
    activeMessageId.value = id;
    try {
      context ??= new AudioContext();
      if (context.state !== "running") await context.resume();
      if (request.signal.aborted) return;
      const url = await getAudio(id);
      if (request.signal.aborted) return;
      if (!url) throw new Error("语音不可用");
      const bytes = await fetchChatAudio(url, request.signal);
      const buffer = await context.decodeAudioData(bytes);
      if (request.signal.aborted) return;
      const node = context.createBufferSource();
      node.buffer = buffer;
      node.connect(context.destination);
      node.start();
      source = node;
      node.onended = () => {
        node.disconnect();
        if (source !== node) return;
        source = undefined;
        playback = undefined;
        activeMessageId.value = undefined;
        playNext();
      };
    } catch {
      if (request.signal.aborted) return;
      stopCurrent();
      failedMessageId.value = id;
      playNext();
    }
  }

  onScopeDispose(() => {
    stop();
    void context?.close().catch(() => undefined);
  });

  return { activeMessageId, failedMessageId, enqueue, replay, stop, unlock };
}

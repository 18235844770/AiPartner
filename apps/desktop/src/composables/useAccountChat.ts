import { computed, onScopeDispose, ref } from "vue";
import { listHistory, readChatStream, retryChat, sendChat, type AccountMessage, type TurnStatus } from "../../../mobile/src/services/chat";
import { errorText } from "../../../mobile/src/services/http";

export function useAccountChat(companionId: string, onReply: (id: string, turnId: string) => void) {
  const controller = new AbortController();
  const signal = controller.signal;
  const loadingMessages = ref(true);
  const loadingOlder = ref(false);
  const hasOlder = ref(false);
  const submitting = ref(false);
  const error = ref("");
  const selected = { value: { id: companionId } };
  const history = ref(new Map<string, AccountMessage>());
  const previews = ref(new Map<string, AccountMessage>());
  const turns = ref(new Map<string, TurnStatus>());
  const ordered = computed(() => [...history.value.values()].sort((a, b) => a.sequence_number - b.sequence_number));
  const messages = computed(() => [...ordered.value, ...previews.value.values()]);
  const sending = computed(() => submitting.value || [...turns.value.values()].some(t => t.status === "pending" || t.status === "running"));
  let cursor = 0;
  let attempt: { text: string; id: string } | undefined;

  function merge(message: AccountMessage, advance = false): void {
    history.value.set(message.id, message);
    previews.value.delete(message.id);
    if (advance) cursor = Math.max(cursor, message.sequence_number);
  }

  async function load(older = false): Promise<void> {
    const busy = older ? loadingOlder : loadingMessages;
    busy.value = true;
    try {
      const page = await listHistory(signal, older ? ordered.value[0]?.sequence_number : undefined);
      if (signal.aborted) return;
      page.messages.forEach(message => merge(message, !older));
      hasOlder.value = page.has_more;
    } catch (caught) {
      if (!signal.aborted) error.value = errorText(caught);
    } finally { busy.value = false; }
  }

  async function follow(): Promise<void> {
    await load();
    while (!signal.aborted) {
      try {
        await readChatStream(cursor, signal, (event, data) => {
          if (signal.aborted) return;
          if (event === "message.persisted") {
            const message = JSON.parse(data) as AccountMessage;
            const newReply = !history.value.has(message.id) && message.sender_type === "companion" && message.status === "completed";
            merge(message, true);
            if (newReply) onReply(message.id, message.turn_id ?? "");
          } else if (event === "turn.status") {
            const turn = JSON.parse(data) as TurnStatus;
            turns.value.set(turn.turn_id, turn);
          } else if (event === "message.delta") {
            const { message_id: id, delta } = JSON.parse(data) as { message_id: string; delta: string };
            if (history.value.has(id)) return;
            const previous = previews.value.get(id);
            previews.value.set(id, {
              id, content: (previous?.content ?? "") + delta, status: "generating", sender_type: "companion",
              sequence_number: Number.MAX_SAFE_INTEGER, conversation_id: "", content_type: "text", client_message_id: null,
              created_at: previous?.created_at ?? new Date().toISOString(), metadata: {}, turn_id: null, audio_url: null,
            });
          }
        });
      } catch { /* Resume the stream from the last stored message. */ }
      if (!signal.aborted) {
        previews.value.clear();
        await new Promise(resolve => window.setTimeout(resolve, 1200));
      }
    }
  }

  async function sendMessage(text: string): Promise<boolean> {
    const content = text.trim();
    if (!content || sending.value || signal.aborted) return false;
    error.value = "";
    submitting.value = true;
    if (attempt?.text !== content) attempt = { text: content, id: crypto.randomUUID() };
    try {
      const result = await sendChat(content, attempt.id);
      if (signal.aborted) return false;
      attempt = undefined;
      merge(result.message);
      if (!turns.value.has(result.turn_id)) {
        turns.value.set(result.turn_id, { turn_id: result.turn_id, status: result.status, trigger_sequence: result.message.sequence_number });
      }
      return true;
    } catch (caught) {
      if (!signal.aborted) error.value = errorText(caught);
      return false;
    } finally { submitting.value = false; }
  }

  const retryId = (messageId: string) => {
    const id = history.value.get(messageId)?.turn_id;
    return id && turns.value.get(id)?.status === "failed" ? id : null;
  };

  async function retry(messageId: string): Promise<void> {
    const id = retryId(messageId);
    if (!id || sending.value) return;
    submitting.value = true;
    error.value = "";
    try {
      const turn = await retryChat(id);
      if (!signal.aborted && turns.value.get(id)?.status === "failed") turns.value.set(id, turn);
    } catch (caught) {
      if (!signal.aborted) error.value = errorText(caught);
    } finally { submitting.value = false; }
  }

  onScopeDispose(() => controller.abort());
  void follow();
  return { selected, messages, loadingMessages, loadingOlder, hasOlder, sending, error, sendMessage, retryId, retry,
    loadOlder: () => { if (hasOlder.value && !loadingOlder.value) void load(true); } };
}

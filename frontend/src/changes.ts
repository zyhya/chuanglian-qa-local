import {
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
  watch,
  type Ref,
} from "vue";
import { api } from "./api";

export function useTeamChanges(team: Ref<boolean>, ticket: Ref<number>) {
  const revisions = reactive<Record<string, string>>({});
  const ready = ref(false),
    visible = ref(false),
    subscribedTicket = ref<number>();
  let stream: EventSource | undefined;
  const visibility = () => {
    visible.value = !document.hidden;
  };
  onMounted(() => {
    visibility();
    document.addEventListener("visibilitychange", visibility);
  });
  const stop = watch(
    [team, ticket, visible],
    ([enabled, id, shown]) => {
      stream?.close();
      stream = undefined;
      subscribedTicket.value = undefined;
      if (!enabled || !shown) {
        ready.value = false;
        return;
      }
      const source = new EventSource("/api/changes?ticket_id=" + id);
      stream = source;
      source.onmessage = (event) => {
        if (source !== stream) return;
        const snapshot = JSON.parse(event.data);
        for (const key of [
          "list",
          "queue",
          "versions",
          "catalog",
          "library",
          "ticket",
          "cases",
          "review",
          "runs",
          "activity",
          "questions",
        ])
          revisions[key] = JSON.stringify(snapshot[key] ?? 0);
        // The runner feed includes the last check time after its status and note.
        const runner = snapshot.runner;
        revisions.runner = JSON.stringify(Array.isArray(runner) ? runner.slice(0, 2) : runner ?? 0);
        ready.value = true;
        subscribedTicket.value = id;
      };
      source.addEventListener("expired", () => {
        source.close();
        if (stream === source)
          window.dispatchEvent(new Event("qa-session-ended"));
      });
      source.onerror = () => {
        if (stream !== source) return;
        ready.value = true; // Normal reads still work when a proxy cannot stream.
        subscribedTicket.value = id;
        if (source.readyState === EventSource.CLOSED)
          void api("auth/session")
            .then((s) => {
              if (!s.user) window.dispatchEvent(new Event("qa-session-ended"));
            })
            .catch(() => {});
      };
    },
    { flush: "post" },
  );
  onBeforeUnmount(() => {
    stop();
    stream?.close();
    document.removeEventListener("visibilitychange", visibility);
  });
  return { ready, revisions, subscribedTicket };
}

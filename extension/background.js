// Uploads chats to Thread with the backup key and records the last result for the popup.
// The content script waits for this worker's answer: a chat only counts as sent once Thread said OK.
async function settings() {
  const { thread = "", key = "", paused = false } = await chrome.storage.local.get(["thread", "key", "paused"]);
  return { thread: thread.replace(/\/+$/, ""), key, paused };
}

const CHAT_SITES = ["https://chatgpt.com", "https://claude.ai"];
chrome.runtime.onMessage.addListener((message, sender, reply) => {
  // Accept messages only from this extension's content script.
  if (message?.type !== "backup" || sender.id !== chrome.runtime.id) return;
  if (!sender.url || !CHAT_SITES.some(site => sender.url.startsWith(site + "/"))) return;
  (async () => {
    const { thread, key, paused } = await settings();
    const fail = async (error, retry) => {
      await chrome.storage.local.set({ status: { ok: false, at: Date.now(), error } });
      return { ok: false, retry };
    };
    if (paused) return { ok: false, retry: false, paused: true };
    if (!thread || !key) return fail("Not set up yet.", false);
    if (!/^https:\/\/|^http:\/\/(127\.0\.0\.1|localhost)(:|\/|$)/.test(thread))
      return fail("Thread's address must start with https://.", false);
    try {
      const res = await fetch(thread + "/backup/chat", {
        method: "POST", headers: { "content-type": "application/json", authorization: "Bearer " + key },
        body: JSON.stringify(message.chat),
      });
      const body = await res.json().catch(() => ({}));
      if (res.ok) {
        await chrome.storage.local.set({ status: body.excluded
          ? { ok: true, at: Date.now(), title: message.chat.title, app: message.chat.source, excluded: true }
          : { ok: true, at: Date.now(), title: message.chat.title, app: message.chat.source, messages: body.messages } });
        return { ok: true };
      }
      // 401 (key revoked) and 413 (too big / full) won't fix themselves; anything else is worth retrying.
      return fail(body.error || `Thread said ${res.status}.`, ![400, 401, 403, 413].includes(res.status));
    } catch {
      return fail("Couldn't reach your Thread.", true);
    }
  })().then(reply);
  return true;   // keep the channel open for the async reply
});

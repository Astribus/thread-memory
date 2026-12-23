// Reads the open conversation on chatgpt.com / claude.ai and hands it to the background worker.
// Reads message content only (never the input box), and sends only after a reply finishes and the chat
// changed. If the page structure changes, backup stops rather than saving the wrong thing.
// Temporary / incognito chats are never sent.

const SITE = location.hostname.includes("claude.ai") ? "claude" : "chatgpt";
const clean = text => (text || "").replace(/​/g, "").trim();

function isPrivateChat() {
  // ChatGPT's Temporary Chat and Claude's incognito chats are meant to leave no record.
  const params = new URLSearchParams(location.search);
  if (params.get("temporary-chat") === "true" || params.has("incognito")) return true;
  if (SITE === "claude" && location.pathname.includes("/incognito")) return true;
  return !!document.querySelector('[data-testid*="temporary-chat"], [data-testid*="incognito"]');
}

function readChatGPT() {
  const section = document.querySelector("section[data-conversation-id]");
  const fromUrl = (location.pathname.match(/\/(?:c|uc)\/([0-9a-f-]{20,})/) || [])[1];
  const chatId = section?.dataset.conversationId || fromUrl;
  if (!chatId) return null;
  let rows = [...document.querySelectorAll("ol[data-conversation-transcript] > li[data-message-role]")].map(li => ({
    id: li.id, role: li.dataset.messageRole,
    text: clean((li.querySelector(li.dataset.messageRole === "user" ? "[data-user-message-copy]" : "[data-assistant-markdown]") || li).innerText),
  }));
  if (!rows.length) {   // older ChatGPT layout
    rows = [...document.querySelectorAll("[data-message-author-role]")].map(el => ({
      id: el.dataset.messageId || "", role: el.dataset.messageAuthorRole, text: clean(el.innerText) }));
  }
  const generic = /^ChatGPT(:|$)/.test(document.title);
  const firstUser = rows.find(r => r.role === "user")?.text || "";
  return { source: "chatgpt", chat_id: chatId, url: location.href,
           title: generic ? firstUser.slice(0, 80) : document.title.replace(/\s*[-|]\s*ChatGPT$/, ""),
           messages: rows, busy: !!document.querySelector('[data-testid="stop-button"], button[aria-label*="Stop"]') };
}

function readClaude() {
  const chatId = (location.pathname.match(/\/chat\/([0-9a-f-]{20,})/) || [])[1];
  if (!chatId) return null;
  const rows = [...document.querySelectorAll('[data-testid="transcript-row"]')];
  const busy = rows.some(r => r.dataset.perfRowStreaming === "true") || !!document.querySelector('[data-is-streaming="true"]');
  const messages = rows.map(r => {
    const user = r.dataset.perfRow === "human";
    const body = r.querySelector(user ? '[data-testid="user-message"]' : ".font-claude-response");
    // Claude has no stable message id in the page, only the row's position. Thread hashes id + text, so an
    // edited message is stored as a new version instead of silently replacing what was saved.
    return { id: "row-" + (r.dataset.index ?? ""), role: user ? "user" : "assistant", text: clean(body?.innerText) };
  }).filter(m => m.id !== "row-");
  return { source: "claude", chat_id: chatId, url: location.href,
           title: document.title.replace(/\s*-\s*Claude$/, ""), messages, busy };
}

let lastSent = "";     // what Thread confirmed it has
let timer = null, retryTimer = null, sending = false, failures = 0;
const RETRY_BASE_MS = 5000, RETRY_MAX_MS = 5 * 60 * 1000;

async function check() {
  if (sending || isPrivateChat()) return;
  const chat = SITE === "claude" ? readClaude() : readChatGPT();
  if (!chat || chat.busy) return;
  chat.messages = chat.messages.filter(m => m.id && m.text && (m.role === "user" || m.role === "assistant"));
  if (!chat.messages.length) return;
  delete chat.busy;
  const signature = JSON.stringify([chat.chat_id, chat.title, chat.messages]);
  if (signature === lastSent) return;
  sending = true;
  let result;
  try { result = await chrome.runtime.sendMessage({ type: "backup", chat }); }
  catch { result = { ok: false, retry: true }; }   // the worker was asleep or reloading
  finally { sending = false; }
  if (result?.ok) {
    lastSent = signature; failures = 0;
  } else if (result?.retry) {
    // Exponential backoff: 5 s, 10 s, 20 s ... up to 5 minutes, then keep trying at that pace.
    failures += 1;
    clearTimeout(retryTimer);
    retryTimer = setTimeout(check, Math.min(RETRY_BASE_MS * 2 ** (failures - 1), RETRY_MAX_MS));
  } else {
    lastSent = signature;   // paused, not set up, or refused for good: don't hammer; a change tries again
  }
}
// Debounce: wait for 3 s of no DOM changes.
new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(check, 3000); })
  .observe(document.body, { childList: true, subtree: true, characterData: true });
setInterval(check, 15000);
check();

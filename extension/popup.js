const $ = id => document.getElementById(id);
function ago(ms) { const s = (Date.now() - ms) / 1000; return s < 60 ? "just now" : s < 3600 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`; }
async function show() {
  const { thread = "", key = "", status, paused = false } = await chrome.storage.local.get(["thread", "key", "status", "paused"]);
  $("thread").value = thread; $("key").value = key;
  $("pause").textContent = paused ? "Resume backup" : "Pause backup";
  const el = $("status");
  if (paused) { el.className = "bad"; el.textContent = "Paused. Nothing is sent until you resume."; return; }
  if (!status) { el.className = ""; el.textContent = thread && key ? "Open a chat on chatgpt.com or claude.ai and it will back up." : ""; return; }
  el.className = status.ok ? "ok" : "bad";
  el.textContent = status.ok
    ? (status.excluded ? `"${status.title}" is excluded (you deleted it in Thread), so it isn't backed up.`
                       : `Backed up ${ago(status.at)}: "${status.title}" (${status.messages} messages)`)
    : `${status.error} (${ago(status.at)})`;
}
$("save").onclick = async () => {
  let thread = $("thread").value.trim().replace(/\/+$/, "");
  if (thread && !/^https?:\/\//.test(thread)) thread = "https://" + thread;
  const key = $("key").value.trim();
  try {
    const u = new URL(thread);
    // The key is sent with every chat: require https (or this computer).
    if (u.protocol !== "https:" && !["127.0.0.1", "localhost"].includes(u.hostname)) throw new Error("not https");
    // Ask for access to exactly this Thread address, nothing broader.
    if (!["127.0.0.1", "localhost"].includes(u.hostname)
        && !(await chrome.permissions.request({ origins: [u.origin + "/*"] }))) throw new Error("no permission");
  } catch { $("status").className = "bad"; $("status").textContent = "That address doesn't look right, or access wasn't allowed."; return; }
  await chrome.storage.local.set({ thread, key, status: null });
  $("status").className = "ok"; $("status").textContent = "Saved. Open a chat on chatgpt.com or claude.ai.";
};
$("pause").onclick = async () => {
  const { paused = false } = await chrome.storage.local.get(["paused"]);
  await chrome.storage.local.set({ paused: !paused });
  show();
};
$("forget").onclick = async () => {
  await chrome.storage.local.remove(["key", "status"]);
  $("key").value = "";
  $("status").className = ""; $("status").textContent = "Key removed from this browser. Turn it off in Thread too (Me → Chats).";
};
show();

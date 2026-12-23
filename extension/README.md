# Thread Backup (Chrome extension)

Keeps a copy of your ChatGPT and Claude chats in your Thread for 10 days, so a chat you delete in those apps isn't gone right away. Each message is deleted 10 days after Thread first gets it, even if the chat is sent again. Your AI can search the copies too.

## Install
1. Download this `extension` folder. On GitHub: Code → Download ZIP, then unzip it.
2. In Chrome, open `chrome://extensions` and turn on **Developer mode** (top right).
3. Press **Load unpacked** and pick the `extension` folder.
4. In Thread, open **Me → Chats → Make my backup key**, and copy the key and your Thread address.
5. Click the Thread Backup icon in Chrome's toolbar, paste both, and press **Save**. Chrome asks to let the extension reach your Thread address; allow it.
6. Open any chat on chatgpt.com or claude.ai. A few seconds after a reply finishes, it shows up in Me → Chats.

## What it reads
- Only the conversation on chatgpt.com and claude.ai: your messages and the AI's replies. Never the message box, passwords, or other sites.
- It waits until a reply has finished, and only sends a chat when something changed.
- It skips ChatGPT's temporary chats and Claude's incognito chats.
- **Pause backup** in the popup stops all uploads until you resume.
- A chat only counts as backed up once Thread confirms it; if Thread can't be reached, it tries again after 5 s, then 10 s, 20 s and so on, up to every 5 minutes.
- Delete a chat in Thread (Me → Chats) and the extension's later uploads of it are refused. **Turn off chat backup** there turns the key off.
- It works on a computer only. The ChatGPT and Claude phone apps can't run extensions.

## If it stops working
The popup shows the last backup or the last error. If ChatGPT or Claude redesign their page, it says "No chat found" rather than saving the wrong thing. The page selectors it relies on are at the top of `content.js`.

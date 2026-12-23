# Changelog

## Unreleased
Security and privacy
- One path check for every entry point; `log_chat` links can no longer point into another account, and the
  trash and Thread's internal files aren't readable through memory tools. Linked files that resolve outside an
  account are ignored.
- The server now enforces the saving mode and strict privacy. AI apps can only lower saving and can't loosen
  privacy.
- Credentials are removed from notes, chat logs, chat backups and bug reports, and refused in observations and
  voice samples.
- Random per-response fences for text returned to the AI, labelled by origin, including the learned summary in
  the server's instructions. Observations with links or instructions aimed at an AI are refused.
- Writes and trash restores never follow a folder or note that links out of the account.
- Syllabus downloads re-check the address actually connected to (DNS rebinding); a file that can't be
  downloaded is skipped instead of failing the whole syllabus.
- The credential check also catches `pw is`, passphrases, GitLab, Hugging Face and npm tokens and
  `NAME_SECRET=` style settings, and no longer flags everyday uses of "token".
- `no-store` on private responses; owner-only file permissions; forwarded headers trusted only from
  `THREAD_TRUSTED_PROXIES`; consent links and authorization codes expire even when nobody else signs in;
  concurrent writes to `accounts.json` from the server and `thread-admin` are merged instead of lost.
- Canvas: the token never follows a pagination link to another host; PDF size enforced while downloading; each
  redirect checked against private addresses.

Memory
- Contradictions ("likes X" then "dislikes X") supersede the old observation instead of merging with it;
  near-misses are kept side by side and the AI is told; `learn_about_user` takes `replaces`.
- Forgotten observations aren't relearned automatically, including ones forgotten before this version.
- Once a claim is corrected, an AI app repeating it (for example from an old chat) doesn't bring it back; only
  a save the AI app marks as asked for by the user does (Thread can't verify that). A newer, different detail is
  shown next to an often-seen older one.
- Preferences and instructions the user states persist until corrected; the same kinds inferred from behaviour
  fade.
- Expired deadlines are never shown as upcoming: `whats_due` drops anything already past, synced "Upcoming
  deadlines" notes are dated snapshots that expire the same day, and `catch_up` leaves out expired notes. A
  `deadline` note must have `valid_until`.
- AI tools can no longer add links to `me.md`, and `remember` and `link_notes` can't write into `fingerprint/`
  or `chats/` (those are written through their own tools) or into hidden folders, including through look-alike
  folder names such as "thread" for `.thread`.
- Every stored field is screened, not only the text: folder, tags, related links, observation source, chat log
  app name, and chat backup links and ids. Related links, `link_notes` and `saved_to` only point at notes that
  exist; `link_notes` and `sync_canvas` follow the "only when I say" saving mode. A tag can no longer add lines
  to a note's front matter.
- A corrected observation stays corrected when an AI app repeats it: the same day, in another category,
  through `replaces`, or with different numbers next to it. Only a save marked as asked for by the user brings
  it back.
- Claims with the same words in a different order, or with a double negation, are kept apart instead of
  merged. An inference that differs from what the user stated is shown as such.
- Two retrieval policies: `catch_up` leaves out expired notes, faded notes, text a correction replaced and
  superseded or faded observations (before the result limit); `search_memory` still finds them, ranked lower
  and labelled. `remember` takes `replaces_earlier` to mark a correction.
- A preference note only holds for good when the user asked for it; an inferred one fades. A stated preference
  note can't be added to by an AI without the user asking.
- Voice style weights every statistic by age, and samples older than about a year no longer shape the guide or
  its examples (they stay stored until the 80-sample limit drops them).
- A chat resumed today counts as recent in `catch_up` and search, while staying filed under the day it started.
- An all-day deadline lasts until the end of the user's own day (not UTC); a synced deadline snapshot expires
  when its first item is due; `valid_until` accepts a time with its UTC offset.
- A credential split across a note's title and text, or across a chat log's fields, is removed from each
  field; Thread only says something was removed when it was.
- Canvas course names are screened before they become folder names, and strict privacy applies to Canvas items.
- Chat backups saved before ids were screened are migrated with their clocks and tombstones, so a re-upload
  merges instead of adding a copy. Titles are screened before they are shortened; links with encoded
  characters are dropped.
- An upload is checked against the total the backup would hold afterwards, bookkeeping included, before
  anything is written.
- Chat backup bookkeeping that parses but isn't valid (an empty or partial object) is treated as damaged: Thread
  uses the valid copy, keeps exclusions from both, and refuses uploads if neither is valid.
- Excluding a chat Thread doesn't hold counts toward the backup quota; deleting a stored chat never does.
- A credential split across adjacent messages in a chat backup is removed; ids, clocks and deduplication are
  unchanged.
- `catch_up` leaves out voice samples from over a year ago and the generated summary; `search_memory` still
  finds them, labelled. A history search for the old wording of a corrected note returns that part.
- A fact, goal, project, deadline or episode the user stated can't be corrected by an AI on its own; an AI's
  addition to it is marked as not confirmed by the user. Stated observations hold across categories.
- Long titles (English or Chinese) get unique file names instead of looping forever or failing with "file name
  too long".
- Notes take a `memory_type` (fact, preference, reference, deadline, project, goal, episode) that sets how fast
  they fade in search; untyped notes behave as before. Observations the user asks to keep for good never fade.
- Unreadable dates in hand-edited notes are ignored instead of crashing or hiding the line; one sighting per day.
- Faded observations are no longer sent to the AI; the summary note refreshes daily.
- Voice style weights recent messages more.
- Search: BM25 ranking, a recency weight by note type, `valid_until` for notes that expire, snippets from the
  newest update, and Chinese/Japanese/Korean and other non-English titles and text. Notes saved under the old
  ASCII-only names are still found.
- Chat logs with the same topic in the same minute no longer overwrite each other; `link_notes` is idempotent.
- Home-screen edits carry a version, and a stale save gets a conflict instead of overwriting the AI's change.
- Decay, retention and score constants live in `lifecycle.py`; docs/MEMORY.md describes each kind of memory.

Chat backup and data
- Each backed-up message is deleted 10 days after it was first received; re-uploads can't restart the clock,
  including by editing a message and changing it back or through the 2,000-message cap. Backups saved before
  credential screening are cleaned. The bookkeeping file has a backup copy and counts toward the quota.
  The records that make this work are dropped after a year; a deleted chat stays excluded for good.
- Deleting a backed-up chat stops it from being backed up again; per-account storage limit; a background sweep
  cleans up accounts nobody opens; "Turn off chat backup" revokes the extension's key.
- The extension marks a chat sent only after Thread confirms it, retries with backoff, skips temporary and
  incognito chats, can be paused, and asks for access to your own Thread address instead of every `fly.dev` site.
- The trash empties itself after 30 days, with a button to empty it now.
- The memory download streams from disk and includes chat backups and settings.

Deployment and integrations
- Dockerfile copies `LICENSE` (required by the package build) and `THIRD_PARTY_NOTICES.md`.
- `scripts/preview-online.sh` generates the `THREAD_SECRET_KEY` it needs.
- Canvas address is configurable (`THREAD_CANVAS_URL`, a per-account setting, or the feed's host).
- Google Calendar reads every page of events.
- Broader `.gitignore` and `.dockerignore` for credentials, account data and local tool settings.

## 0.1.0 (2026-11-04)
First public release.
- MCP server with 27 tools for saving, searching and linking Markdown notes, plus Canvas LMS and Google Calendar.
- Obsidian-style map of notes and wikilinks (d3 force layout on canvas, smooth at 3,000 notes).
- Multi-account online server: invite-only sign-up, OAuth 2.1 for AI apps, optional TOTP two-step sign-in.
- Optional Chrome extension that backs up the last 10 days of ChatGPT/Claude chats.

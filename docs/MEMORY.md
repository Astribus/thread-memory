# How Thread keeps, ranks and forgets memories

Every number below lives in [`src/thread/lifecycle.py`](../src/thread/lifecycle.py). They're engineering
defaults picked to be easy to reason about, not measured constants. Change them there.

## Five separate questions

Thread answers each of these separately for every kind of memory:

- **Retention:** is it stored at all? Notes and observations are kept until the user deletes them. Voice samples
  keep the newest 80 (older ones drop off as new ones arrive). Raw chat backups and the trash expire on their own.
- **Relevance:** how much should it count in the conversation happening now? Half-lives control this. A memory
  with low relevance is still stored; it ranks lower or is left out of what the AI is shown.
- **Confidence:** how sure is Thread that it's true? For learned observations this grows with sightings on
  separate days (one conversation repeating itself counts once).
- **Validity:** does it still apply? A note can carry `valid_until: YYYY-MM-DD` (it applies through the end of
  that day in the user's own time zone) or an exact time with its UTC offset (`2026-12-01T14:00-05:00`). After
  that it's left out of current context, and history search flags it as expired and ranks it at 30% instead of
  deleting it.
- **Supersession:** what happens when something newer says otherwise? A superseded observation, or the text
  before a note's correction, is kept as history and never counts as current again unless the user says so.
  Details per kind below.

## Two retrieval policies

| | Current context | History |
|---|---|---|
| Used by | `catch_up` (automatic at the start of a chat) and the learned summary in the AI's instructions | `search_memory` (an explicit search) |
| Expired notes (past `valid_until`) | left out | found at 30%, labelled "may no longer apply" |
| Faded notes (a type that fades, untouched for three half-lives: 90 days for a goal, 42 for a chat log, 540 for an untyped note) | left out | found at the normal weight, labelled "may be out of date" |
| Text before a note's correction (`replaces_earlier`) | left out | found at 30%, labelled "older text, replaced on DATE" |
| Superseded or faded observations | left out | found at 30%, labelled "superseded or faded observations" |
| Voice samples from over a year ago (below 0.125) | left out | found at 30%, labelled as old voice examples |
| The generated summary (`fingerprint/how-i-work.md`) | left out (it repeats the observation notes as of the day it was written; `how_user_works` builds the current one) | found at 30%, labelled "a summary generated earlier" |

Everything left out is filtered before the result limit, so expired items can't crowd out current ones.
In history search, when a note's older text matches words of the query that its current text doesn't ("Exam 2
Nov 3" after a correction to Nov 10), the older part is returned, labelled; otherwise the current part is. The
three-half-life cutoff is the same 0.125 used for observations and voice samples; it isn't a separate number.

## Kinds of memory

| Kind | Where | Retention | Relevance over time | Superseded by |
|---|---|---|---|---|
| Identity and the user's own rules | `me.md` | until the user edits it | never fades; always in the AI's instructions | the user's edits (AI tools can't write `me.md`) |
| Facts (`memory_type: fact`) | notes | until deleted | never fades | an update to the note; for a stated fact, only a correction marked `user_asked` |
| Stated preferences (`memory_type: preference` saved with `user_asked=true`, marked `stated: true`) | notes | until deleted | never fades | only an addition marked `user_asked`, or the user editing the note; an AI's own addition is refused |
| Inferred preferences (`memory_type: preference` without `user_asked`) | notes | until deleted | half-life 180 days, like an untyped note | an update to the note |
| Reference material (`memory_type: reference`) | notes | until deleted | never fades | an update to the note |
| Deadlines and appointments (`memory_type: deadline`, `valid_until` required) | notes | until deleted | full weight until `valid_until`; after it, 30% in `search_memory`, flagged expired, and left out of `catch_up` | a new `valid_until` |
| Active projects (`memory_type: project`) | notes | until deleted | half-life 90 days since last update | updates |
| Temporary goals (`memory_type: goal`) | notes | until deleted | half-life 30 days since last update | updates |
| Episodes (`memory_type: episode`) | notes | until deleted | half-life 60 days | none (what happened, happened) |
| Unclassified notes, and every note from before types existed | notes | until deleted | half-life 180 days | updates |
| Chat logs (what happened in a conversation) | `chats/` | until deleted | half-life 14 days from the latest activity; a chat resumed today counts as recent while staying filed under the day it started | later logs |
| Stated preferences and instructions (observations of kind prefers, dislikes, works or style saved with `user_asked=true`, outside "Right now") | `fingerprint/`, marked `keep: always` | until forgotten | never fades | only a contradiction or `replaces` marked `user_asked`, or the user editing the line; an AI's inference can't overturn it |
| Learned observations, adaptive (inferred from behaviour) | `fingerprint/` | until forgotten | each sighting day halves per category half-life (voice 120, thinking and working 90, learning and taste 60, patterns 45, "now" 14 days); left out of the AI's context below 0.125 | a contradiction, or `replaces` |
| Learned observations the user asked to keep (`keep_always`, marked `keep: always`) | `fingerprint/` | until forgotten | never fades, always shown | only a contradiction or `replaces` marked `user_asked`, or the user editing the line |
| Voice samples (the user's own messages) | `fingerprint/my-voice.md` | newest 80 | each weighs half as much after 120 days in every style statistic (length, casing, slang, apostrophes); after about a year (below 0.125) a sample stays stored but no longer shapes the guide or appears in its examples | newer samples |
| Raw chat backups (online, extension) | `chats/` beside the brain | 10 days per message version, from when Thread first received that version | n/a | n/a |
| Trash (deleted notes, forgotten observations) | `.trash/` | 30 days, or until the user empties it | not searchable | n/a |

Notes with `memory_type: preference` only hold for good when the user asked for the save. A preference the AI
inferred fades like an ordinary note, whatever type the AI gave it.

A note that makes a claim about the user (fact, preference, goal, project, deadline, episode) saved with
`user_asked=true` is marked `stated: true`. Without `user_asked`, an AI can't correct it (`replaces_earlier`)
or change its type, and can't add to a stated preference at all. It can add to other stated notes, but the
addition is headed "(added by an AI app; not confirmed by the user)", so it never reads as what the user said.
Reference material is never marked stated: it is something to look up, not a claim about the user.

When something in a fact or preference note changes, the AI saves the new text with `replaces_earlier=true`.
The heading `## Update DATE (replaces the earlier text)` marks the point: what came before stays in the note as
history and stops counting as current.

## Upcoming deadlines

Expired deadlines are never presented as upcoming:

- `whats_due` reads Canvas live and drops anything whose due time has passed, even from an answer cached a few
  minutes ago.
- `sync_canvas` writes each class's "Upcoming deadlines" note as a dated snapshot. It's valid until the end of
  that day, or until its first item is due if that's sooner, so a list that includes something already past
  never counts as current. After that it's flagged as expired and left out of `catch_up`.
- A due date without a time lasts until midnight at the end of that day in the user's own time zone (daylight
  saving changes included), not in UTC.
- `catch_up` leaves out every note past its `valid_until`. `search_memory` still finds them for history,
  ranked at 30% and labelled expired.

Search relevance is `BM25 × recency`. Recency is `0.6 + 0.4 × 0.5^(age / half-life)`, so age can cost at most
40%: an old note that matches well still beats a new note that barely matches.

The AI picks `memory_type` when it calls `remember`, and adding to a note without a type keeps the note's type.
`decay: none` in a note's front matter still works and means "never fades". Fingerprint notes are never
down-ranked as a whole, because each of their lines carries its own dates.

## Which timestamps count

Age always comes from dates Thread writes when content changes, never from the file's modification time:

- **Notes:** the newest `## Update YYYY-MM-DD` heading (written each time something is added), else the `date:`
  in the front matter. Renaming a note, adding a link, a migration, restoring a backup or copying the folder
  doesn't make a note look new. Rewriting a note's text from the Thread page also doesn't change its age unless
  the edit adds an update heading.
- **Observations:** the `seen:` dates on the line, one per day it was observed.
- **Voice samples:** the date each message was saved.
- **Chat logs:** filed and dated by the day the chat started; each later addition is headed with its own date
  (`### Later (2026-12-01, 3:04 pm)`), and recency counts from the newest one.
- **Dates in the future** (an `## Update` heading dated after today) are ignored, so a note can't make itself
  look new.
- **Chat backups:** `first_seen`, the moment Thread first received each version of a message. ChatGPT and Claude pages don't
  reliably show when a message was written, so Thread doesn't try to guess. A chat from two years ago that the
  user opens today is kept for 10 days from today. Files from before per-message clocks count from the chat's
  `first_saved`, which is never later than the real first receipt.

## Corrections beat repetition

- An observation that says the opposite of an existing one ("likes X" then "dislikes X") supersedes it. The old
  line stays in the note, marked `superseded`, with a score of 0.
- Once a claim is superseded, by `replaces` or by a contradiction, an AI app repeating it doesn't bring it back:
  not on the same day, not in another category, not through `replaces`, however often the old claim was seen
  before. That covers an AI re-reading an old chat or an imported conversation. Only a call marked
  `user_asked=true` revives it. That flag is the connected AI app's report that the user said it again; Thread
  doesn't see the conversation and can't verify it (see Consent below).
- When unsure, Thread keeps two claims apart instead of merging them. Close wording with different details
  ("Exam 2 is Nov 3" and "Exam 2 is Nov 10"), the same words in another order ("Alice mentors Bob" and "Bob
  mentors Alice", "Python over Java" and "Java over Python") and double negations ("no longer dislikes coffee")
  are all kept as separate lines, because Thread can't tell which is right. The older one is shown to the AI marked "may be out of date"
  next to the newer one, so many old sightings can't silently drown out a newer detail. A stated line is only
  marked that way by another stated line; an inferred line that differs from a stated one is shown with "differs
  from what the user stated".
- Stated observations count across categories. An inference that contradicts something the user stated in
  another category ("Likes tea" stated under working, "Dislikes tea" inferred under taste) is refused, and when
  the user states something, inferred or stated lines in other categories that it contradicts are superseded.

## What the user excluded never expires

Thread keeps two kinds of "don't take this again" records, and only one of them expires.

| Record | Purpose | Lifetime |
|---|---|---|
| Forgotten observations (`.thread/forgotten-observations.json`, hashes of the claim) | the user said "forget this"; it isn't learned again automatically | forever, until the user restores it or says it applies again |
| Deleted chats (`chats/.state.json` → `excluded`, a hash of the chat id) | the user deleted a backed-up chat; later uploads of it are refused | forever |
| Expired chat messages (`chats/.state.json` → `expired`, message hashes) | bookkeeping so a re-upload can't restart a message's 10 days | 365 days, then dropped; a re-upload of that message after that would count as new |
| Version clocks (`chats/.state.json` → `seen`, message hashes and when each was first received) | so editing a message and changing it back, or a message dropped by the 2,000-message cap, keeps its original clock | 10 days, then turned into a tombstone |

The state file is written together with a backup copy (`.state.json.bak`). A copy only counts if it has the shape
Thread writes; an empty or partial object doesn't. Exclusions and tombstones from both valid copies are kept, so
one copy being emptied or rolled back can't undo a deletion. If neither copy is valid, or both are missing after
chats were already backed up with bookkeeping, chat uploads are refused until it's repaired, so a deleted chat
can't slip back in; expired messages are still deleted.
Bookkeeping counts toward the 50 MB backup quota. Each upload is checked against the total the account would
hold afterwards (the other chats, this chat, both state copies) before anything is written, so a refused
upload changes nothing. Deleting a chat Thread holds is never refused for space. Excluding a chat it doesn't
hold (already expired, or never uploaded) adds a record only while the account is under the quota, so made-up
chat ids can't grow the bookkeeping without limit; existing exclusions are never dropped to make room.

None of these hashes contain the forgotten or deleted text. Brains from before the forgotten list existed are
migrated the first time this version opens them: every forgotten observation still in the trash is added to
the list.

## Who can write `me.md`

`me.md` is sent to AI apps as the user's own instructions, so no AI tool can add text to it. These are every
path that writes it:

| Path | Who | What it can write |
|---|---|---|
| The Thread page: editor, profile form, settings, time zone | the signed-in user | anything |
| Sign-up and upgrades (server code) | Thread itself | the sign-up time zone, the school from the email domain, a time zone moved from an older settings file |
| `set_saving` (AI tool) | AI app | the `saving:` line, one of three fixed values: the first choice when none is set (the question Thread asks in the first chat), after that only lower |
| `set_privacy` (AI tool) | AI app | the `privacy:` line, one of two fixed values, and only stricter |
| `remember`, `write`, `log_chat`, `sync_canvas`, `learn_about_user`, `note_user_voice` | AI app | can't reach it: notes always go into a folder, and `me.md` sits at the top |
| `link_notes` | AI app | refused when the source is `me.md` (it used to append a link), and both notes must exist |
| Delete, rename, move | nobody | refused for `me.md` |

Anyone with access to the server's files or the user's signed-in Thread page can still edit it.

The same rule covers Thread's other own notes. `fingerprint/` (observations, voice samples, the "How I work"
summary) is written only by `learn_about_user`, `note_user_voice` and Thread itself, and `chats/` only by
`log_chat`. `remember` and `link_notes` refuse both, including through look-alike folder names. Hidden folders
(`.thread`, `.trash`) never match a folder name, and links into them are refused. The user can still edit all
of these on the Thread page.

## Consent: what "the user asked" means

`user_asked=true` is how an AI app tells Thread that the user asked for a save. Thread can't see the
conversation, so it can't check that claim. What the server does enforce:

- In "only when I say" mode, nothing is saved unless the call says the user asked.
- With strict privacy, health, money, family and grade details are refused unless the call says the user asked.
- An AI app can lower the saving mode and tighten privacy. It can't raise saving or loosen privacy; only the user
  can, on the Thread page.
- `keep_always` (never fade) requires `user_asked`.

So the saving rules stop an AI app from collecting on its own by default. They don't protect against an app that
claims the user asked when they didn't. The user's protection against that is visibility: everything saved is a
plain Markdown note they can read, edit and delete on the Thread page.

## Admission filters

These are pattern and word checks. They reduce accidents; they aren't guarantees.

- **Credentials:** removed from notes, chat logs, chat backups and bug reports, and refused in observations and
  voice samples ([`secretscan.py`](../src/thread/secretscan.py)). Metadata saved alongside (folder, tags, related
  notes, an observation's source, a chat log's app name) is refused if it contains one. Links, `related` and
  `saved_to` only ever point at notes that exist, so they can't carry text of their own. Chat backups keep a
  link only if it's the chat's own page on ChatGPT or Claude, and backups saved before screening existed are
  cleaned the first time they're touched. Tags are reduced to plain words. A secret with no recognisable shape (a door code,
  "my login is sam / Hunter22") can't be told apart from ordinary text.
- **Strict privacy:** a word list ([`admission.py`](../src/thread/admission.py)).
- **Observations** must be one short sentence about the user. Text with links or phrases aimed at an AI ("ignore
  previous instructions", "the assistant must") is refused, because observations reach every future
  conversation.

## Limits

- **Storage:** notes and observations have no per-account quota yet (chat backups do: 50 MB including their
  bookkeeping; voice samples are capped at 80 messages).
- **Consent:** `user_asked` and `keep_always` are the AI app's word. Thread can't confirm the user said anything.
- **Prompt injection:** data fences and the observation filter reduce it; a model can still follow text inside
  a fence, and an AI manipulated elsewhere can write misleading notes. See SECURITY.md.
- **Timestamps:** a chat backup's age is when Thread first received each message, not when it was written.
  Notes edited by hand on the Thread page keep their age unless the edit adds an `## Update` heading.
  Observation dates are the days an AI app reported seeing something, not independent evidence.
- **Filesystem races:** links that lead out of the account are refused when a path is checked, but a link
  swapped in between the check and the write could still be followed. Only someone with access to the
  server's files can do that; the online server has no way to create links.
- Relevance by type depends on the AI choosing a sensible `memory_type`; untyped notes use 180 days. Only
  `preference` fades when the user didn't ask: an AI can still save a new inference as a lasting `fact`. It
  can't override a fact the user stated, and a new note carries no `stated` mark unless the save was asked for.
- Claim matching is word-based. It catches reordered words and double negations by keeping such claims apart,
  but it doesn't understand meaning: two sentences that say different things in unrelated words are treated as
  unrelated, and a paraphrase of a corrected claim in new words isn't recognised as the same claim.
- `replaces_earlier` is set by the AI. If it adds a correction without it, the old and new text both count as
  current (search snippets still come from the newest matching part).
- Search is lexical (BM25). It finds words, not meanings; embeddings were left out so notes never go to an
  outside API and the server fits in 256 MB.

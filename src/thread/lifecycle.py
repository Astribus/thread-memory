"""Every number that decides how long Thread keeps a memory and how much it counts, in one place.

Thread separates four ideas that are easy to blur together:

- Retention: how long the data is stored at all. Notes and observations are kept until the user deletes
  them. Voice samples keep only the newest VOICE_MAX_SAMPLES (older ones are dropped when new ones come in).
  Raw chat backups and the trash expire on their own.
- Relevance: how much a memory should count for the conversation happening now. This is what the
  half-lives below control. A memory with low relevance is still stored; it just ranks lower or is left
  out of what the AI is shown.
- Confidence: how sure Thread is that something is true. For observations this grows with repeated
  sightings on separate days; a correction (an observation that says the opposite) supersedes the old one.
- Validity: whether something still applies. A note can carry `valid_until: YYYY-MM-DD` (through the end of
  that day in the user's time zone) or an exact time with its UTC offset; after that it is left out of current
  context and marked expired in history search instead of being deleted.
- Supersession: a corrected observation, or the text before a note's correction, is kept as history and
  never counted as current again unless the user says so.

Two retrieval policies use these numbers (docs/MEMORY.md): current context (catch_up, the instructions)
leaves out what is expired, superseded or faded below CONTEXT_MIN_SCORE; history search (search_memory)
keeps everything findable, weighted down and labelled.

These are engineering defaults picked to be easy to reason about, not measured constants. Change them
here, not in the modules that use them. Units are in each name (days, seconds, bytes).
"""

# ---- Relevance half-lives for fingerprint observations (days) ----
# A sighting counts 1 today and half as much after one half-life. Stable traits (how someone writes or
# thinks) change over months; what they're doing "right now" changes over a couple of weeks.
OBSERVATION_HALF_LIFE_DAYS = {
    "voice": 120,      # writing style shifts slowly
    "thinking": 90,    # reasoning and decision habits
    "working": 90,     # how they want help
    "learning": 60,    # what they know changes each semester
    "taste": 60,       # tools and aesthetics
    "patterns": 45,    # habits and recurring struggles
    "now": 14,         # current goals, deadlines, projects: stale within weeks
}

# Adaptive observations whose score falls below this are left out of the AI's context (still kept in the
# note and shown on the Me page). 0.125 = one sighting three half-lives ago (6 weeks for "now", ~1 year for
# "voice"). It doesn't apply to observations marked `keep: always` (the user asked for them to be kept
# for good): those never fade and are always shown, until the user edits, forgets or corrects them.
CONTEXT_MIN_SCORE = 0.125
STRONG_SCORE = 1.5     # "strong" label: about two recent sightings
FADING_SCORE = 0.35    # "fading" label: one sighting about 1.5 half-lives ago

# Current context leaves out notes of a fading type (project, goal, episode, note, chat logs) whose decay
# 0.5 ** (age / half_life) is below CONTEXT_MIN_SCORE: the same three half-lives as observations (90 days for
# a goal, 42 for a chat log). History search still finds them, labelled "may be out of date".

# ---- Voice samples ----
VOICE_HALF_LIFE_DAYS = 120   # same as the "voice" observation category: older messages weigh less in the style guide
# A sample whose weight falls below CONTEXT_MIN_SCORE (about a year old) stays stored but stops shaping the guide.
VOICE_MAX_SAMPLES = 80       # newest kept; older ones drop off

# ---- Note and chat-log search (relevance only; nothing is deleted) ----
# The recency weight is FLOOR + (1 - FLOOR) * 0.5 ** (age / half_life), so an old note that matches well
# still beats a new note that barely matches: age can cost at most 40% of the score.
SEARCH_RECENCY_FLOOR = 0.6
# A note's age is counted from its newest "## Update YYYY-MM-DD" heading (each time something was added),
# else its `date:` front matter: dates Thread writes when content changes, never the file's modification
# time, so a rename, a link added, a migration or a backup restore doesn't make a note look new.
# Half-life by the note's `memory_type:` (None = relevance never fades with age):
NOTE_TYPE_HALF_LIFE_DAYS = {
    "fact": None,         # lasting facts (their major, a birthday, a definition): true until changed
    "preference": None,   # something the user said they want; holds until they change it
    "reference": None,    # material to look things up in: age doesn't make it less true
    "deadline": None,     # counts fully until its valid_until date, then EXPIRED_WEIGHT
    "project": 90,        # an active project fades if it isn't touched for a season
    "goal": 30,           # a temporary goal fades within a month unless it's updated
    "episode": 60,        # what happened once (a meeting, a study session)
    "note": 180,          # not classified, including every note written before types existed
}
DEFAULT_NOTE_TYPE = "note"
NOTE_HALF_LIFE_DAYS = NOTE_TYPE_HALF_LIFE_DAYS[DEFAULT_NOTE_TYPE]
CHAT_LOG_HALF_LIFE_DAYS = 14   # chat logs: what happened in one conversation goes stale fast
CATCH_UP_MAX_DAYS = 14         # the furthest back catch_up looks for recent chats (also how long chat activity is indexed)
EXPIRED_WEIGHT = 0.3           # a note past its valid_until date
# Notes that never fade whatever their type: the profile (the user's own rules), the fingerprint notes
# (every line carries its own dates and is weighed separately), and any note with `decay: none`.
NO_DECAY_VALUES = {"none", "never", "permanent"}

# ---- Retention (data is actually removed) ----
CHAT_BACKUP_RETENTION_DAYS = 10   # raw chats from the extension, per message from when Thread first saw it
TRASH_RETENTION_DAYS = 30          # deleted notes and forgotten observations stay undoable this long
TOMBSTONE_RETENTION_DAYS = 365     # hashes of expired chat messages, so a re-upload can't restart their clock
# (Bookkeeping only. What the user deliberately excluded never expires: a chat they deleted stays out of the
# backup and a forgotten observation isn't relearned automatically, however long ago it was.)
SWEEP_INTERVAL_SECONDS = 60 * 60   # online server: how often expired chats and old trash are removed

# ---- Limits ----
CHAT_BACKUP_MAX_BYTES = 50 * 1024 * 1024   # per account; uploads past this are refused, not silently dropped

# Where each kind of memory lives and how it is treated: docs/MEMORY.md.


def decay(age_days: float, half_life_days: float) -> float:
    """0.5 ** (age / half-life), with future dates treated as today."""
    return 0.5 ** (max(age_days, 0.0) / half_life_days)


def recency_weight(age_days: float, half_life_days: float | None) -> float:
    if half_life_days is None:
        return 1.0
    return SEARCH_RECENCY_FLOOR + (1 - SEARCH_RECENCY_FLOOR) * decay(age_days, half_life_days)

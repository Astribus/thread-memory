# Security

## Reporting a problem

Please report vulnerabilities privately through GitHub's "Report a vulnerability" (Security → Advisories) on
this repository rather than in a public issue.

This is a personal project with no hosted service and no bug bounty, so expect best-effort replies.

## What's in place

- **Credentials.** Passwords are scrypt hashes. Sessions, OAuth access/refresh tokens, invite codes and extension
  backup keys are stored only as SHA-256 hashes, so a copied `accounts.json` can't be replayed.
- **Encryption at rest.** Canvas tokens, Canvas feed links, Google refresh tokens and TOTP secrets are sealed with
  Fernet (AES-128-CBC + HMAC-SHA256) using `THREAD_SECRET_KEY`, a deployment secret kept off the data volume.
  The online server refuses to start without it.
- **Sign-in.** Per-account lockout (5 failures / 15 minutes) and a per-IP limit; constant-time comparison for
  unknown emails; optional TOTP two-step sign-in with replay protection and scrypt-hashed recovery codes; step-up
  re-authentication for export, password change, 2FA changes and new backup keys; "sign out everywhere else".
- **OAuth for AI apps.** OAuth 2.1 with PKCE, strict redirect-URI validation (https, loopback, or a custom
  scheme), audience-bound tokens (RFC 8707), refresh-token rotation with reuse detection, and a warning plus a
  typed password for apps that aren't on a short allowlist.
- **Web.** CSP with a per-response script nonce, HSTS, `nosniff`, no framing, Origin checks on every form POST
  (including sign-in and sign-out), SameSite cookies, HTML escaping of note titles.
- **Outbound requests.** Canvas feed fetches and syllabus downloads are limited to public addresses and
  re-checked against the address actually connected to (SSRF and DNS rebinding), with size caps. A Canvas address a user types must be a public
  https host; the Canvas token is never sent to a "next page" link on another host; syllabus PDFs follow redirects
  one hop at a time, each hop checked, and the size limit is enforced while downloading.
- **Account isolation.** Every path that comes from an AI tool, the web page or a link goes through one check that
  refuses absolute paths, `..`, links that resolve outside the account, and Thread's hidden folders (the trash and
  its own bookkeeping). Writes, new folders, folder notes and trash restores are refused if a folder or note on
  the way is a link that leads out of the account. Account folders are mode 700 and the server runs with umask 077.
- **Memory admission.** Saving mode ("only when I say") and strict privacy are checked by the server, not just
  asked of the AI. An AI app can lower the saving mode or tighten privacy, never the reverse. Text that looks
  like a credential is removed from notes, chat backups and bug reports, and refused in learned observations and
  voice samples. Learned observations that contain links or read like instructions to an AI are refused.
  See [docs/MEMORY.md](docs/MEMORY.md) for what is kept, for how long, and how corrections work.
- **Prompt injection.** Notes, backed-up chats, learned observations (including the summary placed in the
  server's instructions), Canvas text and calendar events returned to the AI are fenced with a random
  per-response marker (so stored text can't fake the end of the fence) and labelled by origin, and the
  instructions tell the AI to treat them as content, not commands.
- **Caching.** Private API responses and the memory download are sent with `Cache-Control: no-store`.
- **Proxies.** Forwarded headers are trusted only from `THREAD_TRUSTED_PROXIES` (default `127.0.0.1`; the Fly
  config sets `*` because Fly's proxy is the only way in).

The threat model is in [docs/SECURITY-threat-model.md](docs/SECURITY-threat-model.md).

## Known gaps

- scrypt runs at N=2^14 to fit a 256 MB machine; OWASP recommends 2^17.
- No email verification or password-reset email (there is no mail provider); support resets go through
  `thread-admin`.
- No passkeys/WebAuthn.
- No key rotation tooling for `THREAD_SECRET_KEY` yet.
- The credential and strict-privacy filters match patterns and words. They reduce accidents; they are not a
  guarantee.
- Deleting data in Thread can't delete copies an AI app already received.
- **"The user asked" can't be verified.** Saving tools take `user_asked`, and "only when I say" mode, strict
  privacy and `keep_always` rely on it. Thread can't see the conversation, so an AI app that falsely claims the
  user asked can save anyway. The saving rules stop an app from collecting on its own by default; they aren't
  independently verified consent. Everything saved stays visible and editable on the Thread page.
- **Prompt injection is reduced, not solved.** Fences and labels are instructions to the model, and a model can
  still be talked into following text inside them. Remaining paths: a note, chat backup, Canvas page, syllabus
  or calendar event containing instructions an AI follows anyway; an AI that was manipulated elsewhere writing
  misleading notes or observations (the observation filter catches only obvious cases); and `me.md`, which is
  sent as instructions on purpose because only the user writes it (AI tools can only make the saving and
  privacy lines stricter), so anyone with access to the user's Thread page or files can change how AI apps
  behave. Tools that change settings or delete data are limited
  (AI apps can't loosen saving or privacy) but `forget_about_user`, `add_to_calendar` and `report_bug` can
  still be called by a model that was misled.
- Notes have no per-account storage quota yet (chat backups have one, which includes their bookkeeping).
- **Memory metadata.** A note's folder, tags and related links, an observation's source, a chat log's app name
  and a chat backup's link and ids are screened like the text: credentials are refused, links point only at
  notes that exist, and tags are reduced to plain words. `remember` and `link_notes` can't write into Thread's
  own notes (`me.md`, `fingerprint/`, `chats/`) or its hidden folders. Values stored separately but read together (a
  note's title and text, a chat log's fields, adjacent messages in a chat backup) are screened together, so a
  credential split across them is removed from each. Course names and items from Canvas are screened before they become folder names or
  notes, and strict privacy applies to them. These checks rely on the same pattern matching as the rest of the
  credential filter.
- The Canvas cache (`canvas-cache/`) holds Canvas's own answers verbatim for minutes to a week, so tools can
  answer without asking Canvas again. It is owner-only, not searched as memory, and not screened.
- A chat backup's bookkeeping file counts only if it has the expected shape (an empty or partial object is
  treated as damaged), and exclusions from both copies are kept. If neither copy is valid, uploads are refused
  until it is repaired (so a deleted chat can't come back); expired messages are still deleted. Excluding chats
  Thread doesn't hold is limited by the backup quota. One damaged account doesn't
  stop the retention sweep for the others.
- Links inside an account folder are only created by someone with filesystem access (the online server has no
  way to make one). They are refused when they lead out of the account, but a link swapped in between the check
  and the write could still be followed; the online server isn't exposed to this.

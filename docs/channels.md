# Channels

A channel is another door into the same system. Whatever the door, a message
becomes a task (or a project request) and a pending decision goes back out as a
short prompt with one-tap answers. Code: `backend/channels/`.

## The adapter interface

```python
class Channel(Protocol):
    name: str
    def inbound(self, conn, session, msg: InboundMessage) -> InboundResult: ...
    def outbound(self, conn, proposal: dict) -> OutboundPrompt: ...
```

- `InboundMessage(channel, text, sender, meta)` — what arrived.
- `InboundResult(message_id, task?, proposal?, project?)` — what it became.
- `OutboundPrompt(proposal_id, text, answers)` — `answers` are one-tap
  `Answer(label, decision, option?)` where `decision` is `accept`, `reject` or
  `answer` (with an option key). One verb per item.

Adapters call the shared `handle_inbound(conn, session, msg)`, so every door
follows the same rules:

1. The message is stored in `channel_messages` (direction `in`) before anything else.
2. The text is untrusted data. It is never executed or parsed as commands; it
   becomes `spec.instructions` of a queued task, which still passes the normal
   gates. URLs in it are copied to `spec.urls` for research tasks.
3. Default: a one-off task in the Inbox project. The kind (`research`, `build`,
   `ops`, `chore`) is guessed from simple keywords.
4. Text starting with `project:` or `new project` creates a project and asks the
   planner for a plan proposal; if the engine or planner is unavailable it
   becomes a `scope` proposal for a person to route.

The session (and so the tenant) always comes from the adapter's own
authentication, never from the message.

Outbound prompts are built by `decision_prompt(proposal)`; taps are applied
through the engine's resolve door (`backend.engine.proposals.resolve_proposal`),
the same path as the web app's buttons.

## Built-in adapters

**Web** (`web.py`, always on): `POST /api/channels/web/inbound {text}` →
`{task?, proposal?, project?}`; `GET /api/channels/web/outbox` → pending
decisions as prompts.

**Telegram** (`telegram.py`, optional): long-polls the Bot HTTP API
(`getUpdates`, `sendMessage` with an inline keyboard, `answerCallbackQuery`).
Off unless `TELEGRAM_BOT_TOKEN` is set. Only chats listed in
`TELEGRAM_ALLOWED_CHATS` are accepted (`chat_id[:user email]`, comma separated;
bare ids act as `TELEGRAM_USER_EMAIL`); each chat acts as that existing user.
Messages from other chats are dropped unread. Authorization is per person: in a
group chat only senders whose own user id is also listed are heard, and a
button tap always acts as the person who tapped (`callback_query.from.id`).
After each poll the loop pushes every allowed chat the pending decisions it
has not been sent yet (tracked as outbound `channel_messages`, up to 10 per
chat per poll). The bot token is never logged: request logging is silenced
and errors are redacted. Run it as a separate process:
`uv run python -m backend.channels.telegram`.

## Writing a new adapter

1. Implement `name`, `inbound` (usually just `handle_inbound`) and `outbound`
   (usually `decision_prompt`).
2. Map the transport's identity to an existing user and build a `Session` from
   it; reject anything you cannot map.
3. Send prompts with their answers rendered natively (buttons, quick replies);
   encode `(proposal_id, answer key)` in the callback (the decision or option
   KEY, never a position) and look the answer up again server-side among the
   answers currently offered — never trust a decision string from the transport.
   Authorize the person who tapped, not the conversation it happened in.
4. Record outbound prompts with `record_outbound` so the conversation is auditable.
5. Test with a mocked HTTP transport; tests never touch the network.

## iMessage (local, the owner's own Mac)

`imessage.py` is the easy way, for a self-hosted box that is a Mac signed into
Messages with **the owner's own account**. It is **untested on a real Mac**
(this repository's CI runs on Linux: it is unit-tested against a fixture
`chat.db` and a fake `osascript`).

| Piece | Detail |
|---|---|
| On | only with `IMESSAGE_ENABLED=1` on macOS; otherwise it refuses to start and says why |
| Inbound | polls `~/Library/Messages/chat.db` (`IMESSAGE_DB`) opened read-only (`message`, `handle`); a first start begins at the newest message; the last `ROWID` handled is kept on inbound `channel_messages.meta.rowid` |
| Who | `IMESSAGE_ALLOWED_HANDLES` = `handle[:user email]`, comma separated (bare handles act as `IMESSAGE_USER_EMAIL`); other senders are dropped |
| Outbound | `osascript` with list args, no shell; handle and text are argv of a fixed script, never interpolated into AppleScript |
| One tap | no buttons: `#7 … Reply 1 to accept, 2 to reject.` (or option numbers). A bare number answers the newest open prompt; `7.2` answers prompt 7. The number maps to the answer's meaning stored at send time and is checked again against the answers currently offered |
| Permissions | the process needs Full Disk Access (to read `chat.db`) and Automation access to Messages |
| Run | `uv run python -m backend.channels.imessage` |

It drives one person's account on their own machine. For anything
multi-user — a business reaching customers — use the platform's
business-messaging programme through an approved provider (business
registration, customer-initiated conversations, AI replies labelled, a way to
reach a person); that adapter would be Telegram-shaped (provider webhook →
`handle_inbound`, list pickers as one-tap answers). Relays that reverse-engineer
the protocol are not supported.

## Channel status

`GET /api/channels` → `{channels:[{key, name, enabled, configured, detail}]}`
for `web`, `telegram`, `imessage`. It never returns a token or a handle.

## Sign-in links over a channel

With `MAGIC_LINK_VIA_CHANNEL=1` a sign-in link is also sent to the Telegram
chats / iMessage handles the operator mapped to that exact email (only for an
existing account). See `backend/auth_delivery.py`: log (default), SMTP
(`SMTP_URL`), channel. The link page carries Open Graph / Twitter tags and a
static preview image (`/api/auth/preview.png`) that name the instance, never an
account, and look the same for any token.

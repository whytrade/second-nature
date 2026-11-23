# Setting it up

Written for an agent (or a person) asked to "set this up for me". Follow it top to bottom.
Every step says what you should see; if you see something else, stop and fix that first.

## 1. Ask the person, and nothing else

1. **Where should it run?**
   - **This computer.** Only this computer opens it.
   - **This network.** Phones and other computers at home or in the office open it too.
   - **A server.** A box or a rented server: opened from anywhere, over https, sign-in by email.
2. **For a server only:**
   - the address people will open (a name they control, such as `work.example.org`);
   - the mail account that sends sign-in links: host, port, user name, password, and the
     from address.

Do not ask about models, ports, folders or settings. A model is connected in the app (step 5).

## 2. Never

- Never open it to the internet without TLS. This computer and This network are for a
  home or office network only; a server always has the TLS proxy in front (section 4).
- Never print, copy, move, serve or delete `keys/updater.key` in the data folder, or any
  key or password. Do not show `.env` in a chat or a log.
- Never seed demo data into a real install (`make dev` and `make seed` do; `make start` does not).
- Never use `make dev` for a person's install: it is the developer stack, with shortcuts that
  are only safe on a developer's own computer.
- Never type an API key for the person, and never pick a model name for them.
- Never edit the file `reach` in the data folder. Where it runs is changed in the app.

## 3. This computer, or This network

Both start the same way. This network is one more choice in the app, at the end.

**Needs:** `git`; `uv`; Node.js 20 or newer (the first start builds the screens); a database:
Docker, or Postgres 16. `make start` checks all of this and names what is missing, with where
to get it.

1. Get the code and go into its folder:
   ```sh
   git clone <the repository address> second-nature
   cd second-nature
   ```
2. Start it:
   ```sh
   make start
   ```
   The first start builds the screens (a minute or two). The last line is:
   ```
   Open http://localhost:8000
   ```
   It keeps running in that terminal (Ctrl-C stops it). Running `make start` again while it
   runs only prints the same line.
   - `This computer needs:` and a list: install what it lists, then `make start` again.
   - `Another program is using port 8000.`: start it on another port with
     `PORT=8010 make start`; the address is then `http://localhost:8010`.
3. Check that it answers:
   ```sh
   curl -s http://localhost:8000/api/health
   ```
   Expected: `{"status":"ok","db":true}`
4. The person opens `http://localhost:8000` on this computer, types **Your name** and
   **Workspace name**, and presses **Continue**. Expected: their workspace's home screen. On
   this computer the name is all it takes; no email, no password.
5. **This network only.** The person opens **Settings → Where it runs** and picks
   **This network**. Only the workspace owner, on this computer, sees that choice. The row
   then shows the address other devices open. Check from this computer, with that address:
   ```sh
   curl -s -o /dev/null -w '%{http_code}\n' http://<that address>/api/health
   ```
   Expected: `200`. (Before the choice the same check gives `403`: everything but this
   computer is refused.) Picking **This computer** again closes it at once.

To have it start with the computer, ask the person first, then add `scripts/start.sh` to what
their computer runs at sign-in.

## 4. A server

**Needs:** a Linux box with Docker (with `docker compose`); a name (such as `work.example.org`)
whose DNS record points at the box; ports 80 and 443 open to it; the mail account from step 1.

1. On the box, get the code:
   ```sh
   git clone <the repository address> second-nature
   cd second-nature
   ```
2. Write `.env` next to `docker-compose.yml`, readable only by its owner:
   ```sh
   umask 077
   cat > .env <<'EOF'
   PUBLIC_URL=https://work.example.org
   SMTP_URL=smtp://<user>:<password>@<mail host>:587
   SMTP_FROM=<the from address>
   POSTGRES_PASSWORD=<a long random string, made once>
   EOF
   ```
   `smtp://…:587` uses STARTTLS; `smtps://…:465` uses TLS. Make the password with
   `openssl rand -hex 24`, before the first start (the database keeps the first one). A hosted
   database instead of the one in the box: add `SERVER_DATABASE_URL=postgresql://…?sslmode=require`.
3. Start it:
   ```sh
   docker compose --profile app up -d --build
   ```
   The first build takes a few minutes. Check:
   ```sh
   docker compose --profile app ps
   ```
   Expected: `postgres` (healthy), `app` (healthy), `tls` (running).
4. Check that it answers over https, and that plain http goes to https:
   ```sh
   curl -s https://work.example.org/api/health
   curl -s -o /dev/null -w '%{http_code}\n' http://work.example.org/
   ```
   Expected: `{"status":"ok","db":true}`, then `308`.
   If the first fails, `docker compose logs tls` says why (usually DNS not yet pointing here,
   or port 80 or 443 closed).
5. The person opens `https://work.example.org`, types **Your name**, **Workspace name** and
   **Email**, and presses **Continue**. Expected: a sign-in email within a minute; its link
   signs them in. No email: `docker compose logs app | grep -i smtp` (never copy a sign-in
   link out of a log for anyone).
6. In the app, **Settings → Where it runs** says **A server · work.example.org**. There is
   nothing to switch there; who reaches it is decided here (TLS, `PUBLIC_URL`, the mail).

## 5. Connect a model

In the app: **Settings → Model → Connect** (the owner). Either an endpoint with an API key
(the person pastes their own key into the app), or, on this computer or network, a model app
this computer is already signed in to with the person's own plan. The app lists the models
the endpoint offers; the person picks. Expected: the Model row no longer says **Not connected**.

## 6. Another device, another person

- **Another device** (Settings): a code to scan with the phone's camera, and **Copy link** to
  open on another computer. The link alone signs that device in: once, and only for a short
  while. On This computer the row says **This computer only**; opening it offers
  **This network** first (the owner, on this computer).
- **Invite someone** (Settings, the owner): the same, for a new person; they type their name
  (and, on a server, their email).

## 7. Update later

- **This computer / This network:** stop it (Ctrl-C), then
  ```sh
  git pull
  make start
  ```
  It updates the database and rebuilds the screens itself. Workspaces, files and the choice
  of This computer or This network stay.
- **A server:**
  ```sh
  git pull
  docker compose --profile app up -d --build
  ```
  Then the health check from section 4, step 4. Data, the certificate and the update key
  stay on their volumes (`pgdata`, `appdata`, `tlsdata`); never remove a volume.

## Where things are

- Files: **Settings → Where it runs → Files**. On macOS `~/Library/Application Support/second-self`,
  on Linux `~/.local/share/second-self`; on a server, the `appdata` volume.
- What `make start` wrote while starting: `second-self-start.log` in the system's temporary folder.

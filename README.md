# OpenRivals

Play ACE Online EP4.6 in your own world, or invite a friend into it. The
dashboard puts server controls, pilots, saves, world settings and the game
launcher in one place. This guide follows the buttons you see in the dashboard;
you do not need to run SQL commands to play.

> **Preview status:** A full Windows bundle has been built locally, but the
> native game assets have **not** been published as GitHub Release downloads.
> A source checkout or source tag is not a playable installer. Fresh-PC setup
> and two-physical-PC multiplayer have not yet passed acceptance testing.
> The screenshots below are from a development installation with its game
> servers stopped and a blocked SQL check, **not** a successful server test.

## Open the dashboard

If you already have a prepared installation, launch `OpenRivals.exe`. In a
prepared source checkout, double-click `OpenRivals.pyw` (Python 3.11+ and the
dependencies in `pyproject.toml` are required). The dashboard opens in your
browser. Keep it open while playing; closing just the browser tab does not
necessarily stop the panel or its servers. Use **Close panel server** in the
sidebar after exiting the game and stopping its servers.

An eventual authorized full Windows bundle is intended for 64-bit Windows
with about 15 GB free and Edge or Chrome. Its Setup EXE and **all** matching
runtime parts must be downloaded into the same folder and run as a fresh
installation. Do not mix versions, unpack the parts yourself or overwrite
an existing installation. No separate Python or SQL download is needed with
that bundle. See [the technical guide](docs/DEVELOPMENT.md#windows-download)
for the installer and source-build details; do not assume the bundle is
available on GitHub yet.

## First run: check and start the servers

1. Open **Server & panel** in the left menu. Click **Check setup** under
   **Install / set up**. This checks prerequisites without installing anything.
2. Scroll to **Installation diagnostics** and click **Refresh checks**.
   Look for **READY** on the client package, server package, SQL Server and
   pilot/inventory checks. A file-presence check alone does not prove that
   SQL or the game servers work. If a check says **BLOCKED**, read its message;
   do not launch the game or erase your saves to work around it.
3. If this is a fresh, complete installation, click **Install / set up** and
   approve Windows' administrator prompt. If asked to restart Windows, do so,
   reopen the dashboard and click **Check setup** again. Existing initialized
   databases are migrated rather than replaced. The **Recovery if setup
   fails** actions can remove progress; do not use them as routine setup.
4. Once setup and diagnostics are ready, click **Start local servers** under
   **Local server runtime**. Watch the startup milestones and wait for the
   status to say **RUNNING**. Starting servers does *not* launch the game.
   If startup fails, use **Refresh checks** and read the reported error.
5. To verify actual play, create/select a game pilot as described below, go
   to **Play**, click **Launch client**, and confirm you can enter your world.
   A green file check is not a substitute for entering the game.
6. When finished, exit the game normally first. Then return to
   **Server & panel** and click **Stop all game servers**. **Restart game
   servers** does a clean stop/start when you change server settings; connected
   guests should leave before you stop or restart.

![Server & panel with setup and local server controls, captured while SQL was unavailable](docs/images/server-setup.png)

*The buttons above are real; the pictured **STOPPED** state is an example of
what to check before trying to launch.*

## Create a pilot and launch the game

1. Open **Pilots & saves > Pilots & profiles**. Enter a name, portrait and
   preferred nation, then click **Create profile**. Select the profile from
   **Active pilot** at the top.
2. For a new account, click **Create game pilot** on that profile while the
   local database is available. The launcher profile by itself is **not** a
   saved in-game character. A new game pilot starts in the tutorial; choosing
   a preferred nation in the launcher does not change the character's in-game
   nation. Choose ANI or BCU in the game when the tutorial allows it.
3. Start the servers, open **Play**, then click **Launch client**. If the
   button is disabled, read the explanation beside it and return to
   **Server & panel** to resolve blocked checks.

![Play page showing the launch button and friend-join controls while the servers are stopped](docs/images/play.png)

## Configure the home world

- **World tools > Home world & multipliers:** set **Experience**, **Drops**
  and **SPI** multipliers. `1` means normal; `2` means twice the relevant
  reward. These scale eligible monster rewards, not shop prices, wallet edits
  or fixed mission rewards. Drop chances cannot exceed 100%.
- On the same page, set **NPC respawn speed** and **Population** for ordinary
  NPCs. Faster respawn means shorter waits; high population can hurt
  performance and is limited by the game's map capacity.
- Click **Save world settings**, then **Server & panel > Restart game
  servers** (after exiting the game and asking guests to leave). Saved settings
  are for the *next* server run; the page distinguishes saved values from
  values currently applied. Friends visiting your world use your server's
  settings.

![World tools page with reward multipliers, NPC spawning and Save world settings](docs/images/world-multipliers.png)

Other useful pages:

| Where | What you can do |
| --- | --- |
| **World tools > Live map** | See online pilots and live NPC positions, select an NPC to inspect drops, or inspect a pilot's last-saved mission progress. The servers must be running; saved data can lag behind play. |
| **World tools > Rewards & economy** | Configure mission credit rewards, destruction auctions and inspect the local buy-now market. Read each page's prerequisites before changing rules. |
| **Happy Hour** | Choose a nation/server plan, set an overall date range and weekly hours/bonuses, then click **Save Happy Hour plan**. Enter `25` for **+25%**, not 25x; dates use the host PC's local time. Changes apply after the next server start. |
| **Events** | View active/upcoming events, select an event to set its activation dates, and inspect level-up rewards. Re-granting a reward adds another copy; it does not undo a previous claim. |
| **Client** | Choose display mode and resolution for the next launch with **Save display settings**; this does not resize a running game. |
| **Pilots & saves > Gears & progression** | Inspect characters and saved missions, or edit offline level/unspent points using **Save progression & checkpoint**. |
| **Pilots & saves > Equipment & inventory** | Inspect the three character slots, equipment, cargo and warehouses. With the game and servers stopped, select a cargo item to change its stack or remove it. |
| **Pilots & saves > Add items & currency** | Search the item catalogue, stage items, then click **Add to cargo** once. Currency quick-`+` buttons only stage a change; click **Add amount** or **Set balance** to save. |

Offline save editors require the client and local servers stopped and make
before/after account checkpoints. The inventory and mission views show the
last saved state, not necessarily what is currently in the running game.

## Play with a friend

Both PCs need the **same updated build** and completed setup. This flow still
needs end-to-end testing on two real PCs.

1. **Host:** start your local game servers. The home world accepts friends
   automatically; there is no separate Host button. For LAN, share the local
   network address shown on **Play**. For internet play, share your public
   IPv4/domain and forward **TCP 15105** on the router to the host PC;
   Windows Firewall may also need to allow it. CGNAT can prevent hosting.
   Do **not** forward SQL, dashboard or native game ports.
2. **Guest:** exit the game, choose your local pilot, enter the host's address
   in **Play > Host address**, and click **Join**. You do not type a port.
   Your local servers stop automatically and your account is transferred.
3. Keep the dashboard open. During a healthy away session it requests a local
   checkpoint about every four minutes and syncs on normal return. Use
   **Checkpoint now** when available, or **Return to solo** after exiting the
   game. If the host disappears, the dashboard can recover only to the
   **latest checkpoint already received locally**; unsynced progress may be
   lost. Timed items can shift when PCs have different time-zone offsets.

Guest-visible character names currently get a new suffix on each new join;
name-based in-game friend entries may go stale. Do not rely on the native
friends list as a stable multiplayer identity yet.

## Keep your saves safe

- Do **not** delete the installed `data` folder or local SQL databases to
  bypass a setup problem. A fresh installer refuses an occupied folder; it is
  not an automatic updater.
- For a manual backup, exit the client and stop local servers, then use
  **Pilots & saves > Checkpoint & export pilot account**. The account includes
  all its characters. Use **Import checkpoint** only after reading its
  confirmation and compatibility warnings.
- If a server is stuck after an unsafe dashboard exit, close the game first
  and use **Server & panel > Stop all game servers**, then **Restart game
  servers**. These controls do not reset SQL or recover unsaved game progress.

Want to build from source, inspect protocols or troubleshoot SQL? See the
[developer and technical reference](docs/DEVELOPMENT.md). Source changes
require restarting the Python dashboard process; refreshing the browser alone
does not update its backend. The full bundle's third-party assets are not
automatically licensed for redistribution.

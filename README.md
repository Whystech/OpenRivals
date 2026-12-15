# OpenRivals

OpenRivals is a Windows dashboard for playing ACE Online EP4.6 in a local
world or with a friend. It manages the game servers, pilots, saves, world
settings and game launcher.

> **Before you start:** The full game bundle is **not available as a GitHub
> download**. A source tag is not a playable installer. The steps below are
> for an already prepared installation. Fresh-PC setup and two-PC play have
> not yet been verified.

## Start playing on this PC

1. Open `OpenRivals.exe` from your prepared installation. If you are using a
   prepared source checkout, open `OpenRivals.pyw` instead.
2. Click **Server & panel > Check setup**, then **Refresh checks** under
   **Installation diagnostics**. If a check says **BLOCKED**, read the message
   before continuing. On a new complete installation, use **Install / set up**
   and approve the Windows prompt; reopen the dashboard if a restart is needed.
3. Click **Pilots & saves > Pilots & profiles > Create profile**. Select the
   new profile, then click **Create game pilot** on its card. A profile alone
   is not an in-game character. The preferred nation in the profile does not
   change the character's nation; choose ANI or BCU in the game.
4. Return to **Server & panel** and click **Start local servers**. Wait for
   **RUNNING**. Starting the servers does not open the game.
5. Click **Play > Launch client** and enter your world. If the button is
   disabled, read the message beside it and check **Server & panel** again.
6. When you finish, exit the game normally, then click **Server & panel >
   Stop all game servers**. Ask connected guests to leave before stopping
   or restarting. Keep the dashboard open while playing; use **Close panel
   server** after the game and servers have stopped.

![Server setup and local server controls](docs/images/server-setup.png)

*This screenshot shows stopped servers. It is not proof of a successful
server start.*

![Play page with the game launcher and host address field](docs/images/play.png)

## Change your home world

Open **World tools > Home world & multipliers**:

- Set **Experience**, **Drops** and **SPI**. `1` is normal; `2` doubles the
  relevant monster reward. These settings do not change shop prices, wallet
  edits or fixed mission rewards.
- Set **Respawn speed** and **Population** for ordinary NPCs. Higher values
  may affect performance.
- Click **Save world settings**. Exit the game, ask guests to leave, then
  click **Server & panel > Restart game servers** to apply the saved values.

![Reward multipliers and NPC spawning controls](docs/images/world-multipliers.png)

## Other dashboard pages

| Page | Use it to |
| --- | --- |
| **World tools > Live map** | See online pilots and NPCs, inspect NPC drops and view last-saved mission progress. Start the servers first. |
| **World tools > Rewards & economy** | Set mission credit rewards and auction rules, or inspect the local market. |
| **Happy Hour** | Choose a plan, set dates and weekly hours, then click **Save Happy Hour plan**. Enter `25` for a **+25%** bonus. Restart servers to apply changes. |
| **Events** | View upcoming events, set an event's activation dates and inspect level-up rewards. |
| **Client** | Choose a display mode and resolution for the next launch with **Save display settings**. |
| **Pilots & saves > Gears & progression** | Inspect characters and saved missions, or edit progression while offline. |
| **Pilots & saves > Equipment & inventory** | Inspect equipment, cargo and warehouses; edit cargo while offline. |
| **Pilots & saves > Add items & currency** | Stage items and click **Add to cargo**; use **Add amount** or **Set balance** to save currency changes. |

For offline save edits, exit the game and stop the servers first. Inventory
and mission information can lag behind what happens in the running game.

## Join a friend

Both PCs need the same updated build and completed setup. This flow has not
yet passed a two-PC acceptance test.

1. The **host** starts local servers. That automatically hosts the home world;
   there is no separate Host button.
2. The **guest** exits their game, selects their local pilot, enters the
   host's IP address or domain under **Play > Host address**, then clicks
   **Join**. No port entry or certificate approval is needed for a fresh join.
3. To finish, exit the game and click **Return to solo**. If the host becomes
   unavailable, the dashboard can return you only to the latest checkpoint
   **already received on your PC**. Progress after that point can be lost.
   Checkpoints normally transfer about every four minutes, not after each
   mission.

For internet play, the host may need to allow and forward **TCP 15105**.
Never forward SQL, dashboard or native game ports. Guest names currently
change on each new join, so in-game friend-list entries may become stale.

## Protect your saves

- Never delete your installed `data` folder or SQL databases to fix setup.
  The installer is for a new folder, not an automatic updater.
- To make a portable backup, exit the game, stop the servers and click
  **Pilots & saves > Checkpoint & export pilot account**. It includes the
  account's characters. Check the warnings before using **Import checkpoint**.
- If servers remain after the dashboard closes unexpectedly, exit the game
  and use **Server & panel > Stop all game servers** before restarting them.

The screenshots show a development dashboard with its servers stopped and
SQL unavailable; they are not a successful installation test. For setup,
troubleshooting, source builds and technical details, see
[the developer guide](docs/DEVELOPMENT.md). Third-party game assets are not
automatically licensed for redistribution.

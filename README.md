# OpenRivals

Play ACE Online EP4.6 in your own local world, or host a private game for friends.
One dashboard manages the game, servers, pilots and saves.

**Private preview:** the full bundle is available, but fresh-PC installation and
two-PC multiplayer acceptance are not yet verified.

## Download and install

You need **64-bit Windows**, a browser such as Edge/Chrome, and roughly **15 GB
free disk space** for downloads, the game and prerequisites. No separate Python
installation or developer tools are needed.

1. Open [Releases](https://github.com/Whystech/OpenRivals/releases).
   Choose the newest **full Windows bundle**, including prereleases if appropriate.
2. Download these files into the **same folder**:
   - `OpenRivals-Setup-<version>.exe`
   - **Every** `OpenRivals-<version>-runtime.partNNN` file from that same release.
     Do not mix versions; the number of parts can change.
3. Run the Setup EXE and choose a **new, writable folder**. The default is
   `%LOCALAPPDATA%\OpenRivals`. **Do not unpack or join the parts yourself.**
4. When the dashboard opens, go to **Server & panel > Install / set up**.
   Approve the Windows administrator prompt for prerequisite setup.
5. If Windows requests a restart, restart and reopen the installed
   `OpenRivals.exe`, then run setup again.

The bundle already includes matching game/server files, clean database seeds,
Python, and Microsoft's offline SQL Express and legacy DirectX installers.
You do not need to find game files, install SQL manually or run SQL commands.

> **Work/school laptop?** Device policy may block the EXE or its bundled Python
> DLL. That happened on the development laptop. Setup cannot bypass this;
> use an approved PC or ask IT about approved signing. Standalone EXE testing
> remains blocked on that laptop.

## Play solo

1. Create or select your pilot in **Pilots & saves**.
2. Start the local servers from **Server & panel**.
3. Launch the game from **Play**.

Solo play runs a real home-world server and does not require an online game service.
Starting game servers also starts the friend-connection service on TCP 15105;
other PCs can join when Windows Firewall and network settings permit it.
No router forwarding is needed to play on this PC. OpenRivals no longer requires
local-only application firewall blocks or administrator firewall queries to start.
Keep the dashboard open while playing. Exit the game normally before stopping
its servers or closing the dashboard.

**Local reward multipliers (v0.2.7 and later):** save XP, drop-chance and monster SPI
multipliers under **Home world & multipliers**, then restart local servers.
They multiply existing native bonuses, including Happy Hour and equipment:
2x XP with a +25% bonus gives 2.5x XP. Drop chances cap at 100%, and SPI
payouts cap at the native item limit. Fixed mission rewards, shop prices,
trades and wallet edits are not multiplied. The page shows the current run's
values separately from saved settings. Updated native servers are required;
older binaries refuse non-default multipliers instead of ignoring them.
Use the dedicated **Happy Hour** page for
bonus percentages, weekly windows, level limits and finite activation dates.
Enter `25` for a +25% bonus, not +2,500%. Nation and all-nation plans may stack.
Save with clients/servers stopped, then start servers to load the settings.
Set the From/Until hours for each weekday using the host PC's local time.
**Disable this plan** removes its weekly windows from the draft; click
**Save Happy Hour plan** to commit. Other nation/server plans remain unchanged.
The separate NPC population
and respawn controls are implemented and apply after restarting local servers.

The **Live map** uses the game's minimap texture and coordinates. Click an NPC
to select it and inspect configured drops, including mission drops. Chances are
base values before bonuses and may depend on mission or other eligibility.
Pilot HP is live; pilot levels and active missions are last-saved database
values and can lag during play. Select a pilot to inspect saved mission
objectives and progress; the same information is available under **Gears &
progression**. Cargo quantities use the first saved stack, as the game does.
Some mission conditions cannot be tracked from saved data. Manual refresh
requests a new native snapshot. Automatic updates can be set from 1 to 300
seconds; shorter intervals make more frequent requests to the game server.

### Stop, restart or recover game servers

Open **Server & panel > Local server runtime**:

- **Stop all game servers** closes this installation's five native server
  processes, including leftovers detected after an unsafe dashboard exit.
- **Restart game servers** stops them first, then starts a fresh run with your
  saved NPC settings. It will not start duplicates or restart after failed shutdown.
- Exit the game first. An idle hosting session ends automatically; connected
  friends must exit before these controls stop their shared world. A surviving
  client also blocks recovery after reopening the dashboard.

Controls load independently of database checks, so a SQL timeout does not block
Stop all. Detection verifies exact executable paths and retains process handles;
it never kills unrelated processes by name. Shutdown is graceful, not a forced
kill. If Windows denies inspection or a server will not close, the error is shown
and restart is blocked. These controls do not stop or restart SQL Server itself,
and cannot recover progress lost during a crash.

On relaunch, the dashboard automatically tries to close verified leftover native
servers before exposing its controls. An active surviving client blocks cleanup;
close the game before retrying. Normal panel shutdown also closes detected
leftovers. The dedicated SQL service and saved databases are deliberately kept:
they are not duplicate game-server processes, and deleting them would erase saves.

**Install / set up** requests Windows administrator permission when needed.
Clicking the button starts setup; there is no additional approval checkbox.

Inventory reads are cancelled when superseded, and changing the active pilot
clears the previous account's character selection. **Refresh inventory** stays
available after a failed read so a temporary connection error does not trap the view.

## Play with friends

Both PCs need the **same build** and completed first-run setup.

- **Host:** start your game servers. The same home world accepts LAN and internet
  friends; there is no separate hosting button or access-mode dropdown.
  Windows Firewall may need permission for **TCP 15105**. LAN friends use the
  displayed network address; internet friends use your public IPv4 address or
  domain name and require router forwarding for **TCP 15105**.
- **Join:** exit your game, enter the **Host address**, such as `192.168.1.10`
  or `openrivals.com`, and click **Join**. No port needs to be typed: OpenRivals
  uses **15105** automatically. Your local servers stop automatically.

There is one home world, not separate Local/Remote presets. Existing presets
are preserved in settings as `legacy_worlds` during migration; pilot profiles,
saves and the home world's NPC/rate settings are retained. SQL remains on
loopback. Native game servers may listen on LAN interfaces: Windows Firewall
still applies, and you must not forward SQL or native game ports.

Your local pilot is uploaded when joining. Progress is checkpointed back to
your PC about every four minutes while synchronization is healthy, with a final
sync on normal exit. If a connection fails, only progress already received
locally is protected; the dashboard shows recovery actions.

When transferring saves between different time-zone offsets, timed items may
expire earlier or later because their dates are not converted. Both players
need an updated build; older builds still reject offset mismatches.

This is trusted private co-op, **not public-server or anti-cheat software**.
Do not forward SQL, dashboard or native game ports. CGNAT may prevent hosting.
Real two-PC/Internet acceptance is still outstanding.
These controls describe the current source; an older release EXE does not
acquire them just because `main` has changed. Both players need an updated build.

## Saves and updates

Source builds after v0.2.0 include an **offline inventory editor** under
**Equipment & inventory** to inspect loadouts and edit/remove cargo stacks.
**Add items & currency** has an icon catalogue and multi-item staging grid:
set each quantity or use quick grants, then deliver the whole manifest atomically.
Currency cards below it support sliders and exact Set/Add amounts. Quick + buttons
accumulate a pending amount locally; commit once instead of writing on every click.
Compact cargo grids show saved items, remaining editor slots and equipped weight/capacity.
Select a cargo tile to edit it; a smaller read-only grid sits below the currencies.
Exit the game and stop servers first; edits create full-account portable checkpoints.

**Gears & progression** selects actual account characters, shows their saved stats,
and edits native levels 1-120 or grants extra upgrade points. Native leveling gives
one unspent point per level; it does not automatically distribute the six stats.
Downleveling removes corresponding unspent points, not already-purchased stats.
Native point/reset limits and stale-save checks are enforced.

An account can contain up to **three native characters**. The inventory slot
selector shows each character's equipment, cargo and warehouse compartment.
Portable checkpoints and multiplayer transfers carry the **entire account roster**,
with separate character progression and shared balances transferred once.
Both peers need this updated build for multi-character saves.
Different time-zone offsets no longer block imports, but timed-item dates are
not converted and may expire earlier or later.

- **Keep your installed `data` folder and local SQL databases.** Do not delete
  them to get past a setup error.
- This installer is for **new installations**, not automatic updates. It refuses
  existing destination folders rather than replacing your files or saves.
- Only one managed OpenRivals installation is supported per PC.
- For exports, interrupted sessions and moving PCs, see the
  [save and recovery reference](docs/DEVELOPMENT.md#offline-portable-checkpoints).

## Current verification

- The release builder runs the full Python test suite before packaging.
- Three-character SQL save round trips through two encrypted host sessions,
  including secondary-character changes, have been tested. Native live-commit
  acknowledgements were simulated in that test.
- Full source-mode installation verifies every release part and installed file.
- Clean database seeds contain templates, not existing players or accounts.
- Standalone EXE execution, fresh-Windows setup and two-PC acceptance remain
  unverified. No device-policy bypass is included.

The bundle does not itself establish permission for further redistribution.

## Developers

Installing a release and cloning source are **different things**. The installer
provides a playable game, not a Git checkout. `git pull` only works after cloning
the repository. Pulling source does **not** update an already-built EXE or an
already-published release.

After changing Python source, close and reopen the dashboard process to load it.
Refreshing only the browser can show new controls while the old backend is still
running. Exit the game first and use **Stop all game servers** before closing.

### Build another release on an already prepared PC

Use your existing prepared **repository folder**, not the installed EXE folder.
For example, on the original build PC:

1. Exit the game, return any away pilot to solo, stop hosting and stop the native
   servers using the dashboard.
2. Open PowerShell in your checkout:

   ```powershell
   Set-Location 'C:\ACE Online\OpenRivals'
   git status --short
   git pull --ff-only origin main
   ```

   Commit your work before pulling if it overlaps incoming changes; do not
   discard it. If Git reports an error, resolve it before continuing.
3. Make your changes, then test them:

   ```powershell
   python -m unittest discover -s tests
   ```

   If dependencies changed, install the checkout's declared build dependencies:
   `python -m pip install -e ".[build]"`.
4. Commit and push the source you intend to release. On `main`, for example:

   ```powershell
   git add .
   git --no-pager diff --cached --stat
   git commit -m "Describe your changes"
   git push origin main
   ```

   Review the staged file list before committing; keep secrets out of source.
   Contributors without write access should push to their fork/branch and have
   their PR merged first.
5. Build from the same commit:

   ```powershell
   python BuildRelease.py
   ```

   Enter a **new** version/folder name, for example **`Version0.2.3`**.
   Or skip the input window with `python BuildRelease.py --version 0.2.3`.
   The example is not a permanent version: use the next unused version for
   each release. Existing output folders are never overwritten.
6. Wait for **Release ready**. The script runs tests again, rebuilds the Python
   application, exports clean template-only SQL seeds, and packages the matched
   runtime into **`Releases\Version0.2.3`**. A failed build is not a release.
7. Open [GitHub Releases](https://github.com/Whystech/OpenRivals/releases) and
   select **Draft a new release**:
   - Create a new tag, such as **`v0.2.3`**, targeting the exact pushed commit
     built above. `main` is fine only if it still points at that commit.
   - Upload **every file** in `Releases\Version0.2.3`: setup EXE, **all** runtime
     parts, `bundle-manifest.json`, native-source ZIP and `SHA256SUMS.txt`.
   - Add release notes; mark it as a **prerelease** while acceptance is pending.
   - Publish, then download/install and test on a permitted test PC.

The script does **not** commit, push, tag or upload anything. Its version input
labels the release assets/manifest; it does not edit `pyproject.toml`.
It rebuilds Python, **not native C++**: compile and deploy intentional native
changes into the matching runtime before packaging.

### Starting from scratch: install, clone, change, release

1. Follow [Download and install](#download-and-install) and complete dashboard
   setup once. Confirm solo play works. Keep your installer/downloads and back
   up saves before development.
2. Install **Git** and **64-bit Python 3.11+** on the build PC. Clone the source
   into a separate, writable build workspace (or your fork):

   ```powershell
   git clone https://github.com/Whystech/OpenRivals.git C:\Projects\OpenRivals
   Set-Location C:\Projects\OpenRivals
   python -m pip install -e ".[build]"
   ```

   Repository access is required. On later visits, use `git pull --ff-only`
   inside this checkout, not inside the installed game directory.
3. Close the game, stop hosting/native servers and close the installed dashboard.
   Copy the installed **runtime assets**, not its personal `data`, into this
   fresh checkout. Copy its official offline installer media as build inputs:

   ```powershell
   $Installed = Join-Path $env:LOCALAPPDATA 'OpenRivals'
   Copy-Item -LiteralPath "$Installed\runtime" -Destination . -Recurse
   New-Item -ItemType Directory -Path build\sql-media -Force
   Copy-Item -LiteralPath "$Installed\installers\SQLEXPR_x64_ENU.exe" -Destination build\sql-media
   Copy-Item -LiteralPath "$Installed\installers\directx_Jun2010_redist.exe" -Destination build\sql-media
   ```

   Set `$Installed` to your actual install folder if different. These commands
   are for a **fresh** clone without a runtime; do not overwrite a prepared
   checkout's runtime or compiled changes. Keep the SQL service installed/running.
   This checkout is a **build workspace**, not a second configured game install.
   Do not run setup or native servers from both locations. The original game's
   SQL and private configuration remain tied to its install path.
4. Restore the **matching native source** from provenance. The source checkout
   alone contains neither the game assets nor the complete native Git tree.
   Use `native` from this repository only when it matches the downloaded
   runtime; otherwise extract the matching release's native-source ZIP and use
   that folder as `$Native`:

   ```powershell
   $Native = Join-Path (Get-Location) 'native'
   $Snapshot = Get-Content "$Native\snapshot.json" -Raw | ConvertFrom-Json
   foreach ($Server in $Snapshot.deployed_servers.PSObject.Properties) {
       $Binary = Join-Path (Get-Location) "runtime\Server46\Bin\$($Server.Name).exe"
       if ((Get-FileHash -LiteralPath $Binary -Algorithm SHA256).Hash -ne $Server.Value) {
           throw "Runtime/source mismatch: $($Server.Name). Use matching release provenance."
       }
   }
   git clone $Snapshot.upstream source
   git -C source checkout --detach $Snapshot.base_commit
   git -C source apply "$Native\changes.patch"
   Copy-Item -Path "$Native\added\*" -Destination source -Recurse -Force
   ```

   Stop if any command fails. Do not mix arbitrary upstream files with deployed
   binaries. Only clone native sources you have permission to use.
5. Full packaging also needs **Windows PowerShell SQLPS/SMO** and access to the
   dedicated `.\OPENRIVALS` SQL instance created by setup:

   ```powershell
   powershell.exe -NoProfile -Command "Import-Module SQLPS -DisableNameChecking -ErrorAction Stop"
   ```

   If the module is missing, install Microsoft SQL Server tooling that provides
   SQLPS/SMO before continuing. Playable prerequisites are not a guarantee of
   developer tooling. Build using a Windows account allowed to create, back up
   and drop the temporary seed databases. Existing player databases are not
   replaced by the exporter.
6. Make changes in the cloned source, run tests, commit/push and follow steps
   **5-7** of [Build another release](#build-another-release-on-an-already-prepared-pc).
   Test the resulting full bundle on another PC; a source edit does not alter
   the original installed EXE. For a dashboard-only artifact, use
   `python BuildRelease.py --version 0.2.3 --application-only`; this does not
   include the game or a complete installer.

The large build inputs and personal files are Git-ignored. Never upload
`data`, credentials, private keys or a hand-zipped live installation. Publish
only the sanitized output from the builder. Keep existing saves/databases:
the full installer is for a new destination, not an in-place update.

See the [developer and technical reference](docs/DEVELOPMENT.md) for source
setup, builds, native patches, tests and implementation details.

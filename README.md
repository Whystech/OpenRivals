# OpenRivals

Play ACE Online EP4.6 in your own local world, or host a private game for friends.
One dashboard manages the game, servers, pilots and saves.

**Private preview:** the full bundle is available, but fresh-PC installation and
two-PC multiplayer acceptance are not yet verified.

## Download and install

You need **64-bit Windows**, a browser such as Edge/Chrome, and roughly **15 GB
free disk space** for downloads, the game and prerequisites. No separate Python
installation or developer tools are needed.

1. Open the [full Windows release](https://github.com/Whystech/OpenRivals/releases/tag/v0.2.0)
   while signed into a GitHub account with access to this private repository.
2. Download these files into the **same folder**:
   - `OpenRivals-Setup-0.2.0.exe`
   - **All five** `OpenRivals-0.2.0-runtime.part001` through `.part005` files.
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

Solo play runs a real local server and does not require an online game service.
Keep the dashboard open while playing. Exit the game normally before stopping
its servers or closing the dashboard.

## Play with friends

Both PCs need the **same build** and completed first-run setup.

- **Host:** start your local world, then use **Host this world** in **Play**.
  Choose your LAN address. Internet friends: enable **Allow Internet friends**
  and forward **TCP 15105** on your router to this PC; share your public IPv4.
- **Join:** exit your game, enter the **Host IP address**, and click **Join**.
  Your local servers stop automatically. Optional custom port: `IP:port`.

Your local pilot is uploaded when joining. Progress is checkpointed back to
your PC about every four minutes while synchronization is healthy, with a final
sync on normal exit. If a connection fails, only progress already received
locally is protected; the dashboard shows recovery actions.

This is trusted private co-op, **not public-server or anti-cheat software**.
Do not forward SQL, dashboard or native game ports. CGNAT may prevent hosting.
Real two-PC/Internet acceptance is still outstanding.

## Saves and updates

Source builds after v0.2.0 include an **offline inventory editor** under
**Equipment & inventory**: search/add items, change stack quantities or remove
cargo. Exit the game and stop servers first; edits create portable checkpoints.
Catalogue searches support item-type/required-level filters and small hover previews.

Maintainers: run `python BuildRelease.py` for a version-name window. It tests and
builds the current checkout into `Releases\VersionX.X`, ready for manual GitHub
upload. Full builds require the matching runtime and build prerequisites; see
the [developer guide](docs/DEVELOPMENT.md#repeatable-release-launcher).

- **Keep your installed `data` folder and local SQL databases.** Do not delete
  them to get past a setup error.
- This installer is for **new installations**, not automatic updates. It refuses
  existing destination folders rather than replacing your files or saves.
- Only one managed OpenRivals installation is supported per PC.
- For exports, interrupted sessions and moving PCs, see the
  [save and recovery reference](docs/DEVELOPMENT.md#offline-portable-checkpoints).

## Current verification

- **190 tests passed; 11 skipped.**
- Full source-mode installation verifies every release part and installed file.
- Clean database seeds contain templates, not existing players or accounts.
- Standalone EXE execution, fresh-Windows setup and two-PC acceptance remain
  unverified. No device-policy bypass is included.

The repository and release are private. The bundle does not establish permission
for public redistribution.

## Developers

See the [developer and technical reference](docs/DEVELOPMENT.md) for source
setup, builds, native patches, tests and implementation details.

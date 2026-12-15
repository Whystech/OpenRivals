# Developer and technical reference

For downloading, installing and playing, start with the
[player guide](../README.md). This document contains build instructions, native
integration details, save-protocol notes and development history. Run commands
from the repository root, not this document's directory.

A local-first control panel for an ACE Online EP4.6 offline/co-op project.
The panel follows the same general approach as OpenOrbit: Python's standard
library serves a local HTML/CSS/JavaScript interface in an Edge/Chrome app window.
No npm packages, Electron or .NET SDK are needed. Native item pictures use Pillow;
paired multiplayer uses cryptography for its local TLS identity.

## Native reward multipliers (v0.2.7 and later)

The home world's saved `rates` are passed to managed starts/restarts as
`OPENRIVALS_XP_RATE`, `OPENRIVALS_DROP_RATE` and `OPENRIVALS_SPI_RATE`.
The FieldServer validates/caches these at startup and logs the applied values.
The dashboard reports the current run separately from the next saved values;
changing settings does not mutate a running server.

XP multiplies the existing bonus-eligible `GetPlusRateExp` result. Item drops
scale the final native probability threshold, including party/Happy Hour
bonuses, capped at 1,000,000. SPI scales the native monster payout including
party/Happy Hour bonuses, capped at `MAX_ITEM_COUNTS` using double arithmetic
before the integer conversion. Fixed mission payouts, shops, trades and wallet
edits remain unchanged. No Happy Hour rows or item templates are rewritten.
Clients and visiting friends receive the host's authoritative rewards.

`tests\native_reward_rates_test.cpp` exercises the shared native calculations
and validation; compile/run it with the x86 Visual Studio environment.
`tests.test_servers` and `tests.test_panel` cover saved-rate starts/restarts.
The updated FieldServer is required for non-default rates; preflight rejects
older binaries instead of silently ignoring saved values.

## Windows download

The **v1.0.0 full release** includes the exact deployed client assets,
five matching native servers, maps, required protocol headers, freshly generated
template-only database seeds, Microsoft-signed offline SQL Express/legacy DirectX media and
the dashboard with bundled Python. No separate Python, extractor, game-file
placement, SQL download or manual SQL queries are required.

1. Download `OpenRivals-Setup-1.0.0.exe` and **every**
   `OpenRivals-1.0.0-runtime.partNNN` asset from the release into the
   **same folder**. Do not unpack, rename or join the parts yourself.
2. Run the Setup EXE. Choose a **new** writable installation folder (default:
   `%LOCALAPPDATA%\OpenRivals`). Setup verifies all part/file checksums and
   installs the complete matched bundle before opening the dashboard.
3. Use **Server & panel > Install / set up**, approve Windows administrator
   permission and let the dashboard prepare prerequisites and clean databases.
   Windows may require a reboot; reopen the installed dashboard and retry setup.
4. Create a pilot, start the local servers and launch the game from the dashboard.

Allow about **5 GB** for downloaded parts plus **5 GB** for installed files, with
additional space for SQL Express and future saves. The installer reads the parts
directly; it does not require another full-size temporary joined archive.
Executables are unsigned; Windows may show an unknown-publisher warning.
Organization policies may block executables or their bundled Python DLL entirely. Setup does not
bypass those policies; use a policy-permitted PC or organization-approved signing.
`SHA256SUMS.txt` provides independent download checksums; Setup embeds its own
trusted release manifest and verifies every part and extracted file.

Personal saves, SQL credentials, peer keys, logs, crash dumps, client settings,
debug symbols and original populated database backups are excluded. Setup
refuses any existing destination instead of overwriting an installation or saves.
This is a fresh-install release, **not an automatic updater**. Keep the existing
`data` directory and SQL databases; do not delete them to bypass setup checks.
Only one managed installation/dedicated SQL instance is supported per PC.
An existing prepared OPENRIVALS database is migrated in place when setup runs
from a new installation; it is never replaced with packaged seed backups.
Seeds are used only when no OpenRivals databases exist. If the older app's
private game credentials were lost, setup generates a replacement login for
the new installation, so the older app may need its own configuration repaired
before it can connect again. The file installer still requires a new folder;
copy or export existing dashboard profiles separately before retiring an older
installation. A manually deleted SQL program directory is not an uninstall.
Under **Server & panel > Install / set up > Recovery if setup fails**, Open
Microsoft SQL repair launches the verified bundled SQL Express installer.
Select **Maintenance > Repair > OPENRIVALS**, finish the wizard, then click
**Check setup** and **Install / set up**. Microsoft repair can reset SQL
configuration; do not launch the game until setup verifies the loopback
listener. If SQL works but the three dedicated databases are damaged, the
separately confirmed **Reset OpenRivals databases** action replaces only those
databases with clean seeds and deletes all pilots and saved progress. It first
verifies every packaged backup and the dedicated SQL instance. It cannot
repair missing SQL program files or an incomplete SQL service registration.
If Microsoft Repair fails, **Remove OPENRIVALS SQL instance** requires typing
`REMOVE OPENRIVALS SQL` and approving UAC as the same Windows account. The
signed Microsoft SQL installer runs its official per-instance Database Engine
uninstall, not a file/registry deletion. Other SQL instances are not targeted.
Removal does not guarantee deletion of leftover data files or application
profiles. After a successful removal (and any requested reboot), click
**Install / set up** to install SQL and restore clean seeds. If Microsoft
Setup cannot remove a corrupted instance, the action reports failure; inspect
SQL Setup `Summary.txt` on that PC for the Database Engine error. Do not
manually delete shared SQL components or other instances.
Setup reports missing SQL binaries, inconsistent instance registration, UAC
cancellation, and alternate-admin approval separately. First-run acceptance
on the affected PC must be verified before treating a repair as successful.
The bundle does not itself establish permission for further redistribution.

Source users need Python 3.11+ and the dependencies declared in
`pyproject.toml`. Build a Windows application with:

```powershell
python -m pip install -e ".[build]"
python scripts\build_release.py
```

The application-only ZIP is useful for development, but is **not** the complete
game bundle. Maintainers with the exact prepared runtime build the full release:

```powershell
powershell.exe -NoProfile -File scripts\build_clean_seeds.ps1 -OutputDirectory build\clean-seeds
python scripts\build_full_release.py --seeds build\clean-seeds --sql-installer build\sql-media\SQLEXPR_x64_ENU.exe --directx-installer build\sql-media\directx_Jun2010_redist.exe
```

The full builder uses strict runtime allowlists, blanks identity/event lists,
regenerates credential-free configuration, and packages only freshly scripted
schema/template backups whose recorded hashes match. The seed exporter never
deletes or restores source databases. It creates modules before tables for
deferred legacy binding and repairs one obsolete happy-hour insert by explicitly
naming its original 13 columns; newer nullable columns retain their defaults.
Live database definitions are not changed. Exact template row counts, empty
non-template tables and backup checksums are verified before export.

`native\snapshot.json`, `native\changes.patch` and `native\added` preserve the
upstream revision, native modifications and deployed server hashes. To recreate
the native tree, check out that upstream revision, apply the patch with
`git apply`, and copy `native\added` over it. The snapshot also preserves the
undeployed client Alt-handling candidate; the bundle uses the rebuilt
membership-tooltip client, without that Alt-handling candidate.
Do not rebuild over a changed snapshot without preserving its prior version.

Full assets and checksums are generated under `dist\full`. Source-mode extraction
and checksum verification have been exercised with the complete release. The
current laptop's unsigned-EXE policy blocks standalone executable acceptance;
fresh-Windows setup and two-physical-PC acceptance also remain unverified.
This remains a preview, not a claim that those acceptance checks passed.

The client/NPC binaries import `d3dx9_43.dll`; modern Windows alone is insufficient.
Dashboard setup verifies and installs Microsoft's packaged
[DirectX June 2010 side-by-side runtime](https://www.microsoft.com/en-us/download/details.aspx?id=8109)
only if its required x86/x64 helper libraries are absent. It does not replace
Windows' modern DirectX version. Native import inspection found no additional
Visual C++ runtime DLL dependencies for the bundled game/server executables.

## Expanded hologram capsule (source builds after v0.2.0)

Database initialization extends the existing `[Hologram Card] Capsule` reward
pool (206) to every monster definition in the world catalogue. Existing cards,
capsule rewards, weights and monster-drop rates are preserved. Missing targets
receive one canonical reward rather than every duplicate card variant.
New cards allow all four gears (A/B/M/I), retain the standard 30-minute duration
and bonuses, and are capsule-only, with no cash/SPI shop price. Their names start
with `[Hologram Card - Extra]`; monster names are shortened to fit the native
39-byte limit. Player-facing descriptions omit numeric model IDs and unverified-
model boilerplate. The description and dashboard catalogue/inventory retain the
full known creature name; source definitions without names are explicitly
labelled `Unnamed NPC` / `Unnamed creature`, not assigned invented pet names.
Initialization also updates previously generated cards to these rules without
changing original cards, item IDs, owned stacks or capsule reward weights.

Generated item IDs are `10000000 + monster ID`, stable across installations and
portable saves. Conflicts abort the transaction instead of replacing items.
Known base models reuse an existing card's scale; other models use an initial
size-based scale. Bosses, turrets, unnamed and other unusual models have **not**
been visually verified and may need individual scale/animation adjustments.
These cards are temporary disguises, not permanent kill-to-unlock appearances.

Restart the dashboard and local servers after updating source. Before each
client launch, the panel adds generated card metadata to the EP4.6 `omi.tex`
cache, backing up its previous bytes under `data/private/backups` and replacing
it atomically. Server preflight updates the matching `map/Res-Tex/omi.tex`
checksum reference before FieldServer starts; resource checking is not disabled.
Other cache sections and existing non-generated items are kept. Paired players
need the updated dashboard and matching EP4.6 base assets too. No client EXE
rebuild is needed.
The published v0.2.0 installer is unchanged; this is not an automatic updater.

Run the focused checks with:

```powershell
python -m unittest tests.test_transformation_cards tests.test_client tests.test_database
```

Set `OPENRIVALS_TEST_SQL=1` to include catalogue migration integration tests on
the dedicated local database. Their catalogue edits are transactionally rolled
back and do not create or modify pilots or inventory.

## Membership item text and native tooltips

A deployed client rebuild must also match
`runtime/Server46/map/Res-EXE/Engine.atm`, which FieldServer hashes into memory
at startup. Server preflight now backs up and atomically synchronizes this
reference from the installed client before starting native processes. The
local launcher rejects a mismatched pair before authentication with a restart
instruction; remote joining does not compare against an unrelated local server.
Restart the dashboard after updating Python source, then restart game servers.
Do not disable resource checks to accommodate a client rebuild. A stale
reference causes `ERR_MAP_CHECKSUM_NOT_MATCHED` and can leave the client waiting
for server information even though character login initially succeeded.

Membership cards (`Kind=20`, premium attribute `131072`) overload their eight
`DestParameter` / `ParameterValue` pairs: these are **reward quantity / item ID**,
not the attack/defense/fuel effects normally associated with parameters 1/2/3.
The native client now routes only these cards through
`Common/OpenRivalsMembershipTooltip.h`, showing their duration in days and
`Includes: N x <reward name>`. Ordinary item/CPU/weapon effects use the existing
renderer. Missing or invalid reward metadata is shown explicitly.

`MembershipItems.initialize()` corrects known imported names and bundle
descriptions, including the 60-day bundles (2 sets, not 3) and 90-day bundles
(3 sets, not 5). It only replaces recognized imported text with matching native
metadata, preserves custom text, rejects required updates while accounts are
connected, and never changes activation duration, flags, rewards or owned items.
Client/server cache preparation synchronizes only these membership names and
descriptions from SQL, using the existing atomic replacement and content-addressed
backups; all gameplay bytes and other cache sections remain intact.

Build the x86 client with `ProjectAtum.sln /t:ProjectAtum
/p:Configuration=R_Evo /p:Platform=x86`. For the deployed membership-only engine,
use the upstream `ShuttleChild.cpp` during compilation: the separate Alt-steering
candidate remains in the source snapshot but is intentionally not deployed.
Restore that source afterwards. Native provenance records the deployed client
SHA256. Never replace a running engine or update item caches during gameplay.
Previously published release assets are not modified by these source changes.

Focused checks: `python -m unittest tests.test_transformation_cards.TransformationCardTests`
and the opt-in `tests.test_membership_items` SQL fixtures; compile/run
`tests\native_membership_tooltip_test.cpp` with the x86 Visual Studio environment.

## Repeatable release launcher

For an ordered first-PC setup, install-to-checkout workflow and GitHub publishing
checklist, follow [the README release guide](../README.md#developers). A release
installation is not a Git clone; copying runtime assets into a separate checkout
prepares build inputs, not a second managed installation.

From any Windows checkout, install Python 3.11+ (64-bit) and run
`python -m pip install -e ".[build]"` once. Run `python BuildRelease.py` from the
project folder. A small input window asks for a folder/version such as
`Version0.3.0`; Cancel exits without building. Progress/errors appear in the
console. Nothing is uploaded or pushed, and no GitHub credentials are required.

The launcher tests the current working tree, rebuilds the Python application,
exports new schema/template-only SQL seeds, and reuses the full installer builder.
Assets appear together under `Releases\Version0.3.0`: setup EXE, runtime parts,
manifest, native-source ZIP and SHA256 checksums. Existing version folders are
never overwritten, and failures do not expose partial release folders. Each run
uses isolated staging; tracked `native/` snapshots, existing `dist/` output,
project version metadata and personal saves are not replaced. The entered version
labels asset names and the bundle manifest. Generated releases are Git-ignored.

Full builds need the prepared `source/` checkout and `runtime/`, Git, SQLPS/SMO
and the dedicated SQL instance used by the clean-seed exporter, plus Microsoft's
verified offline SQL Express and DirectX media in `build\sql-media`. These large,
private inputs are **not included by cloning GitHub**. A contributor must first
prepare their own permitted, matching runtime using the setup instructions above.
Native C++ changes must be compiled and deployed into `runtime/` before packaging;
the launcher rebuilds Python, not legacy C++. Runtime allowlists still apply.
The existing device policy/fresh-Windows acceptance limitations remain unchanged.

Headless or future builds can use:

```powershell
python BuildRelease.py --version 0.3.0
python BuildRelease.py --version 0.3.1 --application-only
python BuildRelease.py --version 0.3.2 --sql-installer C:\Media\SQLEXPR_x64_ENU.exe --directx-installer C:\Media\directx_Jun2010_redist.exe
```

`--application-only` produces just the dashboard ZIP and checksums, without SQL,
native runtime or an all-in-one installer. It is not a full playable release.
No dependencies are installed or device policies bypassed by the launcher.

## Native server recovery

**Server & panel** provides **Stop all game servers** and **Restart game servers**.
The dashboard checks Windows process inventory for all five native executables,
including non-listening leftovers, and accepts only exact paths under this
installation's `runtime\Server46\Bin`. Each accepted PID is opened with query/sync
rights, its executable path is rechecked through that handle, and the handle is
retained for exit checks/waits. Processes from other installations are ignored;
unverifiable identities fail closed with an explicit error. Recovery uses the
existing PID-scoped native-window shutdown in reverse dependency order, never a
name-based kill or forced termination. If a native server (notably NPCServer)
has not exited after its first graceful wait, shutdown closes the remaining
servers and waits once more for that process; it still reports a failure if
the process remains alive. **Close panel server** also refuses to disconnect
a guest who is still marked as playing or provisioning, just like **Stop all
game servers**. The guest should exit and return before the host stops. Guest
records from an earlier panel run do not disable Stop while no friend service
is hosting.

After acquiring the single-panel lock, startup automatically attempts graceful
cleanup of verified leftovers before publishing the dashboard URL. A surviving
native client blocks automatic recovery. Cleanup failures are logged and exposed
in server status, leaving recovery controls available instead of starting duplicates.
Normal panel close includes detected leftovers as well as managed children.
Remaining detected leftovers block ordinary server startup, client launch and offline mutations.
Restart begins only after all verified processes close successfully, then runs
normal preflight and native map-readiness checks with saved NPC settings. A stop
or panel-close request cancels a queued restart. Windows job objects still cover
new managed children; crash recovery is not a promise of a final save after a
forced dashboard/process exit. SQL services and unrelated processes are untouched.

Authenticated `POST /api/servers/action` accepts only `server.start`,
`server.stop_all` and `server.restart`, returning lightweight status without a SQL
snapshot. `GET /api/state?checks=defer` bootstraps the controls without accessing
game databases; full diagnostics refresh separately without locking out controls.
Both client and hosting/import recovery guards remain enforced.
Stop/restart ends idle hosting automatically, with guest admission serialized
against that decision. Connected/provisioning guests block automatic shutdown
until they exit. The control response includes fresh multiplayer state, and
reaching stopped refreshes database checks so offline inventory editing unlocks
without requiring a manual page reload.

## Offline inventory editor (source builds after v0.2.0)

Open **Pilots & saves > Add items & currency** to search normal player equipment,
materials, cards (including generated NPC cards) and random capsules by name or
item number. Filter by item type and maximum required level (with or without a
name); filters are applied by SQL before the 50-result limit. Hover or keyboard-
focus a catalogue match for native icons and item details. Supported gear names
are decoded from the native gear mask, including all variants of each class; missing textures
are reported explicitly. Native description color pairs (including `\r` for red warnings) are rendered
as readable text spans, and `\n` produces a line break. Equipped tiles/tooltips
show quantity only for stackable items or equipment with native charges/ammunition.
Exit the client, stop hosting and stop local servers before adding
items, changing stack quantities or removing cargo. Search remains read-only
while servers run. Refresh the browser after restarting the updated dashboard.

The account slot selector shows all actual native characters belonging to the
selected profile's account, including characters created in the original client
without their own dashboard profile. EP4.6 `SIZE_MAX_NUM_CHARACTER` is three;
the four gear classes are not four fixed class slots. Empty slots are informational:
the dashboard does not create characters or change the profile's primary link.
Equipment and cargo are character-owned. The warehouse view preserves each
character's compartment, which the native warehouse can access within the account;
it never combines compartments into one anonymous inventory.

Edits apply only to the explicitly selected character on that linked account;
SQL rechecks account ownership and rejects foreign characters and item UIDs.
A full-account portable checkpoint is written before and after each edit,
protecting the other characters too. Equipped/active items,
warehouse/escrow, skills, pets and SPI are not edited; use the game or pilot wallet.
Deleting cargo removes its portable item-child records too. Stale quantities and
foreign item UIDs are rejected. Item UIDs travel as strings to preserve bigint
precision. New equipment uses native charge counts and full template endurance;
nonstackable quantities create separate equipment pieces, each with native
charges/endurance, without random modifiers or enchantments.
Catalogue searches show 50 items per page. Next/previous navigation keeps the
submitted filters and staged selections; submitting a search returns to page one.
Stage multiple catalogue selections in the cargo grid and set each quantity
under its icon. Quick buttons add 10, 100, 1,000 or 100,000 units; equipment is
limited by available slots. Nothing is granted until **Add to cargo**.
The entire manifest shares one SQL transaction and before/after account
checkpoints: an invalid item or capacity failure rolls back every staged item.
Changing delivery characters clears staging to avoid accidental cross-character grants.
The editor conservatively limits new stacks to the native base
inventory size (61 records including SPI), without spending expansion capacity.

Cargo uses compact icon grids rather than list rows and separate Edit buttons.
Select a tile to open the existing offline stack editor. Equipment and SPI are
not duplicated in cargo; capacity reserves their slots. A smaller read-only cargo
grid appears below the workshop wallets. Both pages show saved cargo used/free
slots and native equipped load: loose cargo adds no load in this build.
Weight includes valid affix/enchantment weight modifiers and countable-item
`MinTradeQuantity`; weapon charges are not multiplied into weight. Transport
uses saved fuel plus equipped CPU/armor-stat bonuses, capped at 300 fuel through
level 100 and 340 thereafter, times 60 plus 300. This is a saved snapshot, not
live server memory.

Wallet quick + buttons change only a pending amount (initially zero), synchronised
with its slider and preview. Add amount or Set balance makes one protected edit.
Drafts survive refreshes of the same character and clear when its target changes.

`python -m unittest tests.test_inventory tests.test_panel` runs focused checks.
Stop native servers before running with `OPENRIVALS_TEST_SQL=1`; inventory SQL tests provision a temporary pilot
inside a transaction, exercise mutations and rejection paths, then roll back.
The published v0.2.0 installer is unchanged.

## Definition of success

OpenRivals must let a player launch the original Air Rivals client, connect to
their own server, create or load a character, enter the world, fly and navigate,
fight enemies, complete missions, acquire equipment, progress and persist that
progress entirely offline. Solo play still runs a real local server. Hosting a
server for other players to join is also required; a permanently loopback-only
implementation is not the final product.

Long term, the objective is functional parity with the original game's observable
behavior, with a configurable foundation for custom content, gameplay changes and
experimentation. Panel features, database access and listening server processes
are intermediate milestones, not proof that these gameplay requirements work.
Solo remains the default. Private-LAN hosting is an explicit dashboard action.

### Required multiplayer/save model

OpenRivals is one multitool used by hosts and players, not separate server and
client products. The same installation must support solo play, hosting a world,
and joining another host with the player's own portable pilot/save.

- The player's local save is authoritative when joining. A host's older copy must
  not replace progress made solo or on another host.
- Remote progress must produce a durable checkpoint on the player's machine at
  least every five minutes; preserving progress must not depend on graceful
  logout. SQL persistence alone on the remote host is not a local backup.
- Acknowledged checkpoints must survive client/host crashes and be imported
  atomically, with stable pilot identity and safe account/item ID remapping.
- Track save lineage/revisions and allow only one active writer for a pilot.
  Concurrent branches must be detected explicitly, never silently merged,
  duplicated, or chosen using wall-clock timestamps alone.
- This is a trusted, player-owned co-op/RPG model, not an anti-cheat promise.
  Without continuous replicated journaling, a sudden failure can still lose
  progress since the last acknowledged checkpoint (at most the checkpoint
  interval while sync is healthy). Offline/sync failures must be visible.

The internal `CheckpointStore` provides flushed, atomically
published save history, stable pilot identity, content checksums and parent-linked
revisions. Updates require the expected local head, so a delayed remote branch
cannot silently overwrite newer solo progress. Checksums detect corruption;
they are not authentication or anti-cheat. Offline export/import and the automatic
paired-session worker share this history.

### Host/Join and automatic local saves

Both PCs need the same prepared build and compatible database templates.
The dashboard has one home world. Once all native maps are ready, server startup
opens the pinned-TLS friend listener on `0.0.0.0:15105`; a listener failure is a
visible startup failure and stops the native processes normally. Native shutdown,
cancelled startup and startup failures also close the friend listener. Connected
guests must leave before an ordinary Stop or Join operation.
There is no Local/Remote world selector, separate Host button, hosting-access
dropdown or application-managed firewall prerequisite. Windows Firewall remains
enabled or disabled according to the user's system policy; the application does
not change that policy. It may be necessary to allow TCP 15105 normally.
For internet friends, forward router TCP 15105 to that PC and share the public
IPv4 address or a DNS name pointing to it. CGNAT/double NAT, ISP filters and routing can prevent reachability;
the application does not reconfigure routers or disable Windows Firewall.

The joining player exits their game, enters **Host address** (a plain IPv4 address
or hostname, such as `openrivals.com`) and clicks **Join**. No port entry is needed;
the peer port defaults to 15105. Legacy `address:port` API input remains accepted
for compatibility. The panel stops its managed local servers normally before
connecting. This checkpoints the local
account roster, uploads it and launches the original client through loopback game tunnels.
The host imports all characters into a fresh native guest account with remapped
character/item IDs, never over an existing host pilot. Each guest character name
receives a unique session suffix; the player's stable account/profile identity
and original character names are preserved in checkpoints. Any of the imported
characters can be selected in the native client.

Keep the panel open while playing. Every four minutes the worker requests a
correlated native committed save from the active character on that account,
captures all characters' 21 personal-data tables under SERIALIZABLE,
validates and flushes the received checkpoint to local history, and only then
acknowledges it. Local SQL stays frozen while away. Normal game exit attempts a
final synchronization and restores the received progress into local SQL
automatically. A final logout capture is retained even when an older checkpoint
still awaits acknowledgement. Later solo progress is the source of truth on
the next join; an old host session cannot overwrite that upload.

After an interruption, use **Recover connection** or **Return to solo** with the
game closed. An unfinished join can be cancelled with **Cancel join (keep local save)**
without contacting the host; no game progress has occurred yet. If the host times
out during a normal return, the panel returns to the last durable checkpoint on
this PC automatically, regardless of its age. Unreceived progress cannot be
recovered from an unavailable host; the four-minute interval does not guarantee
a recent checkpoint while the connection is failing. The explicit
**Host unavailable: use last local checkpoint** action remains available for
other interrupted sessions. Interrupted imports and local-progress
conflicts block further mutations instead of choosing a branch silently.
Recovery also checks for an original client surviving a panel restart.

The four-minute interval is a target, not a hard real-time guarantee. Requests
retry after errors/offline pilots; checkpoint age over five minutes is marked
overdue. Disk errors, host loss or prolonged capture/lock delays can extend that
window. Only acknowledged local progress is protected from a sudden failure.

Address joining discovers the active host over TLS and validates its OpenRivals
response. Each fresh join trusts the host at the address entered by the player;
previous `known-hosts.json` certificate entries are ignored, including after a
host reinstall. Domain names are normalized to lowercase and resolved by the
socket connection. The discovered certificate is pinned for the active away
session, so a connection change during checkpointing cannot silently switch
hosts. A normal return after such a change uses the last checkpoint received
locally instead of trusting the new host. A fresh join to a wrong IP or a changed
DNS target can send a pilot save to that server; check the address and port
forwarding before joining. Discovery
allows anyone who can reach the active peer listener to request joining, so
enable Internet hosting only while playing with trusted friends. Legacy
invitation-based API clients continue to work, but no JSON is pasted in the UI.
Only the
three native player ports are tunneled; SQL, dashboard and native server/admin
ports remain isolated. Session tokens remain internal to the peer protocol. This is a
trusted co-op prototype, not an anti-cheat or public hosting service.

Current limits: eight active guest sessions; host guest accounts/history are
retained rather than garbage-collected. The pilot ownership key is stored
separately under the private multiplayer `owners` directory, not inside exported
checkpoint files. Back it up with the local data directory when moving PCs;
an existing host refuses the same pilot with a different ownership key.

Real pinned-TLS native Pre/Field login, world entry, committed live save, durable
checkpoint/ACK and newer-solo rejoin have been exercised with disposable SQL
guests, without overwriting the existing pilot. Fault tests cover receipt/restart,
host loss and failed writes. A second physical PC and fresh-machine installation
acceptance are still unverified.

### Offline portable checkpoints

**Pilots & saves > Portable account checkpoints** can checkpoint/export the
selected pilot's entire account roster and import an OpenRivals checkpoint file. Exit the client
and stop all native servers first. These actions copy committed SQL state;
they never claim to flush a running pilot's in-memory progress.

The versioned payload covers 21 personal-data tables for all account characters: character, inventory and
personal warehouse, skill inventory, enchantments and item children, pets and
socket references, timed/appearance items, quests, collections, quick slots,
tutorials/unlocks, account balances, mileage and mission-credit records.
Native account passwords and database credentials are not exported. Import
uses the native pilot-creation path and one SQL transaction, generating local
account/character/item identities and remapping every character and item-child
reference. Existing local character IDs are retained when restoring matching
characters. Account-wide balances are transferred once, not copied per gear.

Single-character payloads retain format 1 compatibility; multi-character
payloads use format 2 and allow up to three distinct, same-account characters.
Both peers advertise portable-save capability 3, so mixed old/new multiplayer
builds are rejected before uploading a save. Inventory editing uses the same
full-roster checkpoint history, not a local-only workaround. Native save errors
on the active slot still abort capture; offline sibling slots do not hide an
active slot's failed commit. The profile's linked primary character must remain
present.

An opt-in real-SQL test takes three disposable characters through two encrypted
host sessions, edits a secondary character, returns its cargo/warehouse/War
Points, preserves the other loadouts and local character IDs, and rejects
cross-account item edits. Native live-commit acknowledgements are simulated in
that test; no original-client gameplay session is claimed by this coverage.

Imports check schema/collation, field types, ownership and checkpoint lineage.
New pilot histories can be explicitly seeded; existing local histories accept
only the matching head or its next revision. A separate local SQL fingerprint
also rejects unsnapshotted solo changes, so an older incoming branch cannot
overwrite newer local gameplay. The import journal blocks game-state changes
until an interrupted import is resumed. Only an uncommitted import can be
cancelled; committed SQL must finish publishing its profile/checkpoint.

Transfer is refused for shared/escrowed items and market/auction records.
An account's single active premium-card record and its expiry travel with the
pilot, replacing that account's record on import; the SQL identity is regenerated
on the destination. Multiple premium-card records are rejected rather than
silently dropped. Older checkpoints without a card remain importable.
Guild/party identities are cleared; mail
and other host social state do not travel. Offset mismatches are allowed, but
timed-item dates are not converted and may expire earlier or later. Both peers
need a build containing this change; older builds still reject mismatches. History files and
import recovery data remain private under the selected data directory.

These file controls remain offline transfers; automatic joining uses the paired
session controls described above. The native save protocol copies ammunition, countable
items, delayed XP, timed items and critical character fields into a bounded,
per-account queued transaction. It acknowledges a correlated request only after
all required writes and the commit succeed; failure does not advance the copied
save baselines. Legacy save calls retain their existing behavior.
Closing the game client does not end an away session. The dashboard keeps its
last durable checkpoint until **Return to solo** completes. A host timeout during
normal return triggers local recovery even if the last checkpoint is old. Other
interrupted sessions can use **Host unavailable: use last local checkpoint**.
Unreceived host progress is lost with either offline recovery path.

The deployed FieldServer builds, and focused transaction/protocol tests plus
real SQL temporary-table tests cover rollback, late statement errors, missing
rows and invalid transaction state. An active native guest session has acknowledged
an actual committed save. Manual export/import still requires stopped native
servers; the separate live paired capture waits for the acknowledged flush and
then uses the SERIALIZABLE multi-table snapshot.

## Run

### Required distribution and first-run setup

Hosts and joining players use the same OpenRivals build. There is no separate
server-only or client-only product: every installation must support Solo, Host
and Join, with the player's own local saves.

The distributable must open on a fresh supported Windows machine without a
preinstalled Python environment or developer tools. Its first-run **Install /
Set up** action must:

- Detect and install the required application/native dependencies and prepare a
  dedicated OpenRivals SQL instance, without reconfiguring unrelated instances.
  Use verified dependency installers and request Windows administrator approval
  for privileged changes; ordinary gameplay must not run as administrator.
- Locate or install the required game assets from an authorized package,
  validate the client/server build, and generate paths for the actual install
  location rather than assuming this development machine's folder layout.
- Prepare clean template databases, initialize profile mappings, generate
  machine-local credentials, and configure the local runtime and private SQL
  access. Never ship this machine's databases, accounts, saves, credentials,
  browser profile or private configuration as another player's installation.
- Configure the prerequisites for all three modes. Solo remains the default;
  starting Host is an explicit action with scoped game-network access, not
  permission to expose SQL or the administrative dashboard.
- Show observed progress and actionable errors, handle prerequisite reboots,
  and safely resume or repair an interrupted setup. Reinstall/update/repair must
  preserve player saves and must never rerun database cleaning against them.
- Verify installation readiness and matching application, native protocol and
  save-format versions before allowing multiplayer with another installation.

Release acceptance requires a fresh-machine install followed by Solo and a
two-PC Host/Join test using the same distributed build, including the portable
save and crash-recovery requirements above. Development-machine success alone
is not sufficient.

The source panel now includes guarded **Server & panel > Install / set up**.
Use **Check setup** first. With the game and servers stopped, setup can request
Windows approval for its fixed privileged helper, prepare a missing dedicated
instance, restore/clean only new databases, and configure the local runtime.
Initialized saves are preserved. Unknown, partial or interrupted database
restores are refused rather than silently cleaned; failures identify the stage.
SQL installation uses Microsoft-signed offline media supplied under
`installers/SQLEXPR_x64_ENU.exe` or an explicit local setup path. No dependency
download URL is guessed. Setup can request an approved start of a stopped
dedicated SQL service and reports prerequisite reboots.

The full private Windows release bundles Python, matching game packages and
offline SQL/DirectX media. Fresh-Windows/offline-media/UAC acceptance remains
unverified; laptop Application Control blocks the bundled Python DLL during
standalone acceptance. Setup does not enable LAN networking. The commands
below remain development alternatives.

### Development launch

Requires Python 3.11 or newer and Edge/Chrome (or a default web browser).

Double-click `OpenRivals.pyw`, or run from this directory:

```powershell
python -m openrivals.panel
```

The panel's HTTP interface binds only to `127.0.0.1:8078`.
Use **Close panel server** in the sidebar to stop it. Closing only the browser
window leaves the Python panel and any managed game servers running; reopen the
address to stop them. Panel shutdown first requests graceful shutdown of its
owned game servers and refuses to exit if any remain running.
Exit a managed game client normally before stopping its servers or the panel.
Launching again reopens the existing dashboard, even if it uses a different
HTTP port. Only one panel per installation may own the bundled runtime, including
launches with a different `--data-dir`. Close the running panel before switching
data directories. The OS releases its ownership lock if the process exits or
crashes; a stale address record does not block a fresh start. Startup errors are
reported, not silently ignored.

For browser-based debugging:

```powershell
python -m openrivals.panel --no-browser --port 8078
```

The port can be changed if already occupied. Local settings and logs are in
`data/`; `--data-dir` can select an independent settings directory. Treat this
directory as private. The isolated browser profile also lives there.

## Current functionality

- Multiple persistent **launcher pilot profiles**, with gear/nation preferences.
- Explicit **Create game pilot** action: creates a real ACE account/character
  transactionally using the supplied character-creation procedure, including its
  starter equipment. Repeating creation for the same profile does not duplicate it.
- Read-only real inventory for the selected linked pilot, with item names,
  quantities, equipped slots and enchant counts.
- Persistent pilot selection and one home world, with temporary address-based friend visits.
- Add/edit world addresses, login ports and installation paths.
- Validated local XP, drop and SPI **rate presets** (0.1-1000).
- Remote worlds explicitly use host-controlled rates.
- Managed start/stop of the five bundled local game servers, with asynchronous
  status, owned-process/port checks and cleanup after failed startup.
- Experimental original-client launch using the selected pilot's native login,
  with asynchronous startup status and explicit early-exit reporting.
- Original-client character loading, local world entry and city movement,
  confirmed in the running client.
- Read-only checks for client/server packages, database backups, local IPv4
  addresses and installed SQL Server engine services.
- Atomic settings writes, explicit errors and local session-token protection.
- Guarded asynchronous local setup/repair with explicit Windows approval,
  observable stages and preservation of initialized databases.
- Offline portable checkpoint export/import, including durable history, safe
  account/item ID remapping and interrupted-import recovery.

**This is an early playable local prototype, not a complete offline/co-op release.**
A profile remains metadata
until **Create game pilot** succeeds. Creation supports names up to 19 characters;
new characters start at level 1 in the tutorial with an undecided nation,
regardless of the profile's nation preference. Select nation in game once
gameplay is available. Linked saves cannot be deleted from this panel yet.
Multipliers are saved presets, not applied to the game. Inventory covers
character equipment/cargo, not account warehouses. Its list and searchable
gallery show quantities, native item pictures and hover/focus/tap details, with
combined name/number search and native item-type filtering. Green borders mark
equipped items in both views; slot positions are shown only in the separate
loadout section. Pictures are decoded locally from the bundled
`Res-Tex/item.tex` (loose file first, then `archive.zip`) using Pillow; they are
never downloaded from an external service. Missing pictures are reported
explicitly. Install declared dependencies with `python -m pip install "Pillow>=12"`
when setting up the panel.

Inventory is the last saved SQL snapshot, not live server memory. Refresh after
a normal game save. Displayed stats come from base item templates and exclude
enchantments, random modifiers and active buffs; the enchant count is shown
separately. Live equipping from the dashboard is not implemented yet: it must
use a validated native-server path, never direct SQL changes behind an online
character.

Pilot profiles use pictured gear and portrait choices, without duplicate
gear/gender dropdowns or a separate gender form. Choosing any of the ten portraits
sets its matching gender and exact native face. Existing profiles without a gender retain the
original Male default. For linked game characters, SQL remains authoritative:
the editor changes native `Gender` and the selected matching `PilotFace` together,
only while the client is closed and the account is offline. The change appears
on next login; equipment and progression are not modified.
The native mapping is female `Gender=0`, faces below 100, and male `Gender=1`,
faces starting at 100 (the original creation screen offers 0-4 and 100-104).
Earlier panel builds reversed these labels/defaults. No existing save is
automatically flipped: after updating, exit the game, close/reopen the panel,
then select and save the desired gender. Same-gender saves preserve a matching
custom portrait but repair a portrait from the wrong gender group.
The profile **Edit** button also supports an offline game-character rename and
gender change. Choose an original client portrait using the pictured buttons:
female faces 0-4 and male faces 100-104. Choosing a picture saves that exact
native face, including when gender stays the same. Renames preserve friend-list references instead of using the
legacy cash rename procedure, which deletes them. Preferred gear is no longer
shown in profile creation/editing; existing native gear classes are unchanged.
Preferred nation remains a launcher preference, not a nation switch.
Pilot cards and the inventory loadout show saved SPI/XP and currency balances.
Credits and web points are account-wide; war/racing points are character-wide.
The **Add items & currency** tab has linked sliders and exact number inputs for SPI, credits,
mileage, War Points and Racing Points, accepting whole numbers from 0 to
2,000,000,000. Changes are atomic and rejected while the account is online.
Each card supports Set, Add entered amount and +10/+100/+1,000/+100,000 grants.
Set rejects stale balances; Add is calculated atomically from the saved balance.
All edits are checkpointed and owner-checked for the selected account character.
War Points and Racing Points update only that character's native fields;
older API clients that omit these fields preserve their existing values.
SPI updates only owned cargo money, never bank funds or another account's items.
Mileage is a separate, persistent local account wallet. The
[currency wiki](https://aceonline.fandom.com/wiki/Game_Currency) describes mileage
as a publisher web-shop currency; this native release does not provide that
Suba Shop or a mileage field. OpenRivals does not relabel web/war/racing points
or claim local mileage can be spent on the publisher's website.
SPI counts the native money item in character cargo, with account ownership
checked, not warehouse money or similarly named items. XP is total saved XP,
not the amount remaining to the next level. These are SQL snapshots, not live
in-memory counters.

### Native gear progression

**Gears & progression** lists all non-operation characters on the selected account,
their six purchased/base stats, saved HP/shield/SP/fuel pools, level/XP and upgrade
point balances. Saved pool maxima may include equipment; native login rebuilds
equipment contributions.
Native EP4.6 supports levels 1-120. Setting a level sets XP to its native threshold,
adjusts unspent `BonusStat` by the level delta (minimum zero), and does not
auto-distribute stats: the native level-up path has auto-distribution disabled.
Downleveling retains purchased stats and does not refund them.
Extra grants increment both `BonusStat` and `BonusStatPoint` (native reset credit).
Native byte/reset-budget overflow rejects the transaction; no grant is silently
clipped. Downleveling retains reset credit, although the combined unspent pool
cannot distinguish level-earned from previously granted points.
Edits require an unchanged progression revision, stopped client/servers/hosting,
SQL offline-account ownership checks and full-account before/after checkpoints.

The dashboard stays on Python plus browser JavaScript. Runtime polling uses a
lightweight, SQL-free status endpoint and does not rebuild pilot/world editors,
so unsaved edits and focus survive. Full saved character data refreshes on
explicit refresh/actions, not on every status tick.

**Events** is a dedicated command-center tab with configured active windows,
upcoming starts within the next 30 days (including recurring Happy Hour),
the native weekday bonus table, and a searchable, paginated event catalogue.
Dates use the SQL host's local clock, not the browser's timezone. Calendar
availability is not a live-server delivery acknowledgement or a promise that
every pilot meets the native eligibility rules.

The authenticated `GET /api/events` reads the three native event tables;
`POST /api/events/schedule` accepts an allowlisted catalogue key, its revision,
and host-local `starts_at` / `ends_at` dates. Exit clients and stop local game
servers/hosting before saving, then start servers to load the new settings.
No native hot reload is claimed. Monster groups retain existing row IDs,
maps, levels, probabilities, counts and exclusions: changing a period does not
insert duplicate spawn rules. Server scope follows the prepared runtime
(group 10061 and global group 0). Daily and one-time item rewards retain all
eligibility settings and reward history; rescheduling does not make an already
claimed one-time reward claimable again.
Item rewards are not event-catalogue cards: the separate **Level-up rewards**
table below the catalogue defaults to level-up rules, with a second view for
daily/one-time rewards and their period controls. Hologram names are resolved
through their actual target monster. Missing variant definitions can display
a known family name (for example V-Vipera variant 1), but remain read-only;
name resolution does not retarget a spawn to a different monster ID.

Happy Hour activation edits the overall `DayOfWeek=7` period, not the otherwise
ignored years on weekday rows. Calendar occurrences use the weekday/time,
period limits, native first-match priority and level/nation descriptions.
The dedicated **Happy Hour** sidebar page exposes percentage bonuses, weekly days/time windows,
level ranges and the finite overall period for each nation/server plan.
Entering **25** means **+25%** (native `0.25`, 1.25x base XP), not native `25`.
The imported +2,500% and periods extending to 2050 are real source settings;
they are not changed automatically. All-nation and nation plans can stack
when the pilot meets their level limits. Each plan is edited independently.
Add/remove weekly windows to control frequency, or choose **Disable this plan**
to clear its draft windows. Save explicitly to commit the disabled plan.
The editor is always visible; the Events page links to it, and the saved
per-plan overview distinguishes saved counts from the selected draft. **All
nations** is an independent bonus plan, not a master switch for the other
nations. Edit actions in the overview select a plan's single window editor;
there is no duplicate read-only weekly-rules table. Saving keeps the edited
plan selected. Happy Hour is managed only on its dedicated page: the Events
page omits Happy Hour period cards, occurrences and counts, preventing a second
activation editor from presenting an empty plan as "in window." The shared
calendar API retains its native Happy Hour data for compatibility.
The Happy Hour page has a **Currently active Happy Hours** read-only section
using only saved calendar occurrences active at the host-local snapshot time,
including their nation/level eligibility and exact start/end times. It excludes
future windows and empty plans, and is independent of the selected editor or
unsaved drafts. It refreshes with the shared one-minute schedule refresh and
the manual Refresh button. Runtime status distinguishes matching schedules
from stopped servers; this is not live native bonus telemetry. Failed reads
clear the list and show unavailable rather than incorrectly reporting none.
Both pages share refresh/error
handling and preserve Happy Hour drafts while navigating between them.
All hours use the host PC's local time. Windows must stay within one day and may not overlap
within a plan; split overnight schedules into two days. The native runtime
supports weekly recurrence inside the overall dates, not arbitrary monthly rules.
The authenticated `POST /api/events/happy-hour` saves the full selected plan
under the shared event lock, with complete native-row revision checks,
connected-account/offline guards and an audit of every previous row.
Retained weekly rules keep their native IDs; period bonuses, other nations,
other server groups and PC-cafe rows are untouched. XML transports the typed
rule set without requiring a database compatibility-level upgrade.
Recovery, enchantment, XP repair and shop discounts are also editable.
PC-cafe-only period templates are not
presented as general-purpose activations. Level-up and other reward types
without verified runtime date enforcement remain non-schedulable;
in particular, the native level-up path does not reliably honor end dates
after loading. They are excluded from scheduled active/upcoming counts.
The native loader returns `EXPRate=25` unchanged, and
`CFieldIOCPSocket::GetPlusRateExp` starts with `1 + GetExperiencePlusRate(...)`.
The UI therefore correctly shows **+2,500% (26x base)** for that rule alone,
not +2.5% or a final multiplier that includes other eligible bonuses.

The authenticated `POST /api/events/regrant` accepts a saved `profile_id`,
native `reward_id` and current catalogue `revision`. This is an explicit
offline administrative re-grant, not a replay of a level transition or reset
of native claim history. The chosen pilot must have reached the reward's
level and match its gear/nation; extra native-only eligibility/timed-item
requirements and unsupported inventory kinds remain blocked. The existing
inventory transaction preserves native quantities, charge/endurance defaults
and reward prefix/suffix codes, rechecks the full rule fingerprint under SQL
locks, and records `atum2_db_1.dbo.OpenRivalsRewardHistory`. Existing inventory
capacity, market/auction, ownership and online-account guards still apply.
Before/after portable checkpoints are required. No level, XP, quest completion
or claim-history rows are changed; repeated confirmations deliberately add
another copy. Real grant tests use disposable pilots inside rolled-back SQL
transactions, including affixed rewards and low-level/online/stale rejection.

Period writes are transactional, reject stale revisions, validate dates and
online accounts, and retain complete prior rows in
`atum2_db_account.dbo.OpenRivalsEventHistory`. Read-only calendar visits do not
create tables or change native schedules. The opt-in
`OPENRIVALS_LIVE_SQL=1` event tests exercise real period writes inside rolled-back
transactions and verify unchanged native conditions, audit contents and dates.

**Live map** shows top-down live NPC/monster positions and a count, with an
online-pilot markers and hover details. Follow pilots prefers the selected
profile's online character and otherwise follows an online pilot, including
other account gear slots. All pilots on that map/channel are shown in cyan.
Follow mode resolves actual map/channel in FieldServer memory, not saved SQL positions.
Manual selection can inspect another loaded map/channel, including empty ones.
Snapshots refresh every five seconds only while the map page and browser tab
are visible; multiple tabs share a five-second backend cache. Names are loaded
once from SQL. Offline pilots, unavailable maps, and stale snapshots are marked
explicitly rather than reported as zero NPCs. X/Z is shown; altitude and terrain
artwork are not included. Native positions stay on the loopback monitor
connection, behind its existing monitor/IP gate and the panel's session token.
Polling resumes automatically after an offline/unavailable response instead of
permanently stopping until a manual refresh.
The detailed V2 monitor includes current/maximum NPC HP and all online pilots.
The scrollable NPC list shows health; selecting a row marks its live position
with a gold circle across refreshes. Native name color/control escapes are
removed from catalogue names. V1 monitor requests remain supported; V2 uses
separate message IDs without colliding with the native-save protocol.

Tracking needs the staged, updated FieldServer. When the game/servers are active,
updates remain staged: exit the game normally, stop local servers, close/reopen
the dashboard, then start servers to install the verified native pair safely.
Managed starts also suppress the native startup popup; the dashboard shows real
startup milestones and map counts, hiding progress when startup completes.

**World tools > Rewards & economy > Mission credit rewards** optionally awards account credits
equal to 0-1000% of the SPI actually granted by a successfully completed native
mission. This means SPI money, not skill points. It defaults to disabled;
100% awards 1 credit per SPI and 1000% awards 10. Fractions round down once per
completion, after counting actual granted SPI, including random rewards and
native inventory limits. Existing SPI/XP rewards remain unchanged.

Quest completion/deletion and the bonus commit in the same SQL transaction.
Duplicate completions and stale quest-start timestamps cannot pay twice;
repeatable missions can pay again after a new start. Credit overflow above the
2-billion wallet cap is queued, not discarded, and pays on a later SPI-rewarding
mission when there is room, even if new bonuses have since been disabled.
Queued credits are displayed in the inventory loadout. Policy changes affect
future completions immediately; they do not pay old quests retroactively.

The matching native FieldServer is required. A checksum-verified update in
`runtime\Server46\Updates` installs automatically on the next managed server
start, with the original backed up under `data\private\backups`. Never replace
a running server. After exiting the game normally, close/reopen the dashboard
to load the new Python backend, then start the local servers. An active game is
not stopped or restarted automatically. The local native cash-shop adapter
returns the expected three-column balance response, charges the full purchase
total under an account lock, and leaves item delivery to FieldServer rather
than also calling the separate, offline web-shop item injector.

**World tools > Home world & multipliers > NPC spawning** independently controls ordinary NPC respawn
speed (0.1-20x) and population (0.1-50x). Sliders include exact numeric entry;
XP/drop/SPI multipliers apply through the separate native reward paths described above.
Defaults preserve the original behavior.
Save settings and restart local servers to apply; the current run's settings are
shown separately. Faster respawn divides ordinary spawn delays; population scales
ordinary region capacity and matching Field/NPC allocations, subject to the
native 5,000-index budget (including 200 reserved slots) per map channel.
Higher multipliers saturate at the scaled allocation ceiling of 4,800 ordinary
slots rather than expanding that budget, and may reduce server/client performance.
Upgrading from the 2x version requires restarting the dashboard backend and
deploying both rebuilt FieldServer and NPCServer while the game/servers are stopped.
Checksum-verified pairs staged in `runtime/Server46/Updates` are backed up and
installed on the next managed server start by the updated dashboard.
Scripted boss/event counts and timers are unchanged. No map files or saved
characters are rewritten. Both updated native binaries are required; unsupported
binaries reject non-default tuning rather than silently ignoring it. These
controls do not apply the separate XP/drop/SPI presets or change Happy Hour.

The rotating **buy-now market** is native-server driven, not a SQL-only stock
injection. Server-owned BCU/ANI listings use SPI, including native cash-priced
items converted at the configured SPI rate. Common stock lasts 1-4h, uncommon
4-12h and valuable stock 12-24h; the hard maximum is 24h. The native worker checks
stock at startup and once per minute. Reopen the in-game market to see additions;
existing displayed offers retain their identity and expiry. Native faction
restrictions remain: neutral/tutorial pilots must choose a nation first.
Player listings are not replaced. **World tools > Rewards & economy** can show actual stock status.
Initialization is idempotent and initially disabled on fresh installations.
Operators can enable it with `Market(Database()).configure(enabled=True,
stock_per_nation=160, cash_spi_rate=1000)` after `initialize()`; the classes are
in `openrivals.market` and `openrivals.database`. Disable through
`configure(enabled=False)` to retire generated stock on the next native tick;
preserve the migration tables/history. The legacy player-purchase procedure
is untouched.

OpenOrbit's [`tools/il2cpp`](https://github.com/kaanumay/OpenOrbit/tree/main/tools/il2cpp)
extracts Unity metadata and protocol layouts, compares client versions and
supports versioned activation/rollback. ACE's client is native C++/DirectX with
available source, not Unity IL2CPP, so that machinery is not directly applicable.
Useful equivalent additions would be client/server compatibility reports,
versioned native patch profiles with rollback, an item/asset browser, and
mission/drop-table editors backed by the native data model.
Play is disabled until gameplay is integrated and verified.
**Launch client (experimental)** authenticates a real linked pilot and starts
the bundled original engine in windowed mode. Native authentication has been
verified, along with original engine process startup. A server log exposed a
private-address mismatch during the handoff to FieldServer; login now mirrors
the original client's hostname-resolved IPv4 metadata instead of hard-coding
loopback. The corrected handshake has been tested against the actual PreServer
and FieldServer and returns the existing character. The original client now
loads that character into the local world; city movement has been confirmed.
Flight, combat, mission completion, equipment progression, persistence across
full restarts and disconnected-internet operation still need verification.

**Client > Display & resolution** saves Windowed, Fullscreen or Borderless mode
for the next managed client launch. Windowed and exclusive Fullscreen use the
selected resolution, including 1920x1080, 2560x1440 and ultrawide presets; the
monitor must support the requested exclusive mode. Borderless automatically uses
the primary display's desktop resolution, removes the frame from only the newly
launched, owned ACE render window, and preserves focus and Z order. It does not
make the game always-on-top or require replacing the bundled engine. A
child-process-only Windows DPI compatibility flag keeps desktop-sized borderless
windows correct on scaled displays. Placement failures are reported explicitly;
exit any still-open client normally before retrying.

The existing Windowed 1024x768 default is preserved for older settings, including
resolution-only preferences. Saving settings never restarts, resizes or
reauthenticates an active game. Only the engine's existing fullscreen and
resolution arguments change; login credentials and other native options are
unchanged. Display settings are local launcher preferences, not per-world server
rules. They are not a widescreen HUD/FOV fix or a draw-distance change. Actual
in-game rendering at each preset still requires a manual client launch.

If the page says **Dashboard update pending**, exit the game normally, close the
dashboard and reopen it. Refreshing a page updates its HTML/JavaScript, not the
already-running Python backend. Controls unavailable in that older backend stay
disabled with an explanation instead of calling missing auction endpoints and
showing a generic "Not found" error.

Client startup timeouts report a failure rather than leaving the launcher stuck
on "starting." A startup worker that has already ended cannot permanently block
shutdown when no client is running; a still-running owned client remains
protected and must be exited normally.

**Start local servers** launches PreServer, LogServer, IMServer, FieldServer and
NPCServer, not the client. A running status means the five owned processes are
listening, not that gameplay works. Ordinary stop never force-kills a server.
**Server & panel** shows seven observed startup milestones: isolation/SQL/port
checks, each of the five owned TCP listeners, and accepted NPC map connections.
Startup now waits for those map connections before enabling client launch.
The bar counts completed milestones, not estimated time or a native percentage;
elapsed time, the current wait, and world/NPC map-loading counts show what is
happening during longer stages. Only events appended during the current startup
are counted. Rejected NPC map starts and timeouts are reported as failures.
Progress closes when startup completes; a failed attempt remains visible in
**Server & panel**.

The separate FieldServer loading window is created by
`CIOCP::ShowLoadingProgressbar` in `source/Common/IOCP.cpp`, called from
`source/Server/GameServer/FieldServer/Main/FieldIOCP.cpp`. The dashboard mirrors
startup signals from native logs instead of embedding or modifying that Win32
window. The original window may still appear; suppressing it requires a native
change and a validated server rebuild.

The process job prevents orphan servers if the panel crashes, but crash cleanup
is not a substitute for graceful shutdown and could lose unsaved game state.

SQL service enumeration happens at panel startup; restart after installing
SQL Server. Database readiness and characters are checked live. The home world
uses the one local database set; friend visits are temporary address-based
sessions, not alternate world presets. Settings migration preserves old presets
under `legacy_worlds`, retains home-world tuning and pilots, and selects the
bundled home world even if its old type was accidentally changed to Remote.

## Supplied files

The original archives remain untouched outside this project. They were extracted
to:

- `runtime/Server46`: server executables, maps, configs and database backups.
- `runtime/ACEonline46`: matching client executables and assets.
- `source/`: clone of <https://github.com/234523413432634/ACE46>.

These directories and generated local data are excluded from project tracking.
The panel never serves them over HTTP. Dashboard presence checks are not a
trust or compatibility guarantee. The standalone release installer separately
verifies its embedded part/file checksum manifest.

Upstream's README requires Visual Studio 2026 and C++ MFC for x86/x64 to compile
the game. This is separate from running the Python panel.

The baseline x86 FieldServer build has been verified with the ATL/MFC components
installed. Build its bundled XML-RPC dependency first:

```powershell
$msbuild = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\18\BuildTools\MSBuild\Current\Bin\MSBuild.exe"
& $msbuild .\source\Server\XmlRpc\xmlrpc.vcxproj /p:Configuration=Release /p:Platform=Win32 /m:2 /nologo
& $msbuild .\source\Server\GameServer\GameServer.sln "/t:FieldServer;NPCServer" /p:Configuration=R_Evo /p:Platform=Win32 /m:2 /nologo
```

Server solution platforms use `Win32`, not the client solution's `x86`.
Generated binaries under `source\Build\Bins` are **not deployed automatically**.
The original supplied package used V2.0 binaries. The matched full release
includes the modified FieldServer/NPCServer pair required for NPC tuning and
the modified FieldServer required for rotating stock.
Deploy only while the client and servers are stopped, after checksum-verified
backups under `data/private/backups`. A rebuilt baseline FieldServer has been
confirmed for login, world entry, flying and NPC combat. Native startup alone
does not verify every feature of later gameplay changes.

The x86 native client also builds locally:

```powershell
& $msbuild .\source\Client\ProjectAtum.sln /t:Build /p:Configuration=R_Evo /p:Platform=x86 /m:2 /nologo
```

The solution builds its bundled DirectShow `baseclasses` dependency before
linking the engine. Its output is `source\Build\Client\Engine.atm`, not the
installed `runtime\ACEonline46\Engine.atm`; client builds are **not deployed
automatically**. The rebuilt candidate suppresses mouse flight steering while
either Alt key is held and clears accumulated pitch/yaw smoothing. It leaves
keyboard movement, scripted motion and existing input locks unchanged. This
corrects the source's missing Alt check independently of its mouse-message-based
menu lock. The candidate still needs in-game validation before installation;
the currently running game is unchanged. Widescreen HUD/FOV and draw-distance
changes are not included in this input fix.

## Local database

This workspace has a dedicated **SQL Server 2022 Express / OPENRIVALS** instance,
installed with approval. The panel uses Windows authentication over shared
memory. The legacy game binaries require SQL authentication over TCP, so the
instance also accepts TCP exclusively on `127.0.0.1:14333`. Named pipes and SQL
Browser remain disabled. A dedicated game login has database reader/writer and
EXECUTE permissions on the main/account databases, not SQL server admin roles.
No public firewall opening has been configured.

The service has **Manual** startup. After a reboot, start **SQL Server
(OPENRIVALS)** in Windows Services with administrator approval before using game
pilots. The panel does not elevate itself or silently start services.

The three supplied backups were restored into this dedicated instance. Their
old accounts, characters, inventories and other non-template records were
removed from the restored copies; original backups were not modified. The
`ti_` template data, schema and stored procedures were retained. Database
extended properties mark these clean seeds; the panel rejects unprepared
databases. An `OpenRivalsPilot` table maps launcher profiles to real characters.
Do not delete `data/settings.json`: its profile IDs link to those saves.

The bridge uses Windows PowerShell and .NET SqlClient, with typed parameters
and no SQL passwords on command lines. Only fixed internal SQL is supported;
there is no arbitrary-query HTTP endpoint. Newly generated account credentials
stay in SQL and are read internally for native client login; they are never
included in panel responses or logs. The original engine requires its native
credential on its process command line, so local process-inspection tools may
see it while the game runs.

Database preparation is an explicit, guarded administrative operation:

```powershell
python -m openrivals.prepare_database
```

By default this only inspects the packaged backup headers. Restore refuses to
overwrite databases; cleaning requires restricted-user, unmarked restored
databases. **Do not rerun preparation against game saves.** This machine is
already prepared. Profile-mapping initialization is idempotent:

```powershell
python -c "from openrivals.database import Database; Database().initialize()"
```

The installed engine is the initial SQL Server 2022 release. Apply Microsoft
updates before any future network exposure. SQL's loopback binding is retained.

## Managed local runtime

The supplied binaries bind game sockets to wildcard IPv4 addresses. Mandatory
program-specific inbound/outbound blocks have been removed: normal-user startup
does not query firewall policy and does not fail because a NetSecurity firewall
query requires administrator rights. Windows Firewall still controls exposure.
Friends use only the separate pinned-TLS listener on TCP 15105; never forward
SQL or native game ports. SQL listener isolation and prerequisite files are
still verified before startup.

On another installation, first inspect the administrative setup script, then
run it from an elevated Windows PowerShell with explicit administrator approval:

```powershell
.\openrivals\setup_local_runtime.ps1 -ProjectRoot "C:\ACE Online\OpenRivals" -Mode Apply
```

Include `-Client` to check both engine variants and the updater too. To remove
legacy local-only block rules without changing or restarting SQL:

```powershell
.\openrivals\setup_local_runtime.ps1 -ProjectRoot "C:\ACE Online\OpenRivals" -Mode Apply -Client -FirewallOnly
```

Both apply modes require administrator approval and stopped game servers.
Only legacy rules in the OpenRivals local-runtime group whose executable path
matches this installation are removed. Rules for other installations, unrelated
rules and Windows Firewall profiles are not changed.
Use `-Mode Check -Client` for a read-only prerequisite/SQL check without firewall
policy access.

It changes only the dedicated SQL instance's networking/authentication, restarts
that service, protects private configuration and removes matching legacy block
rules. The panel never elevates itself. Once the dedicated databases are
prepared, finish configuration from a normal terminal with all game servers
stopped:

```powershell
python -m openrivals.prepare_runtime
```

Preparation keeps private credentials, original game configs and the original
SQL registry snapshot under `data/private/`. Do not publish these files or the
live global config. Native credential encoding is only obfuscation.

The private server/map identity uses `127.0.0.2` because the native IOCP code
treats exactly `127.0.0.1` as hostname auto-detection. Public/client addressing and
SQL remain `127.0.0.1`. FieldServer's NPC allowlist uses the native prefix
`127.0.0.`: TCP connections arrive from `.1`, while its configured UDP map peer
is `.2`. Allowing only `.1` rejects NPC map startup packets and leaves the world
without spawned enemies. This prefix allows only host-loopback addresses, not
LAN clients or independent realms.
For installations prepared before this fix, exit the game, stop the servers,
rerun `python -m openrivals.prepare_runtime`, and then start the servers again.
Restarting alone does not rewrite an existing configuration. Verify the fresh
FieldServer log contains `UDP Socket ready for NPC Server` for all 205 maps,
including `MapIndex(3302)` (Stones Ruin), and no rejected
`T_FN_MAPPROJECT_START` messages. These handshakes have been verified against the
bundled runtime, and an in-game check confirmed visible, attackable enemies in
Stones Ruin. Enemy kills, rewards and mission progression remain unverified.

Preparation also adds a missing faction initializer and missing faction rows,
and seeds the six-step, 42-day war schedule only if its table is empty. Existing
schedule/progress is not overwritten. An expired schedule after a long offline
period may need explicit maintenance. The supplied declaration script drops a
table and must not be blindly executed against saves.

Use **Server & panel > Start local servers** and **Stop local servers**.
Only the bundled local installation at `127.0.0.1:15100` can be started. Remote
world selection cannot start or stop someone else's server. Stop always targets
only this panel's own processes, even if a remote preset is selected.

Native logs still contain package/template and auxiliary-service warnings.
Startup does not establish mission, combat or progression correctness. Arena
services are not part of this five-process milestone.

## Remaining game integration

Before calling this a fully accepted release:

1. Verify flying/navigation, combat, missions, equipment and
   progression; repair required world state based on observed failures.
2. Verify saves survive complete client/server restarts, including a test with
   internet disconnected.
3. Apply supported rate controls and validate their actual in-game effects.
4. Verify the implemented Host/Join flow on two PCs, including real play,
   automatic local replication and both-side interruption recovery.

Portable pilots for trusted co-op now have a versioned character/item/quest
format, host-side import/export, ID remapping and automatic checkpoint recovery.
Distributed-build and two-PC release acceptance remain outstanding.
Do not copy entire databases between unrelated worlds.

### Future implementation: market price editor

- [ ] Add dashboard controls for server-owned market pricing.
- [ ] Support a global price multiplier and category-specific multipliers.
- [ ] Allow individual item-price overrides.
- [ ] Expose the cash-to-SPI conversion rate (currently 1 cash unit = 1,000 SPI).
- [ ] Clearly indicate that pricing changes affect newly generated listings;
      preserve existing offers and never modify player-owned listing prices.

### Destruction Auction House

**World tools > Rewards & economy** has a separate editor for the native destroyed-equipment bidding
auction. It is not the fixed-price market. Controls include enabling auctions,
start interval, duration, destroying pilot's minimum level, weapon/armor and
engine/radar/permanent-accessory enchant thresholds, selection percentage,
starting SPI, required bidding chips, claim window, and a startup/resume round.
Changes require stopped local servers, no connected pilots and no unexpired
auction round. Previous policies are recorded in SQL.

Defaults follow the modern three-hour description on the
[wiki](https://aceonline.fandom.com/wiki/Destruction_Auction_House): level 100,
13 enchants for weapons/armor, 3 for support equipment, 50% selection, 100,000 SPI,
and 24 hours to claim. The wiki also describes older weekly and 10-enchant
variants; thresholds are configurable rather than treated as universal.
The optional startup round starts on the first native minute tick; later rounds
use local-clock intervals. Selection rounds down, so choose 100% for very small
offline pools.

No player equipment is destroyed or invented by opening the dashboard.
The auction remains empty until qualifying equipment actually breaks during an
upgrade. Artificial server-supplied auction lots remain a separate future option,
not silently mixed into authentic destroyed-player stock.

The matching native update fixes intake/selection, bidding persistence, round
completion, multi-item winner lookup and one-time claims. Claimed items retain
their original UID, enchantments and stored metadata; SPI is paid at collection,
not bidding. Claim deadlines retain the rules of their original round. The
dashboard reports pending, active and claimable lots. Deploy the staged native
update on the next stopped-server start; an already running game is not updated.
Claim windows are restricted to 1-24 hours to preserve compatibility with the
original client's claim-expiry checks. Its countdown is adjusted to the saved
round's actual deadline without changing the original client or network format.

### Dashboard expansion references

The supplied screenshots in `C:\ACE Online\References` guide the dashboard
layout and management workflow, adapted to ACE rather than copying DarkOrbit
mechanics or artwork. The current navigation groups existing features into:

| Section | Contents |
| --- | --- |
| Play | Client launch, active pilot artwork and selected-world shortcuts |
| Pilots & saves | Pilots/profiles and equipment/inventory subpages |
| World tools | Worlds/multipliers, live map and rewards/economy subpages |
| Client | Display mode and resolution for the next launch |
| Server & panel | Server start/stop, transient startup progress, processes and diagnostics |

The active pilot/world selectors remain above every page; native ACE gear and
portrait pictures provide the save context. Sidebar telemetry follows actual
panel, server and client states. Runtime polling preserves unsaved editor
values. Existing page links still work, including `#map` and `#inventory`;
`#display` and `#economy` open the newly separated sections. Refresh the browser
to load this frontend-only layout update; native servers do not need restarting.

Remote joining, portable-save import/export, calendar and additional editors
are not exposed as working features. Planned editor and SQL-backed controls:

- [ ] **Pilot and loadout editor:** native portraits, saved currencies/XP/stats,
      pictured equipment slots, item tooltips, and compatible equip/unequip.
      Keep actual gear conversion separate from launcher gear preferences.
- [ ] **Item catalogue:** searchable native pictures, category/gear/level filters,
      quantities, and validated grants through the native reward/admin path.
- [ ] **Item editor:** distinguish owned-item enchantments/prefixes/suffixes from
      global item templates. Validate native limits and client compatibility.
- [ ] **Economy:** NPC-shop prices, native cash-shop prices, generated market
      stock and future-listing price policy, mission rewards, and real rate controls.
- [ ] **NPC/world editor:** NPC health/damage/rewards, per-map populations,
      respawn regions/timers, and map/warp previews. Some definitions live in map
      and configuration files, not SQL; do not present them as SQL-only switches.
- [ ] **Missions:** rewards, requirements and availability using the native quest
      configuration, not by changing a pilot's SQL quest-completion flags.
- [ ] **Events/calendar extensions:** editable Happy Hour bonus values, native
      hot reload, and reliable timed activation for legacy level-up reward types.
      The implemented Events tab already supports the calendar and safe native
      event-period changes described above.
- [ ] **Saves:** per-pilot snapshots, backups, restore, validated import/export,
      and isolated custom-world presets while retaining an untouched baseline.
- [ ] **Friends:** host/join settings, explicit addresses/ports and access controls;
      keep SQL private and preserve the current loopback default.

Editable settings need typed allowlisted forms, searchable human-readable
labels, validation, original-versus-draft comparison, Save/Cancel, and recoverable
backups/auditing. Show whether each setting is live, requires server restart,
or also requires matching client data. SQL is the authoritative persistence
layer, not a license to change cached game data behind online players.
These are planned controls, not claims that the corresponding editors exist.

Do not publish upstream source/assets or bundled database contents without
establishing redistribution rights. A public GitHub repository is not proof of
permission.

## Validate

```powershell
python -m unittest discover -s tests -v
node --check openrivals\ui\app.js
```

Tests use temporary settings and a loopback HTTP server. They do not execute ACE
binaries, install software, restore databases or change game configuration.
The SQL integration test is opt-in. It creates temporary test pilots in the
dedicated clean instance, verifies starter inventory, idempotence, ownership
filtering and transaction rollback, then deletes only those test pilots:

```powershell
$env:OPENRIVALS_TEST_SQL = "1"
python -m unittest discover -s tests -p test_database.py -v
Remove-Item Env:\OPENRIVALS_TEST_SQL
```

`--data-dir` isolates launcher settings, **not SQL**. Do not use the integration
test against a different installation or an actively running game server.

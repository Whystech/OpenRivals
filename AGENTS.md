# Project guidance for coding agents

## Product and user experience

- OpenRivals is a local-first ACE Online EP4.6 dashboard for solo play and
  trusted private co-op on Windows. Explain features as dashboard click paths
  for ordinary players first; put protocols, SQL, build commands and detailed
  caveats in `docs/DEVELOPMENT.md`.
- Use plain, descriptive dashboard headings and help text; avoid promotional
  slogans and flight-themed filler in player-facing copy.
- Minimize joining friction. The user manually chooses the host address;
  starting local servers automatically hosts the home world. Do not restore
  redundant access modes, port entry or saved-host certificate prompts for
  fresh joins. Preserve active-session identity/checkpoint integrity separately
  from fresh-join discovery.
- Avoid claiming multiplayer, fresh-PC setup or a packaged EXE works without
  the corresponding real-world verification. A source tag is not a full
  download; locally built native assets are not automatically redistributable.

## Saves and safety

- The joining pilot's local account is authoritative. Transfers and portable
  checkpoints carry the whole account roster and shared balances; do not
  replace a visitor's local SQL database with the host's.
- Favor automatic recovery to the newest checkpoint actually received locally
  if a host cannot be contacted. Say plainly that progress after that
  checkpoint can be lost. Do not imply a mission completion immediately
  transfers a checkpoint; periodic transfer is about four minutes when healthy.
- Preserve existing saves and installed databases during setup and release
  changes. Require explicit confirmation for destructive recovery actions;
  never treat database reset as routine troubleshooting.
- The launcher profile's preferred nation is not the native character's
  `InfluenceType`. Host-side guest names are currently session-suffixed and
  can disrupt native name-based friend entries. Do not promise stable names
  or friend-list migration without solving collisions and retained SQL rows.

## Implementation and verification

- Python standard-library HTTP panel and vanilla HTML/CSS/JavaScript live
  under `openrivals/`; native changes have matching source provenance under
  `native/`. Keep source, deployed native binaries and release provenance
  matched. Only one managed installation/SQL instance per PC is supported.
- Use focused tests for changed behavior (`python -m unittest discover -s
  tests` for a broad Python check). For UI documentation, compare button
  labels with `openrivals/ui/index.html` and capture screenshots from the
  running dashboard, not mockups. Do not publish private paths, credentials,
  LAN addresses or personal data in screenshots.
- Build output and private `data/`, `runtime/`, `source/` and `Releases/`
  are not source deliverables. Do not push generated installers, game assets,
  keys or personal saves merely to make a release appear complete.
- Do not add Copilot author or co-author attribution to project commits.

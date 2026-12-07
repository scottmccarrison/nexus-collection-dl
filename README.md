# nexus-collection-dl

Download and manage [Nexus Mods](https://www.nexusmods.com/) collections on Linux and macOS. Works with any game - Baldur's Gate 3, Starfield, Cyberpunk 2077, you name it.

**An interactive shell and CLI.** Open a shell with `nexus-dl` and manage mods with commands like `/sync`, `/deploy`, `/profile`. Or script it with `nexus-dl sync`, `nexus-dl deploy`, `nexus-dl profiles use`. Switch between mod sets, detect conflicts before they break your game, and troubleshoot broken mods with guided bisection.

**Made by a modder, for modders.** I've been playing and modding games for many years. I built this tool because I wanted something I'd actually use to play Skyrim and Witcher 3 - a tool that gets out of your way and helps when things break.

## Quick start

```bash
# Install
uv tool install nexus-collection-dl

# Configure (detects Steam, asks where collections live)
nexus-dl setup

# Download a collection
nexus-dl sync https://next.nexusmods.com/skyrimspecialedition/collections/XXXX ~/nexus-collections

# Install mods into your game
nexus-dl deploy ~/nexus-collections/CollectionName
```

Or just run `nexus-dl` after setup to open the interactive shell.

**New to the command line?** Read the [Beginner's Guide](GUIDE.md) - it walks through every step including installing a terminal.

## Common tasks

| I want to... | Command |
|---|---|
| Download a collection | `nexus-dl sync <url> <dir>` |
| Install mods into my game | `nexus-dl deploy <dir>` |
| See what would be installed | `nexus-dl deploy <dir> --dry-run` |
| Remove deployed mods | `nexus-dl undeploy <dir>` |
| Add a single mod | `nexus-dl add <nexus-url> <dir>` |
| Turn off a mod temporarily | `nexus-dl disable --mod-id 12345 <dir>` |
| Remove a mod completely | `nexus-dl remove --mod-id 12345 <dir>` |
| Reclaim disk space | `nexus-dl gc <dir> --apply` |
| See what I have | `nexus-dl mods <dir>` |
| Create a mod set (profile) | `nexus-dl profiles create <name> --game <domain>` |
| Switch between mod sets | `nexus-dl profiles use <id>` |
| Check for a newer version | `nexus-dl update` or `/update` in the shell |
| Make "Mod manager download" clicks work | `nexus-dl handler install` |

Every command takes `--help` for its options. Add `--json` before any command for machine-readable output.

## Witcher 3 notes

W3 modding has a few rules that are not obvious from the Nexus page.

**Game generation.** Mods are tagged for Classic (1.32), Next-Gen (4.x), or Remastered (5.x). On a Remastered install, prefer Remastered-tagged collections. Classic mods often fail to compile or merge cleanly against 5.x scripts; nexus-dl will warn and leave those files unmerged rather than ship a broken merge.

**Script conflicts.** If two mods replace the same game script, deploy merges them into `Mods/mod0000_nexusdl_merged`. Clean merges only; a conflict is left alone rather than shipped with markers. Same-generation Remastered mods that edit different parts of a file usually merge. Classic-era mods against a 5.x game often do not (the vanilla text drifted). Check `nexus-dl health` - it reports which conflicts are merged and which still need Script Merger. One mod still wins an unmerged collision at load time, so some mods can be inert until that file is merged.

**First boot after deploy.** The game recompiles its script cache after script changes. The first launch can look stuck on the loading screen for several minutes while that finishes. Force-killing mid-compile leaves the cache dirty; wait, or kill and relaunch once if it exceeds ten minutes.

**ASI loader mods.** Some mods (first person, certain utilities) use a proxy DLL (`winmm.dll` next to `*.asi`). On Proton the game will load Wine's builtin DLL instead unless you override it:

```bash
# Steam launch options
WINEDLLOVERRIDES="winmm=n,b" %command%
```

or set `winmm` = `native,builtin` in the prefix's `HKCU\Software\Wine\DllOverrides`. Without that, those mods are silently inactive.

**Mods the game turns off.** If the game rejects a mod (Mod Verification dialog), deploy leaves it disabled on later runs and says so. Retry with `nexus-dl deploy <dir> --force-enable <mod>` or Options > Mods in game.

## Installation

Python 3.10+ required. PyPI packages are published with each GitHub release.

**With `uv tool` (recommended):**

```bash
uv tool install nexus-collection-dl
```

**With `pip`:**

```bash
pip install nexus-collection-dl
```

**Upgrade:**

```bash
uv tool upgrade nexus-collection-dl
# or
pip install -U nexus-collection-dl
```

**From source** (git, if you need a branch that is not on PyPI yet):

```bash
uv tool install "nexus-collection-dl @ git+https://github.com/scottmccarrison/nexus-collection-dl@beta"
```

**With Docker (includes LOOT plugin sorting):**

```bash
git clone https://github.com/scottmccarrison/nexus-collection-dl.git
cd nexus-collection-dl
docker compose build
```

If Rust is installed, the setup script builds `libloot` for plugin sorting. Without it, the tool still works - it just won't auto-sort plugins for Bethesda games.

### Install from beta

Beta gets new features first and can change between points:

```bash
uv tool install "nexus-collection-dl @ git+https://github.com/scottmccarrison/nexus-collection-dl@beta"
```

## Setup

```bash
nexus-dl setup
```

Detects your Steam root, asks where collections live, and offers to install the `nxm://` click handler so "Mod manager download" clicks land in nexus-dl. For scripts: `nexus-dl setup --non-interactive --collections-root ~/nexus-collections`.

## Shell

Run `nexus-dl` with no arguments to open the interactive shell over your collections. Type `/help` for commands. Key ones:

- `/sync` - download or refresh a collection
- `/deploy` - install mods into your game
- `/mods` - see what you have
- `/status` - health check and overview
- `/config` - change where collections live
- `/update` - check for a newer version

The shell also notices when you click "Mod manager download" on the Nexus site and offers to handle the download.

## Machine-readable output

Add `--json` before any command for structured output on stdout:

```bash
nexus-dl --json status ~/nexus-collections/MyCollection
```

Prose goes to stderr, so `2>/dev/null` gives you clean JSON.

## Free vs Premium accounts

Premium users download directly through the API. Free users register a pending download and finish it manually from the Nexus website, then run `nexus-dl import` to bring the files in. The tool tells you which mode it is using.

## Load order

The tool generates `Plugins.txt` from the collection's manifest order. For Bethesda games (Skyrim, Fallout, Starfield), it also writes the `*Custom.ini` needed for mods to load. With `libloot` installed, plugins are LOOT-sorted instead of using manifest order.

**Skyrim 1.6.1130+ plugin enables.** That game build can uncheck every plugin on launch (Vortex and MO2 users hit the same bug). Files in `Data/` are not enough: a plugin listed in `Plugins.txt` without a leading `*` will not load. After deploy, nexus-dl writes `*` entries and locks `Plugins.txt` read-only. Unlock the file only if you need the in-game Creations menu to change the list, then run deploy again to re-lock. `nexus-dl health` reports plugins that are deployed but inactive.

**Engine Fixes.** If `Data/SKSE/Plugins/EngineFixes.toml` is present, deploy sets `EnableAchievementsWithMods = false` (that hook can put 1.6.1130+ into a state that disables all plugins). It also sets `SaveAddedSoundCategories` and `SaveScreenshots` to false. Change those lines yourself only if you know you need them.

**If a house or quest looks vanilla**, the plugin is probably not enabled. Check `nexus-dl health` ("Plugin enable") before blaming the mod.

## Upgrading and downgrading

The tool checks GitHub for newer versions on every command. In the shell, `/update` shows the current version and how to upgrade.

**Upgrade** (installed from PyPI):

```bash
uv tool upgrade nexus-collection-dl
# or
pip install -U nexus-collection-dl
```

If you installed from git, `uv tool upgrade` stays on that git source. Switch to the PyPI package with:

```bash
uv tool install nexus-collection-dl --force
```

**Downgrade** (replace `0.7.0` with the version you want):

```bash
uv tool install nexus-collection-dl==0.7.0
```

Config, handler mappings, and collection state survive both. Features from a newer version are unavailable in an older one.

## Command reference

| Command | What it does |
|---|---|
| `setup` | Configure collections root and game detection |
| `sync <url> <dir>` | Download a collection |
| `deploy <dir>` | Install mods into your game directory |
| `undeploy <dir>` | Remove deployed mod files |
| `add <url> <dir>` | Add a single mod |
| `add-local <name> <dir>` | Register a local mod |
| `import <dir>` | Import manually downloaded files |
| `remove --mod-id N <dir>` | Remove a mod from state and disk |
| `enable / disable --mod-id N <dir>` | Turn a mod on/off |
| `mods <dir>` | List tracked mods |
| `collections [root]` | List collections |
| `games [root]` | List games with mod counts |
| `status <dir>` | Show status vs latest revision |
| `gc <dir>` | Reclaim disk from old archives |
| `load-order <dir>` | Regenerate load order |
| `handler` | Manage nxm:// click handling |
| `update <dir>` | Check for updated mods |
| `track-sync` | Manage Nexus tracked-mod sync |
| `profiles` | Switch between mod sets (profiles) |
| `health` | Run installation health checks |
| `shell` | Open the interactive shell |
| `nxm <url>` | Handle an nxm:// link (called by the browser) |

Every command takes `--help`. `--json` (before the subcommand) gives machine-readable output.

## More

- **[Beginner's Guide](GUIDE.md)** - full walkthrough for new users
- **[Discussions](https://github.com/scottmccarrison/nexus-collection-dl/discussions)** - questions and beta testing
- **[Issues](https://github.com/scottmccarrison/nexus-collection-dl/issues)** - bug reports
- **[Agent skill](.agents/skills/nexus-dl/)** - for AI harnesses

## License

MIT

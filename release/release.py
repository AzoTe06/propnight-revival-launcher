"""Publish an update for the launcher.

    python revival/release/release.py            build the manifest, sign it, upload what changed
    python revival/release/release.py --dry-run  build and sign only (revival/release/out/)
    python revival/release/release.py --beta     publish to the test channel only (prints its code)
    python revival/release/release.py --diag     publish to the diagnostic channel only (code diag-...)

Test channel: the same files, under a manifest in a secret folder of the VPS
(updates/beta-<code>/, no directory listing). Its code is in
revival/release/.beta-code (private, created on the first --beta); a player
types it in the launcher's Settings > Test channel. A normal release.py then
publishes the tested install to everyone.

What players get is the list below, taken from this PC's patched game install
(the reference install). Files go to the Cloudflare R2 bucket under their SHA-256
(content-addressed: an unchanged file is never uploaded again; downloads from R2
cost nothing). Only the small signed manifest is on the VPS. R2 credentials and
the bucket's public URL: revival/release/.r2.json (private). The manifest is
signed with the private key revival/release/.signing-key.pem (never uploaded,
never published); the launcher only accepts a manifest signed with the matching
public key built into it.
"""
import argparse, base64, hashlib, importlib.util, json, os, re, sys, time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REVIVAL = HERE.parent
sys.path.insert(0, str(REVIVAL / "tools"))
from game_root import COMMON  # noqa: E402  (reference install: steamapps/common)
GAME = COMMON / "Propnight"                  # game root as seen by the launcher
BASE_URL = "https://api.propnightrevival.online/updates/"   # manifest (VPS)
R2_CONFIG = HERE / ".r2.json"
REMOTE_DIR = "/opt/propnight-revival/updates"
BETA_CODE = HERE / ".beta-code"
# diagnostic channel (launcher >= 1.17.3): code "diag-...", its players count as public, the mod measures its ticks
DIAG_CODE = HERE / ".diag-code"
# map test channel (2026-11-30): the diagnostic channel plus the map paks under test (MAPS_TEST: paks cooked by the
# modkit, copied there), for the team only (server/src/channel.mjs gives its code to the team accounts in place of the
# diagnostic one). Code "diag-maps-...": the launcher, the game and the mod take it as diag. Every --diag publishes it too
# (it never falls behind diag); --maps publishes it alone (a new map test).
MAPS_CODE = HERE / ".maps-code"
MAPS_TEST = REVIVAL / "modpak" / "maps-test"


def beta_code(path=BETA_CODE, prefix=""):
    if not path.exists():
        import secrets
        path.write_text(prefix + secrets.token_urlsafe(12).replace("_", "x").replace("-", "y") + "\n", encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()

# Paths relative to the game root (steamapps/common/Propnight).
FILES = [
    "Propnight/Binaries/Win64/dwmapi.dll",
    "Propnight/Binaries/Win64/UE4SS.dll",
    # Visual C++ 2015-2022 runtime (14.44) next to the exe: UE4SS needs msvcp140_atomic_wait / codecvt_ids, missing on a
    # PC with only the game's older runtime (2026-12-14: 3 new players never got UE4SS to start)
    "Propnight/Binaries/Win64/msvcp140.dll",
    "Propnight/Binaries/Win64/msvcp140_1.dll",
    "Propnight/Binaries/Win64/msvcp140_2.dll",
    "Propnight/Binaries/Win64/msvcp140_atomic_wait.dll",
    "Propnight/Binaries/Win64/msvcp140_codecvt_ids.dll",
    "Propnight/Binaries/Win64/vcruntime140.dll",
    "Propnight/Binaries/Win64/vcruntime140_1.dll",
    "Propnight/Binaries/Win64/UE4SS-settings.ini",
    "Propnight/Binaries/Win64/Mods/PropnightLoginBypasser/Scripts/main.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/main.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/social.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/hosting.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/lobby.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/endscreen.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/fixes.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/maps.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/lootbox.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/commands.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/diagnostics.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/anticheat.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/hostleft.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/mapselect.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/overlay.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/channel.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/replay.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/resume.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/teamwheel.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/antistun.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/browser.lua",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/browser_shade.png",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/browser_wrench.png",   # the server list: machines repaired
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/browser_seat_free.png",   # the server list: a free seat
    # anti-cheat: the programs that open the game to write into it (tools/guard, loaded by anticheat.lua)
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/RevivalGuard.dll",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/online.txt",
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/avatar.png",   # squad / friends avatar picture
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/teamwheel.png",   # the voice wheel's team page icon
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/antistun.png",   # the killer's anti-stun shield
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/profile.png",  # TAB: open the player's profile in the launcher
    "Propnight/Binaries/Win64/RevivalRelay/RevivalRelay.exe",
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalOnline_P.pak",
    # gameplay Blueprint fixes (same-length patches, tools/kismet/build_fixes_pak.py)
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalFixes_P.pak",
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalBalance_2_P.pak",   # killer balance (build_balance_pak.py), above the fixes
    # Steam emulator (Goldberg, LGPL): the game runs without Steam's client
    "Engine/Binaries/ThirdParty/Steamworks/Steamv147/Win64/steam_api64.dll",
]
# Test channels only (--beta / --diag): the in-game admin menu (F10: money, items, machines, teleport). Never in the
# public manifest: build() refuses it there. The mod also stays off unless the launcher wrote the channel's flag file,
# and the launcher (1.18.2+) deletes it on a PC back on the public release.
TEST_ONLY_FILES = [
    "Propnight/Binaries/Win64/Mods/PropnightAdmin/Scripts/main.lua",
]
# Public since 2026-11-26 (the Keymaster's Game update): TeamGen (teammates' health, state and what they do in the
# HUD's player list), ability stats (info button in Customization), the Possum's and Aisha's brains (host), the items
# (killer's item bar time, item cards). The interaction diagnostics stay on the test channels (main.lua).
TEST_ONLY_FILES += ["Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/interactdiag.lua"]
# Christmas main menu (2026-12-11, public since the Winter Update 2026-12-14): the modkit's Xmas map cooked as
# Test0_MAIN_MENU_3 + its cameras (C:/PNRev/PortTools/port/decomp/_agent/xmas_pak/pack.py), and the December 2021 menu music
# (carol bells) as an addon to MusicUI.bank (tools/fmod/ezaddon.py; launcher 2.0.54+ applies addons to any bank)
FILES += ["Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalXmasMenu_P.pak",
                    "Propnight/Content/FMOD/desktop/MusicUI.bank.ezaddon"]
# The old propmachine's sounds on the 2021 / May 2022 maps (2026-12-19, tools/fmod/event_bank.py; played by RevivalFixes,
# old_machine_sounds.py, which lists them in BankLookup)
FILES += [f"Propnight/Content/FMOD/desktop/{n}.bank" for n in ("RevivalOldMachine", "RevivalOldMachine2021")]
# map intros (loading videos) of classic maps, picked by fixes.lua (2026-12-13)
FILES += ["Propnight/Content/Movies/Fantasticville_Intro.mp4", "Propnight/Content/Movies/FarmNight_Intro.mp4"]
FILES += ["Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/teamgen.lua"]
FILES += [f"Propnight/Binaries/Win64/Mods/PropnightLocalMap/teamgen_{n}.png"
          for n in ("gen", "gen_red", "medkit", "revive", "unhook", "exit", "down", "chair", "ring", "ring_dash",
                    "dot", "dot_empty", "boost", "glow", "wolf", "heart", "heart_empty")]
FILES += ["Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/abilitystats.lua",
          "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/clonebrain.lua",
          "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/aishabrain.lua",
          "Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/killeritems.lua"]
# Anti-3-gen (2026-12-02, a community dev's RevivalAnti3Gen; its Blueprint part in RevivalFixes, fix_anti3gen)
FILES += ["Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/anti3gen.lua"]
FILES += [f"Propnight/Binaries/Win64/Mods/PropnightLocalMap/anti3gen_{n}.png" for n in ("flame", "pip", "pip_empty")]
# Killer chest rework (2026-12-04, a community dev's RevivalKillerChest; its two Blueprint values in RevivalFixes,
# fix_killer_chest_items)
FILES += ["Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/killerchest.lua"]
FILES += [f"Propnight/Binaries/Win64/Mods/PropnightLocalMap/killerchest_{n}.png" for n in ("gift", "chain", "chain_white")]
# Killer events rework (2026-12-04, a community dev's RevivalKillerEvents; its Blueprint part in RevivalFixes, fix_killer_events)
FILES += ["Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/killerevents.lua",
          "Propnight/Binaries/Win64/Mods/PropnightLocalMap/killerevents_rage.png"]
# The killer's stun of 1.0.6 (2026-12-14, a community dev's RevivalStun106, ported into stun106.lua)
FILES += ["Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/stun106.lua"]
# In-game FPS counter (2026-12-07): its on/off row in the game's Graphics settings
FILES += ["Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/fpscounter.lua"]
# Unstuck button in the game's settings (2026-12-13), greyed until the player is really stuck or in the void
FILES += ["Propnight/Binaries/Win64/Mods/PropnightLocalMap/Scripts/unstuck.lua"]
FILES += [f"Propnight/Binaries/Win64/Mods/PropnightLocalMap/itemcard_{n}.png"for n in ("frame", "header", "icon", "track", "fill", "shadow")]
FILES += [f"Propnight/Binaries/Win64/Mods/PropnightLocalMap/abilitystats_{n}.png"
          for n in ("info", "info_hover", "close", "close_hover", "frame", "perkbox", "perkicon", "badge", "header", "shadow")]
# The AI bots (mod/RevivalSpawns, since 2026-11-08): the mod (asleep until the host's ADD BOT button) and the navmesh
# levels of the classic maps that have none (loaded on the host only; the 2021 and Reborn Beta ones since 2026-11-08).
# Public since 2026-11-09 (the big update: the AI bots for everyone).
BOT_PARTS = [line.strip() for line in (REVIVAL / "mod/RevivalSpawns/Scripts/bots/files.txt").read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.strip().startswith("#")]
BOT_FILES = ["Propnight/Binaries/Win64/Mods/RevivalSpawns/Scripts/main.lua",
             "Propnight/Binaries/Win64/Mods/RevivalSpawns/Scripts/bots/files.txt"]
BOT_FILES += [f"Propnight/Binaries/Win64/Mods/RevivalSpawns/Scripts/bots/{name}" for name in BOT_PARTS]
# One pak with every map's navmesh level (2026-11-08: kit Tools/cook_map.py stages merged, tools/... see HANDOFF); the
# per-map paks before it are in REMOVED_FILES
BOT_FILES += ["Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalMap_BotsNav_P.pak"]
OLD_NAV_PAKS = [f"Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalMap_{name}Nav_P.pak" for name in ("FarmDay", "Castle", "Village",
                "Abbey2021", "Camp2021", "House2021", "CampRB", "FarmRB")]
TEST_ONLY_MODS = ["PropnightAdmin"]
# custom maps of the UE kit (Tools/cook_map.py --install, a local test build): their paks stay on the test channels
CUSTOM_MAP_PAKS = [f"Propnight-WindowsNoEditor_RevivalMap_{name}_P.pak" for name in ("FarmSmallDay", "CampDay", "EditorFlat")]
# (no large file since the classic maps DLC split, 2026-10-30)
LARGE_FILES = []
# Optional content (launcher DLC tab): files installed only when the player turns their pack on. Since 2026-10-30 the
# classic maps are three packs (tools/kismet/split_dlc.py): each year's maps, their fixes and their own art in one pak,
# and a common pak (what several years share, the props' breakage table, the 1.0.6 machine model) with the selector
# list, both installed with any of the three. A file's value: its pack, or the list of packs any of which installs it
# (manifest "dlc": the first one, for launchers before 1.50; "dlcAny": the list).
CLASSIC = ["classic-2021", "classic-2022", "classic-2023"]
DLC_FILES = {
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalClassicCommon_10_P.pak": CLASSIC,
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalMenuClassic_1_P.pak": CLASSIC,
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalClassic2021_11_P.pak": "classic-2021",
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalClassic2022_12_P.pak": "classic-2022",
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalClassic2023_13_P.pak": "classic-2023",
    # small fixes over a year's pak (its levels changed since, without sending the big pak again; 2026-10-30: the 1.0.6
    # machine model kept loaded by the 2021 / May 2022 maps)
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalClassic2021Fix_14_P.pak": "classic-2021",
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalClassic2022Fix_15_P.pak": "classic-2022",
    # Fantasticville (December 2022), rebuilt in the UE kit (C:/PNRev, Tools/cook_map.py): its level in the 2022 fix pak
    # (modpak/RevivalClassic2022Fix_15_P), Fantasticville's 2022 version in the selector (mapselect.lua); its picture:
    "Propnight/Binaries/Win64/Mods/PropnightLocalMap/fantasticville2022.jpg": "classic-2022",
    # over the common pak: the 56 files with Cyrillic letters in their names the split dropped (broken crown, Corgis,
    # cabinet table; the Castle chandelier, the kitchen furniture, the crown's textures) and Abbey (2021)'s toy car breakage
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalClassicCommonFix_16_P.pak": CLASSIC,
    # the Reborn Beta maps (2026-11-03, a community member's: tools/kismet/reborn_beta.py), with their own map list
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalRebornBeta_17_P.pak": "reborn-beta",
    # over it: the farm's small lights without dynamic shadows (42 -> 237 fps; tools/kismet/reborn_beta.py fixpak)
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalRebornBetaFix_18_P.pak": "reborn-beta",
    # the classic packs' packages its levels and materials use (344, ~400 MB): the DLC works without any classic pack
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalRebornBetaClassic_19_P.pak": "reborn-beta",
    # Keymaster's Game (2026-11-16, test channels only: TEST_ONLY_PACKS): the three 4v4 maps of May 2022 and what they
    # use (tools/kismet/keymaster_dlc.py): levels and their art, the classic packs' packages, the 2022 hunters, the 4v4
    # HUD. Not RevivalKeymasterOld_26_P (the old-man Keymaster, set aside: the 4v4 mode has no killer)
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalKeymaster_22_P.pak": "keymaster",
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalKeymasterClassic_23_P.pak": "keymaster",
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalKeymasterHunter_24_P.pak": "keymaster",
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalKeymasterUI_25_P.pak": "keymaster",
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalKeymasterFix_27_P.pak": "keymaster",   # House: lamps that lit through walls
    # community maps (kind "community"): name, picture, creator and visibility come from Admin › Community maps
    "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalMap_CustomSchool_P.pak": "CustomSchool",
    "Propnight/Content/Movies/CustomSchool_Intro.mp4": "CustomSchool",   # its loading video (RevivalSpawns main.lua)
}
# packs only the test channels (--beta / --diag) list: a public manifest (--pre-public too) has neither the pack nor its
# files, build() refuses it otherwise; a public launcher turns their paks off at PLAY (not in the manifest: *.off-by-revival)
TEST_ONLY_PACKS = []   # keymaster public since 2026-11-26; CustomSchool (School Revival) since the Winter Update 2026-12-14
# files of a public pack only the test channels install (a map under test in a classic pack); its card too ("testOnly")
TEST_ONLY_DLC_FILES = []
TEST_ONLY_PAK_NAMES = []   # (was ["RevivalKeymaster"] until 2026-11-26)   # any pak so named, wherever it is listed (the old-man pak too)


def test_only_pack_file(rel):
    """A file only the test channels' packs install, or a Keymaster pak listed anywhere."""
    packs = DLC_FILES.get(rel)
    packs = [packs] if isinstance(packs, str) else packs or []
    return (bool(packs) and all(p in TEST_ONLY_PACKS for p in packs)) or any(n in rel for n in TEST_ONLY_PAK_NAMES) \
        or rel in TEST_ONLY_DLC_FILES
# Files of older releases a launcher (1.50+) deletes once the files of the packs it installs are in (the one classic
# maps DLC's paks: the same paths as the new ones', never loaded together); first when the disk lacks room for both
REMOVED_FILES = [f"Propnight/Content/Paks/Propnight-WindowsNoEditor_{n}.pak" for n in (
    "RevivalMaps_P", "RevivalMapsPatch_1_P", "RevivalMapsPatch_2_P", "RevivalMapsFix_3_P", "RevivalMapsSchool_4_P",
    "RevivalMapsHouse_5_P", "RevivalMapsFix_6_P", "RevivalMapsFix_7_P")] + OLD_NAV_PAKS
# the EZ voices withdrawn (the user, 2026-11-10: "rollback, it is all buggy"): the voice wheels as the game has them, the
# original Master.bank put back by the launcher (no addon in the manifest); tools/fmod/ezslot.py, ezgain.py, ezaddon.py,
# ezwheel_dt.py and release/dlc/ez/ kept for a later try. The team wheel (teamwheel.lua) stays.
# Fantasticville (2022)'s own pak on the test channels (diag 2026.12.12-2318): its level is in the 2022 fix pak since 2026-12-13
REMOVED_FILES += ["Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalMap_Fantasticville2022_P.pak"]
REMOVED_FILES += ["Propnight/Content/Paks/Propnight-WindowsNoEditor_EZWheel_P.pak", "Propnight/Content/FMOD/desktop/Master.bank.ezaddon"]
# every player: the game's own map selector list, sorted A to Z (build_modpak.py menu: RevivalMenuBase.pak)
FILES.append("Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalMenu_P.pak")
FILES.extend(DLC_FILES)
# Previews: cut from the October 2022 and May 2022 map selector atlases (revival/release/dlc, not published in the repo).
# The pack a player had before the split ("classic-maps") turns the three on (launcher 1.50: Updater.DlcDefaults).
DLC = [{
    "id": "classic-2021",
    "title": "2021 Classic",
    "description": "The first Abbey, Camp and House, as they were when Propnight came out in December 2021.",
    "maps": [
        {"name": "Abbey (2021)", "from": "December 2021", "image": "abbey-2021.jpg"},
        {"name": "Camp (2021)", "from": "December 2021", "image": "camp-2021.jpg"},
        {"name": "House (2021)", "from": "December 2021", "image": "house-2021.jpg"},
    ],
}, {
    "id": "classic-2022",
    "title": "2022 Classic",
    "description": "The maps of 2022 as they were before the Reborn update, with the snowy Fantasticville of December 2022.",
    "maps": [
        {"name": "Farm (day)", "from": "May 2022", "image": "farm-day.jpg"},
        {"name": "Castle", "from": "May 2022", "image": "castle.jpg"},
        {"name": "Village", "from": "May 2022", "image": "village.jpg"},
        {"name": "School (2022)", "from": "May 2022", "image": "school-2022.jpg"},
        {"name": "House (2022)", "from": "October 2022", "image": "house-2022.jpg"},
        {"name": "Fantasticville (2022)", "from": "December 2022", "image": "fantasticville-2022.jpg"},
    ],
}, {
    "id": "classic-2023",
    "title": "2023 Classic",
    "description": "The School and the House of the Reborn update, as they were in February 2023.",
    "maps": [
        {"name": "School (Reborn)", "from": "February 2023", "image": "school.jpg"},
        {"name": "House (Reborn)", "from": "February 2023", "image": "mansion.jpg"},
    ],
}, {
    "id": "reborn-beta",
    "title": "Reborn Beta",
    "description": "Camp and the small farm from the Reborn beta of October 2022, brought back by a member of the community.",
    "maps": [
        {"name": "Camp (Reborn Beta)", "from": "October 2022", "image": "camp-reborn-beta.jpg"},
        {"name": "Farm (Reborn Beta)", "from": "October 2022", "image": "farm-reborn-beta.jpg"},
    ],
}, {
    "id": "CustomSchool",
    "kind": "community",
    "title": "Custom School",
    "description": "A school made by a player with the Revival map kit.",
    "creator": {"name": "Quiiks"},
    "maps": [
        {"key": "CustomSchool", "name": "Custom School", "from": "November 2026"},
    ],
}, {
    # previews: the 2022 game's own pictures of these maps (May 2022 MapScreens atlas, sprites 1 / 8 / 10)
    "id": "keymaster",
    "title": "Keymaster's Game",
    "description": "The 4 vs 4 mode of 2022: hunters with guns against props, and the sides swap each round. On School, House and Castle.",
    "maps": [
        {"name": "School (Keymaster's Game)", "from": "May 2022", "image": "school-keymaster.jpg"},
        {"name": "House (Keymaster's Game)", "from": "May 2022", "image": "house-keymaster.jpg"},
        {"name": "Castle (Keymaster's Game)", "from": "May 2022", "image": "castle-keymaster.jpg"},
    ],
}]
DLC_IMAGES = HERE / "dlc"
# Public release (launcher 1.41.0+): the only DLLs next to Propnight.exe and paks under Content/Paks that load, besides
# the files above. Any other DLL there (version.dll, winmm.dll…: loaded by Windows with the game, another UE4SS or a
# trainer) or pak (pak signing is off in the exe patch) is turned off; a game DLL with another hash stops PLAY.
# The reference install's hashes are read at build, plus those of the March 2023 build (10856378, v5.4.4) that differ.
GAME_DLLS = ["D3DCompiler_43.dll", "libcrypto-1_1-x64.dll", "libcurl.dll", "libssl-1_1-x64.dll", "msacm32.dll",
             "turbojpeg.dll", "xinput1_3.dll"]
GAME_DLLS_OLDER_BUILD = {
    "libcrypto-1_1-x64.dll": "7d0bca5463c7a3510e0ac039200ed46b40667008c458d68969a46acac658bfc3",
    "libcurl.dll": "4eb547db7375076f90b9b406e5b82f59d06e629513954c75cfdf43292f248098",
    "libssl-1_1-x64.dll": "83890e946259d44a7fc6d0b8e5a997d59e662251fa330965dc0849985d6f30a7",
    "turbojpeg.dll": "de61126e8459634801d09a6953a06b6c5c9e5a2c66a49f34dc91438508ea0e05",
}
GAME_PAKS = ["Propnight-WindowsNoEditor.pak"]
LAUNCHER = REVIVAL / "launcher/dist/PropnightRevival.exe"   # dotnet build -c Release -o dist

# The launcher is published as built (2026-11-01): the ConfuserEx obfuscation of 1.52.0 / 1.53.0 is withdrawn, Microsoft's
# machine-learning guess (Trojan:Win32/Wacatac.C!ml) flagged it again and again; the cheat checks that matter are the
# server's, the host's and RevivalGuard.dll (loaded by the mod), not the launcher's. tools/confuserex is kept unused.
LAUNCHER_VERSION_FILE = REVIVAL / "launcher/version.txt"


def check_launcher_built(version):
    # the exe must be the version announced (2026-12-17: 2.0.121 announced with the 2.0.120 exe: endless update loop)
    import ctypes
    from ctypes import wintypes
    path = str(LAUNCHER)
    size = ctypes.windll.version.GetFileVersionInfoSizeW(path, None)
    buf = ctypes.create_string_buffer(size)
    ctypes.windll.version.GetFileVersionInfoW(path, 0, size, buf)
    ptr, n = ctypes.c_void_p(), wintypes.UINT()
    ctypes.windll.version.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(n))
    ms, ls = ctypes.cast(ptr, ctypes.POINTER(wintypes.DWORD))[2:4]
    built = f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}"
    if built != version:
        raise SystemExit(f"launcher/dist is {built}, version.txt says {version}: rebuild dist first "
                         "(dotnet build -c Release -o dist in launcher/)")



def sha256_of(path, cache):
    st = path.stat()
    key = str(path)
    hit = cache.get(key)
    if hit and hit["size"] == st.st_size and hit["mtime"] == st.st_mtime:
        return hit["sha256"]
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    cache[key] = {"size": st.st_size, "mtime": st.st_mtime, "sha256": h.hexdigest()}
    return cache[key]["sha256"]


def exe_patch():
    spec = importlib.util.spec_from_file_location("bcp", REVIVAL / "distribution/Build-ClientPatch.py")
    bcp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bcp)
    exe = (GAME / "Propnight/Binaries/Win64/Propnight.exe").read_bytes()
    patches = []
    for name, rva, original, replacement in bcp.STEAM_NODE_PATCHES:
        patches.append({"name": name, "offset": bcp.file_offset_for_rva(exe, rva), "original": original, "replacement": replacement})
    patched = bytearray(exe)
    for p in patches:
        cur = bytes(patched[p["offset"]:p["offset"] + len(p["original"]) // 2]).hex()
        if cur not in (p["original"], p["replacement"]):
            raise SystemExit(f"unexpected bytes for {p['name']} in the reference exe")
        patched[p["offset"]:p["offset"] + len(p["replacement"]) // 2] = bytes.fromhex(p["replacement"])
    return {
        "path": "Propnight/Binaries/Win64/Propnight.exe",
        "originalSha256": bcp.GAME_EXE_ORIGINAL_SHA256,
        "acceptedSha256": [bcp.GAME_EXE_ORIGINAL_SHA256, bcp.GAME_EXE_ACHIEVEMENT_ONLY_SHA256, *bcp.GAME_EXE_PREVIOUS_PATCHED_SHA256],
        "patchedSha256": hashlib.sha256(patched).hexdigest(),
        "patches": patches,
    }


def sign(data):
    """ECDSA P-256 / SHA-256, raw r||s (64 bytes): the format .NET Framework's ECDsaCng verifies."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    key = serialization.load_pem_private_key((HERE / ".signing-key.pem").read_bytes(), None)
    r, s = utils.decode_dss_signature(key.sign(data, ec.ECDSA(hashes.SHA256())))
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


PATCH_NOTES = HERE / "patch-notes.json"


def patch_notes(keep=8):
    """Player-facing notes shown on the launcher home page, newest first (release/patch-notes.json).
    Each entry: version, title, date, launcher (optional), image (optional: a banner shown above the notes, a file of
    site/img/notes/ given as its address on the site, published by deploy_site.py), items [{kind: fix|new|change|next,
    text}]. Only what is done,
    plus the plans announced with it (next: "What's next", shown last; launcher >= 1.18.7, older ones list it with the
    changes); the state of the bugs being tested lives in the admin's Bugs page, not here."""
    # the notes are written in the admin (admin › Patch notes) since 2026-10-26: the ones published to everyone, from the
    # server (launchers before 1.36 read them from the manifest); the file only when the server cannot be reached
    notes = None
    try:
        import urllib.request
        with urllib.request.urlopen("https://api.propnightrevival.online/revival/patchnotes/public", timeout=20) as r:
            notes = json.load(r).get("notes") or None
        if notes:
            print(f"patch notes: {len(notes)} from the server (admin › Patch notes)")
    except Exception as e:
        print(f"patch notes: server not reached ({e}), release/patch-notes.json used")
    if notes is None:
        if not PATCH_NOTES.is_file():
            return []
        notes = json.loads(PATCH_NOTES.read_text(encoding="utf-8"))
    for n in notes:
        # the images between the lines (admin › Patch notes) are for launcher 1.36.1+, which reads the notes from the server:
        # the manifest's notes (older launchers) keep the lines only
        n["items"] = [it for it in n.get("items") or [] if it.get("text")]
        if not n.get("version") or not n.get("items"):
            raise SystemExit(f"patch-notes.json: entry without version or items: {n}")
        if n.get("image"):
            # a banner sent in the admin (kept by the server), or a picture of the site's img/notes
            from_admin = re.fullmatch(r"https://api\.propnightrevival\.online/revival/suggestion-img/[0-9a-f]{24}\.(?:png|jpg|webp|gif)", n["image"])
            m = re.fullmatch(r"https://propnightrevival\.online/img/notes/([\w.-]+\.(?:jpg|png|webp))", n["image"])
            if not from_admin and (not m or not (REVIVAL / "site/img/notes" / m.group(1)).is_file()):
                raise SystemExit(f"patch-notes.json: image of {n['version']} must be https://propnightrevival.online/img/notes/<file> "
                                 f"with the file in site/img/notes (deploy_site.py publishes it): {n['image']}")
        for it in n["items"]:
            if it.get("kind") not in ("fix", "new", "change", "next", "info") or not it.get("text"):
                raise SystemExit(f"patch-notes.json: bad item in {n['version']}: {it}")
    return notes[:keep]


# --hold PATH...: files of the reference install that are not ready (2026-10-28: House 2022 in the maps paks) keep the
# public release's version: their entry is copied from the public manifest, nothing of them is uploaded
HELD = set()
# The DLC packs' shared files in common paks (tools/kismet/dedup_dlc.py, 2026-11-29): its paks (modpak/dedup/paks: the
# packs' paks rebuilt without them, the RevivalDLCShared_<packs>_9_P paks) and their recipes (the launcher rebuilds them from the
# paks on the disk, nothing downloaded) go to the test channels only while DEDUP_TEST; the public release keeps the
# reference install's paks until the user's go (then the new paks go into the reference install and this is dropped).
DEDUP = REVIVAL / "modpak/dedup"
DEDUP_TEST = True   # launcher 2.0.44 (Updater.Assemble) on the test channels since 2026-11-29
SOURCE = {}   # manifest path -> the file published, when it is not the reference install's


# diagnostic channel (2026-12-12, a test): a changed pak with a recipe is not uploaded whole, only its recipe and delta;
# its sources are files on R2, kept there by the manifest ("keep"); the launcher (2.0.57+) downloads a missing one
REBUILD_ONLY = False
_R2_SHAS = None


def r2_shas():
    """the SHA-256 of every file on R2 (read once per run)"""
    global _R2_SHAS
    if _R2_SHAS is None:
        import boto3
        cfg = r2_config()
        s3 = boto3.client("s3", endpoint_url=cfg["endpoint"], aws_access_key_id=cfg["accessKeyId"],
                          aws_secret_access_key=cfg["secretAccessKey"], region_name="auto")
        out, token = set(), None
        while True:
            r = s3.list_objects_v2(Bucket=cfg["bucket"], Prefix="files/", **({"ContinuationToken": token} if token else {}))
            out |= {o["Key"][len("files/"):] for o in r.get("Contents", [])}
            if not r.get("IsTruncated"):
                break
            token = r["NextContinuationToken"]
        _R2_SHAS = out
    return _R2_SHAS


LIVE = None   # read once per run: --diag publishes the map channel after the diagnostic one


PUBLIC_PAKS = None   # the sha256 of the public manifest's paks (live_manifests)


PUBLIC_FILES = None   # {path: sha256} of the public release (live_manifests)


def live_manifests():
    """The manifests players were on when this run started (public, test, diagnostic); a channel not reachable is left
    out. Read once: read again for the map channel, the diagnostic manifest just published counted the new paks as on the
    players' disks, its recipes had no delta and every rebuild was a full download instead (2026-12-10 to 12-12)."""
    global LIVE
    if LIVE is not None:
        return LIVE
    import urllib.request
    out = []
    for folder in ("", f"beta-{beta_code()}/", f"beta-{beta_code(DIAG_CODE, 'diag-')}/") + ((f"beta-{beta_code(MAPS_CODE, 'diag-maps-')}/",) if MAPS_CODE.exists() else ()):
        try:
            req = urllib.request.Request(BASE_URL + folder + "manifest.json", headers={"User-Agent": "PropnightRevival-release"})
            with urllib.request.urlopen(req, timeout=20) as r:
                out.append(json.loads(r.read()))
            if not folder:
                global PUBLIC_PAKS, PUBLIC_FILES
                PUBLIC_FILES = {e["path"]: e["sha256"] for e in out[-1]["files"]}
                PUBLIC_PAKS = {e["sha256"] for e in out[-1]["files"] if e["path"].endswith(".pak")}
        except Exception as e:
            print(f"(recipes: {folder or 'public'} manifest not read: {e})")
    LIVE = out
    return out


BIG_PAK = 200 * 1000 * 1000
BIG_OK = set()   # --big-pak: the names the user agreed to


def check_big_paks(entries):
    """Stops when a big pak is not the public release's: every player would rebuild or download GBs (2026-12-19, the user:
    \"at least the 15th time\"). The changed files go in a small pak above it (FROZEN, or a _N_P fix pak)."""
    live_manifests()
    if PUBLIC_FILES is None:
        raise SystemExit("big paks: the public manifest was not read, nothing to compare with: run again")
    bad = [e for e in entries if e["path"].endswith(".pak") and e["size"] >= BIG_PAK and PUBLIC_FILES.get(e["path"]) != e["sha256"]
           and Path(e["path"]).name not in BIG_OK
           and (e["path"] in PUBLIC_FILES or "RevivalMap_" not in e["path"])]   # (a community map not public yet: new for all)
    if bad:
        raise SystemExit("big paks: STOPPED, not the public release's:\n" + "\n".join(
            f"  {Path(e['path']).name} ({e['size'] / 1e6:.0f} MB)" for e in bad) +
            "\nPut the changed files in a small pak (docs/PAKS.md, Frozen big paks). Only with the user's yes: --big-pak NAME")


def rebuild_recipes(entries, cache):
    """Every pak gets its index (release/pakdelta.py) and, when it can reuse what players already have (any pak of a live
    manifest), a recipe: the launcher (2.0.48+) rebuilds it from the paks on the disk and downloads only the changes."""
    import pakdelta
    live = list(dict.fromkeys((e["path"], e["sha256"], e["size"]) for m in live_manifests() for e in m["files"]
                              if e["path"].endswith(".pak")))
    # the shared DLC paks' first names (RevivalSharedC21C22KM_9_P..., renamed 2026-11-29): the same bytes as the readable
    # ones, still on the disks of testers who have not updated since: a source for them too
    old = DEDUP / "old_shared_names.json"
    if old.exists():
        plan = json.loads((DEDUP / "plan.json").read_text(encoding="utf-8"))
        short = {"classic-2021": "C21", "classic-2022": "C22", "classic-2023": "C23", "reborn-beta": "RB", "keymaster": "KM"}
        order = ["classic-2021", "classic-2022", "classic-2023", "reborn-beta", "keymaster"]
        by_path = {e["path"]: e for e in entries}
        for key, sh in plan["shared"].items():
            e = by_path.get(f"Propnight/Content/Paks/Propnight-WindowsNoEditor_Revival{key}_P.pak")
            if e:
                name = "Shared" + "".join(short[p] for p in order if p in sh["packs"]) + "_9"
                live.append((f"Propnight/Content/Paks/Propnight-WindowsNoEditor_Revival{name}_P.pak", e["sha256"], e["size"]))
    for e in entries:
        if not e["path"].endswith(".pak") or e["path"] in HELD:
            continue
        src = SOURCE.get(e["path"], GAME / e["path"])
        # never the pak itself (published on another channel first: nobody updating has it)
        sources = [x for x in live if x[1] != e["sha256"]]
        # only files the launcher can download when the player does not have them (a pak whole on R2 has its delta for that:
        # every source counts, or the testers downloaded 5 GB of a pak they had under another sha, 2026-12-19)
        if REBUILD_ONLY and e["sha256"] not in r2_shas():
            sources = [x for x in sources if x[1] in r2_shas()]
        # a part in no public pak also goes in the delta: a player back from the public channel has only those (bug 406:
        # 10 MB found only in the new CustomSchool and an old 4.1 GB pak, the old pak downloaded whole)
        r = pakdelta.recipe(src, e["sha256"], sources, PUBLIC_PAKS if PUBLIC_PAKS is not None else {x["sha256"] for x in entries})
        if r is None:
            continue
        f, delta, size = r
        SOURCE["recipe:" + e["path"]] = f
        e["assemble"] = {"sha256": sha256_of(f, cache), "size": f.stat().st_size, "download": size}
        if delta:
            SOURCE["delta:" + e["path"]] = delta
            e["assemble"]["delta"] = json.loads(f.read_text(encoding="utf-8"))["delta"]
        if REBUILD_ONLY and e["sha256"] not in r2_shas():
            rec = json.loads(f.read_text(encoding="utf-8"))
            used = {a[0] for _, alts in rec["entries"] for a in alts if a[0] >= 0}
            e["rebuildOnly"] = True
            e["assemble"]["keep"] = sorted({rec["sources"][i]["sha256"] for i in used})
            print(f"rebuild only: {Path(e['path']).name} ({e['size'] / 1e6:.0f} MB not uploaded; "
                  f"{len(e['assemble']['keep'])} source(s) kept on R2)")


def recipe_sources(entries):
    """The paks this release's recipes rebuild from: never in its "removed" list (a launcher would delete them before
    the rebuild and download instead, 2026-11-29); a later release removes them once no recipe needs them."""
    out = set()
    for e in entries:
        f = SOURCE.get("recipe:" + e["path"])
        if f:
            out |= {s["path"] for s in json.loads(Path(f).read_text(encoding="utf-8"))["sources"]}
    return out


def dedup(entries, cache):
    """Test channels: the shared paks added (before the packs' paks: a rebuild reads the old ones), the packs' rebuilt
    paks in place of theirs, each with its recipe."""
    plan_file = DEDUP / "plan.json"
    if not plan_file.exists():
        return entries
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    paks = DEDUP / "paks"
    first = next(i for i, e in enumerate(entries) if e["path"] in DLC_FILES)
    shared = []
    for key, s in plan["shared"].items():
        rel = f"Propnight/Content/Paks/Propnight-WindowsNoEditor_Revival{key}_P.pak"
        shared.append({"path": rel, "dlc": s["packs"][0], "dlcAny": s["packs"]})
    entries = entries[:first] + shared + entries[first:]
    out = []
    for e in entries:
        name = e["path"].rsplit("/", 1)[1]
        if (paks / name).is_file():
            SOURCE[e["path"]] = paks / name
            e.update(size=(paks / name).stat().st_size, sha256=sha256_of(paks / name, cache), large=False)
        elif "sha256" not in e:
            raise SystemExit(f"dedup: {name} not built (tools/kismet/dedup_dlc.py build)")
        out.append(e)
    # a pack's pak left with no file of its own: not listed, taken off (its files are all in the shared paks)
    empty = [f"Propnight/Content/Paks/Propnight-WindowsNoEditor_Revival{k}_P.pak" for k, v in plan["packs"].items() if v["empty"]]
    EXTRA_REMOVED.extend(empty)
    # the shared paks' first names (RevivalSharedC21C22KM_9_P..., beta 2026.11.29 only): taken off (the same content is in
    # the readable ones, rebuilt from them)
    old = DEDUP / "old_shared_names.json"
    if old.exists():
        EXTRA_REMOVED.extend(f"Propnight/Content/Paks/{n}" for n in json.loads(old.read_text(encoding="utf-8")))
    return [e for e in out if e["path"] not in empty]
# Pak layout by role (2026-12-07, the user: "two paks must not change the same thing"; test channels first, rollback:
# LAYOUT_TEST = False and publish again). Built at publish time from the built paks (their own tools unchanged):
#   RevivalCore_P        = Menu + Online + BotsNav (every player; no shared path)
#   RevivalGameplay_2_P  = Fixes + Balance: every Blueprint we change, in one place (Balance's copy of a file both have
#                          wins; refused unless Balance was built on these very fixes: its from_fixes.json)
#   RevivalBreakables_30_P = the one PropsData (every pack's rows + the modkit's breakable props) and their meshes;
#                          the packs' PropsData copies are left out
#   each pack and its fix pak as one pak, at the fix pak's number (the fix's copy of a file wins)
# Checks, the run stops otherwise: a file in two parts of a group without a winner set; a file of a lower part that a pak
# outside the group, between that part and the group's number, has otherwise (its winner would change); each merged pak
# rebuilt from its parts byte for byte; Keymaster's PropSoundManager built on today's fixes.
LAYOUT_TEST = True
P_ = "Propnight/Content/Paks/Propnight-WindowsNoEditor_"
CORE_PAK = P_ + "RevivalCore_P.pak"
GAMEPLAY_PAK = P_ + "RevivalGameplay_2_P.pak"
BREAKABLES_PAK = P_ + "RevivalBreakables_30_P.pak"
# the layout's paks every player has, spelled out: the modkit's cook_map.py reads these names (tools/modkit_tools.py) to
# leave their files out of a map's pak
LAYOUT_EVERYONE = ["Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalCore_P.pak",
                   "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalGameplay_2_P.pak",
                   "Propnight/Content/Paks/Propnight-WindowsNoEditor_RevivalBreakables_30_P.pak"]
LAYOUT = [   # (target, parts low to high priority, a later part's copy wins)
    (CORE_PAK, [P_ + "RevivalMenu_P.pak", P_ + "RevivalOnline_P.pak", P_ + "RevivalMap_BotsNav_P.pak"], False),
    (GAMEPLAY_PAK, [P_ + "RevivalFixes_P.pak", P_ + "RevivalBalance_2_P.pak"], True),
    (P_ + "RevivalClassicCommonFix_16_P.pak", [P_ + "RevivalClassicCommon_10_P.pak", P_ + "RevivalClassicCommonFix_16_P.pak"], True),
    (P_ + "RevivalClassic2021Fix_14_P.pak", [P_ + "RevivalClassic2021_11_P.pak", P_ + "RevivalClassic2021Fix_14_P.pak"], True),
    (P_ + "RevivalClassic2022Fix_15_P.pak", [P_ + "RevivalClassic2022_12_P.pak", P_ + "RevivalClassic2022Fix_15_P.pak"], True),
    (P_ + "RevivalRebornBetaClassic_19_P.pak", [P_ + "RevivalRebornBeta_17_P.pak", P_ + "RevivalRebornBetaFix_18_P.pak",
                                                P_ + "RevivalRebornBetaClassic_19_P.pak"], True),
    (P_ + "RevivalKeymasterFix_27_P.pak", [P_ + "RevivalKeymaster_22_P.pak", P_ + "RevivalKeymasterClassic_23_P.pak",
                                           P_ + "RevivalKeymasterHunter_24_P.pak", P_ + "RevivalKeymasterUI_25_P.pak",
                                           P_ + "RevivalKeymasterFix_27_P.pak"], True),
]
# Groups frozen at the pak the public release has (2026-12-19, the user: a few MB changed in a year's fix pak made every
# player rebuild 7.4 GB): that very pak is published again (modpak/frozen, its sha256 here), and every file of the group
# that changed since goes in a small pak above the packs (28 / 29: over Keymaster's 27, under the breakables' 30).
# A new base only when the update pak has grown big: copy the public pak to modpak/frozen and change its sha256.
FROZEN = {
    P_ + "RevivalClassic2021Fix_14_P.pak": ("96087e43eeb383b7b56230858764f4d76e9429c30cbbfd950479608dccc6e0e0", P_ + "RevivalClassic2021Update_28_P.pak"),
    P_ + "RevivalClassic2022Fix_15_P.pak": ("8137b0c9482ba30439d5d95575a5e5f1c351663968f7a4153cdc306ab13d068c", P_ + "RevivalClassic2022Update_29_P.pak"),
}
PROPS_DATA = "propnight/content/blueprints/propdata/propsdata"
# Keymaster's fix pak's own PropSoundManager (keymaster_dlc.py prop_music_host, 4v4 music) starts from the fixes pak's:
# the fixes pak's copy it was built on (unchanged since 2026-10-31). Another one: rebuild keymaster_dlc.py ui-stage.
KM_PROP_SOUND = ("Propnight/Content/Characters/Blueprints/Survivor/Shoot/PropSoundManager",
                 {"uasset": "57d41b640cfc8687923c70ac775034d6c36ff1e2cb0c0f6fcd317300a4ad3843",
                  "uexp": "ec5697a1ce75f689e189f11ae4286a9e980212b695ab2671b8c65e3073c4494c"})
MERGED = REVIVAL / "modpak/merged"
FROZEN_DIR = REVIVAL / "modpak/frozen"
KIT_BREAKABLES = Path(os.environ.get("PN_KIT_PATH", r"C:/Unreal Engine/Projects/PropnightModkit")) / "ImportCache"


def pak_order(name):
    m = re.search(r"_(\d+)_P\.pak$", name)
    return int(m.group(1)) if m else (0 if name.endswith("_P.pak") else -1)


def layout(entries, cache):
    import hashlib
    import shutil
    import subprocess
    import sys as _sys
    _sys.path.insert(0, str(REVIVAL / "tools"))
    from paks_key import KEY
    repak = str(REVIVAL / "tools/repak-v0.2.3/repak.exe")
    work = Path("B:/pnd/layout")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    def source(path):
        src = Path(SOURCE.get(path, GAME / path))
        return GAME / path if {MERGED, FROZEN_DIR} & set(src.parents) else src   # (a second manifest of the run: the part as built)

    def unpack(pak, into):
        subprocess.run([repak, "-a", KEY, "unpack", "-q", "-o", str(into), str(pak)], check=True, capture_output=True)
        return {f.relative_to(into).as_posix().lower(): f for f in into.rglob("*") if f.is_file()}

    def sha(f):
        return hashlib.sha256(Path(f).read_bytes()).hexdigest()

    # the merges' reads and hashes on 12 threads (hashlib and repak run outside the GIL)
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(12)

    def shas(files):
        files = list(files)
        return dict(zip(files, pool.map(sha, files)))

    # every pak of the manifest: its files (for the winners' check)
    paks = {e["path"]: source(e["path"]) for e in entries if e["path"].endswith(".pak")}
    names = {p: {x.lower(): x for x in subprocess.run([repak, "-a", KEY, "list", str(s)], capture_output=True, text=True,
                                                       encoding="utf-8", errors="replace").stdout.split()} for p, s in paks.items()}
    listed = {p: list(n) for p, n in names.items()}
    owners = {}
    for p, files in listed.items():
        for f in files:
            owners.setdefault(f, []).append(p)

    # a merged pak is made again only when something it depends on changed (2026-12-07: every publish rebuilt and
    # re-read the 12 GB of packs, 40 minutes, for a 4 MB change): its key, beside it, names its inputs
    def key_of(*items):
        return hashlib.sha256(json.dumps(items, sort_keys=True, default=str).encode()).hexdigest()

    def kept(out, key):
        k = out.with_suffix(".key")
        return out.is_file() and k.is_file() and k.read_text(encoding="utf-8") == key

    def remember(out, key):
        out.with_suffix(".key").write_text(key, encoding="utf-8")

    # repak's pak of the same files is not the same bytes from one run to the next (2026-12-08: the 718 MB classic pak
    # uploaded again at each publish): a pak made again with the very files of the last build keeps the last build's pak
    def keep_same(new, out, want):
        files = out.with_suffix(".files")
        digest = key_of(sorted(want.items()))
        same = out.is_file() and files.is_file() and files.read_text(encoding="utf-8") == digest
        if same:
            new.unlink()
        else:
            new.replace(out)
            files.write_text(digest, encoding="utf-8")
        return same

    def content(pak, f):
        # (repak's paths are case-sensitive: the file's own spelling in that pak)
        r = subprocess.run([repak, "-a", KEY, "get", str(paks[pak]), names[pak][f]], capture_output=True)
        if r.returncode:
            raise SystemExit(f"layout: {f} not read from {Path(pak).name}")
        return hashlib.sha256(r.stdout).hexdigest()

    # the breakables pak: the modkit's cook (its meshes) with PropsData made again from the reference's packs + its rows
    kit_pak, kit_rows = KIT_BREAKABLES / "paks" / Path(BREAKABLES_PAK).name, KIT_BREAKABLES / "breakables.json"
    if not (kit_pak.is_file() and kit_rows.is_file()):
        raise SystemExit(f"layout: no breakable props from the modkit ({kit_pak}): cook them (Breakable page)")
    MERGED.mkdir(parents=True, exist_ok=True)
    out = MERGED / Path(BREAKABLES_PAK).name
    tools = [REVIVAL / "tools/kismet/community_breakage.py", REVIVAL / "tools/kismet/pkgheader.py"]
    in_dir = sorted((f.name, f.stat().st_size, f.stat().st_mtime) for f in (GAME / "Propnight/Content/Paks").glob("*.pak")
                    if f.name.lower() != Path(BREAKABLES_PAK).name.lower())
    key = key_of("breakables-1", sha256_of(kit_pak, cache), sha256_of(kit_rows, cache), [sha256_of(t, cache) for t in tools], in_dir)
    if kept(out, key):
        print(f"layout: {out.name}: unchanged since its last build")
    else:
        bstage = work / "RevivalBreakables_30_P"
        unpack(kit_pak, bstage)
        r = subprocess.run([_sys.executable, str(REVIVAL / "tools/kismet/community_breakage.py"), "table", str(GAME / "Propnight/Content/Paks"),
                            str(kit_rows), str(bstage)], capture_output=True, text=True, encoding="utf-8", errors="replace")
        print(r.stdout.strip())
        if r.returncode:
            raise SystemExit("layout: breakables' PropsData: " + r.stderr.strip()[-400:])
        bfiles = {f.relative_to(bstage).as_posix().lower(): sha(f) for f in bstage.rglob("*") if f.is_file()}
        subprocess.run([repak, "pack", "--version", "V11", "--compression", "Zlib", "--mount-point", "../../../", "-q", str(bstage)], check=True)
        shutil.rmtree(bstage)
        if keep_same(bstage.with_suffix(".pak"), out, bfiles):
            print(f"layout: {out.name}: same files as the last build: its pak kept")
        remember(out, key)
    SOURCE[BREAKABLES_PAK] = out
    first_pack = next((i for i, e in enumerate(entries) if e["path"] in DLC_FILES), len(entries))
    entries.insert(first_pack, {"path": BREAKABLES_PAK, "size": out.stat().st_size, "sha256": sha256_of(out, cache), "large": False})
    print(f"layout: {out.name}: {out.stat().st_size // 1024} KB (every player)")

    # Balance built on these fixes; Keymaster's PropSoundManager on today's fixes
    fixes_src = paks[P_ + "RevivalFixes_P.pak"]
    bal_pak = REVIVAL / "modpak/Propnight-WindowsNoEditor_RevivalBalance_2_P.pak"
    from_fixes = bal_pak.with_suffix(".from_fixes.json")
    if not from_fixes.is_file() or sha(bal_pak) != sha(paks[P_ + "RevivalBalance_2_P.pak"]):
        raise SystemExit("layout: the published balance pak is not modpak's last build (or no from_fixes.json): build_balance_pak.py, copy it")
    built_on = {k.lower(): v for k, v in json.loads(from_fixes.read_text(encoding="utf-8")).items()}
    for f in set(listed[P_ + "RevivalFixes_P.pak"]) & set(listed[P_ + "RevivalBalance_2_P.pak"]):
        if built_on.get(f) != content(P_ + "RevivalFixes_P.pak", f):
            raise SystemExit(f"layout: the balance pak's {f} was not built on the published fixes pak: rebuild build_balance_pak.py")
    for ext, want in KM_PROP_SOUND[1].items():
        f = f"{KM_PROP_SOUND[0]}.{ext}".lower()
        if content(P_ + "RevivalFixes_P.pak", f) != want:
            raise SystemExit("layout: the fixes pak's PropSoundManager changed: rebuild keymaster_dlc.py ui-stage (its copy starts from it)")

    # a pack's big base pak (never changed: its fixes go to its fix pak) unpacked once, kept by its sha256 with its
    # files' hashes (2026-12-15: its unpack was 81 s of each merge, on one core)
    CACHE = Path("B:/pnd/layout-cache")

    def unpacked(part):
        if paks[part].stat().st_size < 1 << 30:
            return None
        key = sha256_of(paks[part], cache)
        d = CACHE / Path(part).stem / key
        done = d.with_suffix(".json")
        if not done.is_file():
            for old in d.parent.glob("*"):   # an older copy of this pak
                shutil.rmtree(old) if old.is_dir() else old.unlink()
            d.parent.mkdir(parents=True, exist_ok=True)
            files = unpack(paks[part], d)
            hashed = shas(files.values())
            done.write_text(json.dumps({rel: hashed[f] for rel, f in files.items()}), encoding="utf-8")
        hashes = json.loads(done.read_text(encoding="utf-8"))
        files = {rel: d / rel for rel in hashes}
        return files, {files[rel]: h for rel, h in hashes.items()}

    def frozen_hashes(target):
        """(the frozen pak, {its files: sha256}), the hashes kept beside the cache"""
        want, _ = FROZEN[target]
        pak = FROZEN_DIR / Path(target).name
        if not pak.is_file() or sha256_of(pak, cache) != want:
            raise SystemExit(f"layout: {pak} is not the frozen pak (download it from the public release: files/{want})")
        done = CACHE / "frozen" / f"{want}.json"
        if not done.is_file():
            into = work / "_frozen"
            files = unpack(pak, into)
            hashed = shas(files.values())
            done.parent.mkdir(parents=True, exist_ok=True)
            done.write_text(json.dumps({rel: hashed[f] for rel, f in files.items()}), encoding="utf-8")
            shutil.rmtree(into)
        return pak, json.loads(done.read_text(encoding="utf-8"))

    def merge(target, parts, override, top, out):
        """the parts as one pak at out, each file checked: in one part only unless override, its winner unchanged
        (a frozen group: only the files that are not the frozen pak's)"""
        stage = work / Path(target).stem
        stage.mkdir(parents=True)
        want = {}
        for part in parts:   # low to high: a later part's copy replaces an earlier one's when override
            one = work / "_one"
            if one.exists():
                shutil.rmtree(one)
            cached = unpacked(part)
            files = {rel: f for rel, f in (cached[0] if cached else unpack(paks[part], one)).items()
                     # the packs' PropsData: the breakables pak's (every pack's rows) replaces them
                     if not (rel.rsplit(".", 1)[0] == PROPS_DATA and part != P_ + "RevivalFixes_P.pak" and target != GAMEPLAY_PAK)}
            hashed = cached[1] if cached else shas(files.values())
            # a pak outside the group between this part and the group's number, with another copy: its winner changes
            low = pak_order(Path(part).name)
            checks = [(other, rel) for rel in files for other in owners.get(rel, [])
                      if other not in parts and other != BREAKABLES_PAK and low < pak_order(Path(other).name) <= top]
            for (other, rel), h in zip(checks, pool.map(lambda c: content(*c), checks)):
                if h != hashed[files[rel]]:
                    raise SystemExit(f"layout: {rel}: {Path(other).name} has another copy between {Path(part).name} and {Path(target).name}")
            for rel, f in files.items():
                dst = stage / rel
                if dst.exists() and not override:
                    raise SystemExit(f"layout: {rel} is in two parts of {Path(target).name}")
                dst.parent.mkdir(parents=True, exist_ok=True)
                want[rel] = hashed[f]
                if dst.exists():
                    dst.unlink()
                if cached:
                    os.link(f, dst)   # (the cache stays whole)
                else:
                    f.replace(dst)
            shutil.rmtree(one, ignore_errors=True)
        if target in FROZEN:
            _, base = frozen_hashes(target)
            lost = [rel for rel in base if rel not in want]
            if lost:
                raise SystemExit(f"layout: {Path(target).name}: {len(lost)} file(s) of the frozen pak are no longer in the group "
                                 f"(an update pak cannot take them off): {', '.join(lost[:5])}")
            for rel in [rel for rel, h in want.items() if base.get(rel) == h]:
                (stage / rel).unlink()
                del want[rel]
            if not want:
                raise SystemExit(f"layout: {Path(target).name}: nothing changed since the frozen pak: take it out of FROZEN's update")
            high = pak_order(out.name)
            checks = [(o, rel) for rel in want for o in owners.get(rel, []) if o not in parts and top < pak_order(Path(o).name) <= high]
            for (o, rel), h in zip(checks, pool.map(lambda c: content(*c), checks)):
                if h != want[rel]:
                    raise SystemExit(f"layout: {rel}: {out.name} would hide {Path(o).name}'s copy")
        subprocess.run([repak, "pack", "--version", "V11", "--compression", "Zlib", "--mount-point", "../../../", "-q", str(stage)], check=True)
        shutil.rmtree(stage)
        back = work / "_check"
        got_files = unpack(stage.with_suffix(".pak"), back)
        got_shas = shas(got_files.values())
        got = {k: got_shas[v] for k, v in got_files.items()}
        shutil.rmtree(back)
        if got != want:
            raise SystemExit(f"layout: {out.name} differs from its parts")
        same = keep_same(stage.with_suffix(".pak"), out, want)
        print(f"layout: {out.name} = {' + '.join(Path(p).stem.replace('Propnight-WindowsNoEditor_', '') for p in parts)}: {len(want)} files, checked"
              + (" (same files as the last build: its pak kept)" if same else ""))

    for target, parts, override in LAYOUT:
        found = [e for e in entries if e["path"] in parts]
        if len(found) != len(parts):
            raise SystemExit(f"layout: {Path(target).name}: not every part is published")
        top = pak_order(Path(target).name)
        frozen = FROZEN.get(target)
        out = MERGED / Path(frozen[1] if frozen else target).name
        # its parts, and the other paks holding one of their files (the winners' check looks at them)
        # (only those between the lowest part and the group's number: a map pak below a pack shares its files without
        # changing its winners; counting it, each map cook made the classic pack again, 2026-12-08)
        low = min(pak_order(Path(p).name) for p in parts)
        near = sorted(o for o in {o for part in parts for f in listed[part] for o in owners[f]} - {BREAKABLES_PAK}
                      if o in parts or low < pak_order(Path(o).name) <= (pak_order(out.name) if frozen else top))
        key = key_of("layout-1", target, parts, override, PROPS_DATA, {o: sha256_of(paks[o], cache) for o in near}, *(frozen or ()))
        if kept(out, key):
            print(f"layout: {out.name}: unchanged since its last build (its parts and the other paks the same)")
        else:
            merge(target, parts, override, top, out)
            remember(out, key)
        at = min(entries.index(e) for e in found)
        entry = dict(next(e for e in found if e["path"] == target) if any(e["path"] == target for e in found) else found[-1])
        entry.update(path=target, size=out.stat().st_size, sha256=sha256_of(out, cache), large=False)
        entry.pop("assemble", None)
        SOURCE[target] = out
        new = [entry]
        if frozen:
            base = frozen_hashes(target)[0]
            SOURCE[target], SOURCE[frozen[1]] = base, out
            new.append(dict(entry, path=frozen[1]))
            entry.update(size=base.stat().st_size, sha256=frozen[0])
            print(f"layout: {base.name}: the public release's own pak; its changes in {out.name} ({out.stat().st_size / 1e6:.1f} MB)")
        rest = [e for e in entries if e["path"] not in parts]
        at = min(at, len(rest))
        rest[at:at] = new
        entries = rest
        EXTRA_REMOVED.extend(p for p in parts if p != target)
    pool.shutdown()
    shutil.rmtree(work, ignore_errors=True)
    return entries



# --pre-public (2026-11-15): the public manifest, built as a public release would be, published to the beta channel
# to try the next public update first; files its players may have that it leaves out (held files not public yet, the
# test channels' own files) are added to its "removed" list, so the launcher takes them off as the public would not have them
EXTRA_REMOVED = []


def public_manifest():
    import urllib.request
    req = urllib.request.Request(BASE_URL + "manifest.json", headers={"User-Agent": "PropnightRevival-release"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def public_entries():
    return {e["path"]: e for e in public_manifest()["files"]}


def maps_test_files():
    """The map paks under test (MAPS_TEST/*.pak): {manifest path: file}."""
    return {f"Propnight/Content/Paks/{p.name}": p for p in sorted(MAPS_TEST.glob("*.pak"))} if MAPS_TEST.is_dir() else {}


def build(test=False, maps=False):
    """test: a test channel's manifest (--beta / --diag), with the admin menu; the public one never has it.
    maps: the map test channel's (test + MAPS_TEST's paks, in place of the reference install's file of the same name)."""
    extra = maps_test_files() if maps else {}
    SOURCE.update(extra)
    # the Reborn Beta maps' pak has its own map list (the game reads the last pak's): it must still be the classic one +
    # its rows, or the classic maps' list changes would be hidden from its players
    sys.path.insert(0, str(REVIVAL / "tools/kismet"))
    import reborn_beta
    if not reborn_beta.check():
        raise SystemExit("the Reborn Beta maps' map list is out of step with the classic one (tools/kismet/reborn_beta.py)")
    cache_path = HERE / "out/.hash-cache.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    entries = []
    files = FILES + BOT_FILES + (TEST_ONLY_FILES if test else [])
    files += [rel for rel in extra if rel not in files]
    if not test:   # the test channels' packs: neither listed nor shipped
        files = [f for f in files if not test_only_pack_file(f)]
    for rel, large in [(f, False) for f in files] + [(f, True) for f in LARGE_FILES]:
        path = SOURCE.get(rel, GAME / rel) if rel in extra else GAME / rel
        if not path.is_file():
            raise SystemExit(f"missing in the reference install: {rel}")
        entry = {"path": rel, "size": path.stat().st_size, "sha256": sha256_of(path, cache), "large": large}
        if rel in DLC_FILES:
            packs = DLC_FILES[rel]
            if isinstance(packs, list):
                entry["dlc"], entry["dlcAny"] = packs[0], packs
            else:
                entry["dlc"] = packs
        entries.append(entry)
    if HELD - {"launcher"}:
        public = public_entries()
        missing = HELD - {e["path"] for e in entries} - {"launcher"}
        if missing:
            raise SystemExit(f"--hold: not a published file: {', '.join(sorted(missing))}")
        # a held file the public release does not have yet (2026-11-05: replay.lua, new on the test channels) stays out
        # of a public manifest; on a test channel it must be public (its entry is the public one)
        new = [e["path"] for e in entries if e["path"] in HELD and e["path"] not in public]
        if new and test:
            raise SystemExit(f"--hold: not in the public release: {', '.join(new)}")
        for path in new:
            print(f"--hold: {path} is not public yet: left out")
        EXTRA_REMOVED.extend(new)
        entries = [e for e in entries if e["path"] not in new]
        for entry in entries:
            if entry["path"] in HELD:
                entry.update(size=public[entry["path"]]["size"], sha256=public[entry["path"]]["sha256"])
    if DEDUP_TEST:   # every channel since the Winter Update (2026-12-14)
        entries = dedup(entries, cache)
    if LAYOUT_TEST:   # every channel since the Winter Update (2026-12-14)
        entries = layout(entries, cache)
    check_big_paks(entries)
    rebuild_recipes(entries, cache)
    dlc = []
    for pack in DLC:
        if not test and pack["id"] in TEST_ONLY_PACKS:
            continue
        pack = json.loads(json.dumps(pack))
        pack["size"] = sum(e["size"] for e in entries if pack["id"] in (e.get("dlcAny") or [e.get("dlc")]))
        pack["maps"] = [m for m in pack["maps"] if test or not m.pop("testOnly", False)]
        for m in pack["maps"]:
            m.pop("testOnly", None)
            if "image" not in m:   # (a community map's picture comes from the server)
                continue
            img = DLC_IMAGES / m["image"]
            m["image"] = {"sha256": sha256_of(img, cache), "size": img.stat().st_size}
        dlc.append(pack)
    manifest = {
        "version": datetime.now(timezone.utc).strftime("%Y.%m.%d-%H%M"),
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "filesUrl": r2_config()["publicUrl"].rstrip("/") + "/files/",
        "files": entries,
        "exePatch": exe_patch(),
        "modsEnabled": ["PropnightLoginBypasser", "PropnightLocalMap", "RevivalSpawns"] + (TEST_ONLY_MODS if test else []),
        # public release: the only Lua mods a launcher (1.40.4+) lets UE4SS load: ours, whose files the launcher checks
        # (bugs 137 / 149: an old community pack loaded next to ours). Not UE4SS's stock ConsoleEnablerMod /
        # ConsoleCommandsMod / Keybinds: unused by our mod, their scripts not checked (a script put there would load),
        # and the console commands change game values. The test channels keep any mod.
        "modsAllowed": ["PropnightLoginBypasser", "PropnightLocalMap", "RevivalSpawns"],
        "gameDlls": {name: sorted({sha256_of(GAME / "Propnight/Binaries/Win64" / name, cache)} |
                                  ({GAME_DLLS_OLDER_BUILD[name]} if name in GAME_DLLS_OLDER_BUILD else set()))
                     for name in GAME_DLLS},
        # (test channels: the UE kit's custom maps, installed by hand for a test, kept: the launcher turned FarmSmallDay
        # off at PLAY, 2026-11-11)
        "paksAllowed": GAME_PAKS + (CUSTOM_MAP_PAKS if test else []) + [Path(rel).name for rel in extra],
        "dlc": dlc,
        # (+ the copies the launcher turned off at PLAY, "<pak>.off-by-revival": a pak kept as a recipe source is left on the
        # disk by the update, then renamed at PLAY as no longer in the release; without this it stayed forever, 2026-12-07:
        # ~11 GB with the packs' old paks)
        "removed": [p for p in REMOVED_FILES + [p for p in EXTRA_REMOVED if p not in REMOVED_FILES] if p not in recipe_sources(entries)]
                   + [p + ".off-by-revival" for p in dict.fromkeys(REMOVED_FILES + EXTRA_REMOVED) if p.endswith(".pak")],
        "notes": patch_notes(),
    }
    if LAUNCHER.is_file():
        # version.txt is what the launchers compare: it must be the csproj's (2026-10-27: 1.40.3 built, 1.40.2 announced,
        # nobody was offered the update)
        csproj = re.search(r"<Version>([^<]+)</Version>", (REVIVAL / "launcher/PropnightRevival.csproj").read_text(encoding="utf-8"))
        if csproj and csproj.group(1).strip() != LAUNCHER_VERSION_FILE.read_text().strip():
            raise SystemExit(f"launcher/version.txt ({LAUNCHER_VERSION_FILE.read_text().strip()}) is not the csproj's version "
                             f"({csproj.group(1).strip()}): update it (and rebuild dist) first")
        check_launcher_built(LAUNCHER_VERSION_FILE.read_text().strip())
        manifest["launcher"] = {"version": LAUNCHER_VERSION_FILE.read_text().strip(), "size": LAUNCHER.stat().st_size,
                                "sha256": sha256_of(LAUNCHER, cache)}
    if "launcher" in HELD:   # --hold launcher: the public release's launcher stays (its file is on R2 already)
        manifest["launcher"] = public_manifest()["launcher"]
    cache_path.write_text(json.dumps(cache))
    if not test:
        leaked = [e["path"] for e in entries if any(m in e["path"] for m in TEST_ONLY_MODS) or e["path"] in TEST_ONLY_FILES]
        if leaked or set(TEST_ONLY_MODS) & set(manifest["modsEnabled"]):
            raise SystemExit(f"the admin menu must never reach the public release: {leaked or TEST_ONLY_MODS}")
        leaked = [e["path"] for e in entries if test_only_pack_file(e["path"])] + [p["id"] for p in dlc if p["id"] in TEST_ONLY_PACKS]
        if leaked:
            raise SystemExit(f"a test channels' pack must never reach the public release: {leaked}")
    data = json.dumps(manifest, indent=2).encode()
    (HERE / "out/manifest.json").write_bytes(data)
    (HERE / "out/manifest.sig").write_bytes(base64.b64encode(sign(data)))
    return manifest, data


def r2_config():
    cfg = json.loads(R2_CONFIG.read_text())
    missing = [k for k in ("endpoint", "bucket", "accessKeyId", "secretAccessKey", "publicUrl") if not cfg.get(k)]
    if missing:
        raise SystemExit(f"fill {', '.join(missing)} in {R2_CONFIG}")
    return cfg


# every file the manifests of this run name: prune() keeps them whatever the live manifests it reads say (2026-12-08:
# the diag's RevivalCore_P and RevivalGameplay_2_P were deleted at the end of a publish, likely a stale manifest read)
PUBLISHED = set()


def r2_client():
    import boto3
    cfg = r2_config()
    return boto3.client("s3", endpoint_url=cfg["endpoint"], aws_access_key_id=cfg["accessKeyId"],
                        aws_secret_access_key=cfg["secretAccessKey"], region_name="auto"), cfg


def upload(manifest, data, folder=""):
    s3, cfg = r2_client()
    sources = [(SOURCE.get(e["path"], GAME / e["path"]), e["sha256"], e["size"]) for e in manifest["files"]
               if e["path"] not in HELD and not e.get("rebuildOnly")]
    sources += [(SOURCE["recipe:" + e["path"]], e["assemble"]["sha256"], e["assemble"]["size"]) for e in manifest["files"] if "assemble" in e]
    sources += [(SOURCE["delta:" + e["path"]], e["assemble"]["delta"]["sha256"], e["assemble"]["delta"]["size"])
                for e in manifest["files"] if "delta" in e.get("assemble", {})]
    for pack in manifest["dlc"]:   # (by id: a public manifest leaves the test channels' packs out)
        src = next(p for p in DLC if p["id"] == pack["id"])
        for m, m_src in zip(pack["maps"], src["maps"]):
            if "image" not in m_src:
                continue
            sources.append((DLC_IMAGES / m_src["image"], m["image"]["sha256"], m["image"]["size"]))
    if "launcher" in manifest and "launcher" not in HELD:
        sources.append((LAUNCHER, manifest["launcher"]["sha256"], manifest["launcher"]["size"]))
    PUBLISHED.update(f"files/{sha}" for _, sha, _ in sources)
    PUBLISHED.update(f"files/{sha}" for e in manifest["files"] for sha in e.get("assemble", {}).get("keep", []))
    put_files(s3, cfg, sources)
    put_manifest(data, folder)


def put_files(s3, cfg, sources):
    """Each file to R2 (files/<sha256>), unless it is there already."""
    from boto3.s3.transfer import TransferConfig
    transfer = TransferConfig(multipart_threshold=64 << 20, multipart_chunksize=64 << 20, max_concurrency=4)
    for path, sha, size in sources:
        key = f"files/{sha}"
        try:
            if s3.head_object(Bucket=cfg["bucket"], Key=key)["ContentLength"] == size:
                continue
        except s3.exceptions.ClientError:
            pass
        print(f"upload {path.name} ({size / 1e6:.1f} MB)")
        start, last = time.time(), [0.0]

        def progress(n, done=[0]):
            done[0] += n
            if size > 50e6 and time.time() - last[0] > 15:
                last[0] = time.time()
                print(f"  {done[0] / 1e6:.0f} / {size / 1e6:.0f} MB ({done[0] / 1e6 / max(time.time() - start, 1):.1f} MB/s)")
        s3.upload_file(str(path), cfg["bucket"], key, Config=transfer, Callback=progress,
                       ExtraArgs={"ContentType": "application/octet-stream", "CacheControl": "public, max-age=31536000, immutable"})


def put_manifest(data, folder):
    # the manifest (small, signed) stays on the VPS and goes last, swapped atomically
    sys.path.insert(0, str(REVIVAL / "server/deploy"))
    import remote
    client, password = remote.connect()
    try:
        target = f"{REMOTE_DIR}/{folder}".rstrip("/")
        remote.run(client, f"mkdir -p {target} && chown -R {remote.target()[1]} {REMOTE_DIR}", password)
        sftp = client.open_sftp()
        for name, content in (("manifest.sig", (HERE / "out/manifest.sig").read_bytes()), ("manifest.json", data)):
            with sftp.open(f"{target}/{name}.new", "wb") as f:
                f.write(content)
        for name in ("manifest.sig", "manifest.json"):
            sftp.posix_rename(f"{target}/{name}.new", f"{target}/{name}")
        sftp.close()
    finally:
        client.close()


def quick(paths, folder):
    """--files PATH...: that channel's live manifest with only these files of the reference install changed (a Lua, a
    picture), sent alone: no pack read, merged or uploaded again (2026-12-13: one Lua took 20 minutes, every pack's
    merge redone after another publish rebuilt the DLC paks). Paks need a full publish (layout, recipes)."""
    import urllib.request
    req = urllib.request.Request(BASE_URL + folder + "manifest.json", headers={"User-Agent": "PropnightRevival-release"})
    with urllib.request.urlopen(req, timeout=20) as r:
        manifest = json.loads(r.read())
    cache_path = HERE / "out/.hash-cache.json"
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    files = {e["path"]: e for e in manifest["files"]}
    sources = []
    for p in paths:
        rel = Path(p).as_posix()
        if rel == "launcher":   # the launcher of launcher/dist (version.txt = the csproj's)
            csproj = re.search(r"<Version>([^<]+)</Version>", (REVIVAL / "launcher/PropnightRevival.csproj").read_text(encoding="utf-8"))
            version = LAUNCHER_VERSION_FILE.read_text().strip()
            if not LAUNCHER.is_file() or not csproj or csproj.group(1).strip() != version:
                raise SystemExit("--files launcher: build launcher/dist first (version.txt = the csproj's version)")
            check_launcher_built(version)
            manifest["launcher"] = {"version": version, "size": LAUNCHER.stat().st_size, "sha256": sha256_of(LAUNCHER, cache)}
            sources.append((LAUNCHER, manifest["launcher"]["sha256"], manifest["launcher"]["size"]))
            print(f"launcher {version}: {manifest['launcher']['size']} bytes")
            continue
        if rel.lower().endswith(".pak"):
            raise SystemExit(f"--files: {rel}: not for a pak (layout, recipes): publish in full")
        f, e = GAME / rel, files.get(rel)
        if e is None or not f.is_file():
            raise SystemExit(f"--files: {rel} is not a file of that channel's manifest (or of the reference install): publish in full")
        e.update(size=f.stat().st_size, sha256=sha256_of(f, cache))
        sources.append((f, e["sha256"], e["size"]))
        print(f"{rel}: {e['size']} bytes")
    manifest["version"] = datetime.now(timezone.utc).strftime("%Y.%m.%d-%H%M")
    manifest["created"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    manifest["notes"] = patch_notes()
    cache_path.write_text(json.dumps(cache))
    data = json.dumps(manifest, indent=2).encode()
    (HERE / "out/manifest.json").write_bytes(data)
    (HERE / "out/manifest.sig").write_bytes(base64.b64encode(sign(data)))
    s3, cfg = r2_client()
    put_files(s3, cfg, sources)
    put_manifest(data, folder)
    return manifest["version"]


# Rollback (2026-12-23, the user: "publish to public with a way back to today's stable version"): before a public
# release, the live public manifest is saved in release/rollback/ (save_rollback); prune keeps every file a saved
# manifest names. `release.py --rollback release/rollback/public-<version>.json` publishes it again as the public
# manifest: new version and date, today's patch notes, the live launcher kept (the launcher never goes back: an older
# one is not offered), signed again. Nothing is uploaded: its files are on R2 already.
ROLLBACK = HERE / "rollback"


def rollback_files():
    used = set()
    for f in ROLLBACK.glob("public-*.json") if ROLLBACK.is_dir() else []:
        m = json.loads(f.read_text(encoding="utf-8"))
        used |= {"files/" + e["sha256"] for e in m["files"]}
        used |= {"files/" + e["assemble"]["sha256"] for e in m["files"] if "assemble" in e}
        used |= {"files/" + e["assemble"]["delta"]["sha256"] for e in m["files"] if "delta" in e.get("assemble", {})}
        used |= {"files/" + sha for e in m["files"] for sha in e.get("assemble", {}).get("keep", [])}
        used |= {"files/" + mp["image"]["sha256"] for pack in m.get("dlc", []) for mp in pack["maps"] if mp.get("image")}
        if "launcher" in m:
            used.add("files/" + m["launcher"]["sha256"])
    return used


def save_rollback():
    m = public_manifest()
    ROLLBACK.mkdir(exist_ok=True)
    f = ROLLBACK / f"public-{m['version']}.json"
    if not f.exists():
        f.write_text(json.dumps(m, indent=2), encoding="utf-8")
    print(f"rollback point: {f.relative_to(REVIVAL)}")
    return f


def rollback(path):
    old = json.loads(Path(path).read_text(encoding="utf-8"))
    s3, cfg = r2_client()
    missing = sorted(k for k in rollback_files() if not head_ok(s3, cfg, k))
    if missing:
        raise SystemExit(f"rollback: {len(missing)} file(s) of the saved manifests are not on R2 any more, e.g. {missing[0]}")
    live = public_manifest()
    old["launcher"] = live["launcher"]
    old["version"] = datetime.now(timezone.utc).strftime("%Y.%m.%d-%H%M")
    old["created"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    old["notes"] = patch_notes()
    data = json.dumps(old, indent=2).encode()
    (HERE / "out/manifest.json").write_bytes(data)
    (HERE / "out/manifest.sig").write_bytes(base64.b64encode(sign(data)))
    put_manifest(data, "")
    return old["version"]


def head_ok(s3, cfg, key):
    try:
        s3.head_object(Bucket=cfg["bucket"], Key=key)
        return True
    except s3.exceptions.ClientError:
        return False


def prune():
    """R2 holds every file ever published (files/<sha256>): those that no channel's live manifest (public, test,
    diagnostic) names any more are deleted (2026-10-28: the bucket went past the 10 GB of R2's free tier). media/ is
    left alone."""
    import boto3, urllib.request
    cfg = r2_config()
    s3 = boto3.client("s3", endpoint_url=cfg["endpoint"], aws_access_key_id=cfg["accessKeyId"],
                      aws_secret_access_key=cfg["secretAccessKey"], region_name="auto")
    used = set()
    for folder in ("", f"beta-{beta_code()}/", f"beta-{beta_code(DIAG_CODE, 'diag-')}/") + ((f"beta-{beta_code(MAPS_CODE, 'diag-maps-')}/",) if MAPS_CODE.exists() else ()):
        req = urllib.request.Request(BASE_URL + folder + "manifest.json", headers={"User-Agent": "PropnightRevival-release"})
        with urllib.request.urlopen(req, timeout=20) as r:
            m = json.loads(r.read())
        used |= {"files/" + e["sha256"] for e in m["files"]}
        used |= {"files/" + e["assemble"]["sha256"] for e in m["files"] if "assemble" in e}
        used |= {"files/" + e["assemble"]["delta"]["sha256"] for e in m["files"] if "delta" in e.get("assemble", {})}
        used |= {"files/" + sha for e in m["files"] for sha in e.get("assemble", {}).get("keep", [])}
        if "launcher" in m:
            used.add("files/" + m["launcher"]["sha256"])
        used |= {"files/" + mp["image"]["sha256"] for pack in m.get("dlc", []) for mp in pack["maps"] if mp.get("image")}
    used |= rollback_files()
    objects, token = [], None
    while True:
        r = s3.list_objects_v2(Bucket=cfg["bucket"], **({"ContinuationToken": token} if token else {}))
        objects += r.get("Contents", [])
        if not r.get("IsTruncated"):
            break
        token = r["NextContinuationToken"]
    gone = [o for o in objects if o["Key"].startswith("files/") and o["Key"] not in used | PUBLISHED]
    for i in range(0, len(gone), 1000):
        s3.delete_objects(Bucket=cfg["bucket"], Delete={"Objects": [{"Key": o["Key"]} for o in gone[i:i + 1000]], "Quiet": True})
    left = sum(o["Size"] for o in objects) - sum(o["Size"] for o in gone)
    print(f"R2: {len(gone)} unused file(s) deleted ({sum(o['Size'] for o in gone) / 1e9:.2f} GB), {left / 1e9:.2f} GB left")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--beta", action="store_true", help="publish to the test channel only")
    ap.add_argument("--diag", action="store_true", help="publish to the diagnostic channel only (code diag-...), and the map test channel")
    ap.add_argument("--maps", action="store_true", help="publish to the map test channel only (diag + modpak/maps-test/*.pak)")
    ap.add_argument("--pre-public", action="store_true", help="the public release's manifest, published to the test channel (beta)")
    ap.add_argument("--hold", nargs="+", default=[], metavar="PATH", help="keep these files (or \"launcher\") at the public release's version")
    ap.add_argument("--files", nargs="+", default=[], metavar="PATH",
                    help="alone (public) or with --beta / --diag: only these files (game-relative, no pak; \"launcher\": launcher/dist) changed in the channel's live manifest")
    ap.add_argument("--big-pak", nargs="+", default=[], metavar="NAME", help="let these big paks change (the user said yes: every player rebuilds them)")
    ap.add_argument("--rollback", metavar="FILE", help="publish a saved public manifest (release/rollback/) as the public one again")
    args = ap.parse_args()
    if args.rollback:
        print(f"public: version {rollback(args.rollback)} published (files of {Path(args.rollback).name}, launcher kept)")
        return
    BIG_OK.update(args.big_pak)
    if args.files:
        # alone: the public release (2026-12-14: a one-Lua fix to public took 20 minutes in full); no pak, nothing else
        if args.maps or args.pre_public or args.hold or args.dry_run:
            raise SystemExit("--files goes alone (public) or with --beta and / or --diag")
        folders = ([("beta", f"beta-{beta_code()}/")] if args.beta else []) + ([("diag", f"beta-{beta_code(DIAG_CODE, 'diag-')}/")] if args.diag else [])
        if not (args.beta or args.diag):
            folders = [("public", "")]
            save_rollback()
        if args.diag and MAPS_CODE.exists():
            folders.append(("map test", f"beta-{beta_code(MAPS_CODE, 'diag-maps-')}/"))
        for name, folder in folders:
            print(f"{name}: version {quick(args.files, folder)} published")
        return
    HELD.update(args.hold)
    global REBUILD_ONLY
    REBUILD_ONLY = bool(args.diag or args.maps)
    if args.maps:
        if args.beta or args.diag or args.pre_public:
            raise SystemExit("--maps goes alone")
        manifest, data = build(test=True, maps=True)
        print(f"version {manifest['version']}: {len(manifest['files'])} files, {sum(e['size'] for e in manifest['files']) / 1e9:.2f} GB, "
              f"map tests: {', '.join(Path(r).name for r in maps_test_files()) or 'none'}")
        if not args.dry_run:
            code = beta_code(MAPS_CODE, "diag-maps-")
            upload(manifest, data, f"beta-{code}")
            print(f"published to the map test channel (code: {code})")
            prune()
        return
    if args.pre_public:
        if args.diag:
            raise SystemExit("--pre-public goes to the beta channel")
        args.beta = True
        EXTRA_REMOVED.extend(TEST_ONLY_FILES)
    manifest, data = build(test=(args.beta or args.diag) and not args.pre_public)
    total = sum(e["size"] for e in manifest["files"])
    print(f"version {manifest['version']}: {len(manifest['files'])} files, {total / 1e9:.2f} GB")
    if not args.dry_run:
        if args.diag:
            code = beta_code(DIAG_CODE, "diag-")
            upload(manifest, data, f"beta-{code}")
            print(f"published to the diagnostic channel (launcher Settings > Test channel, code: {code})")
            # the map test channel follows: the same build plus the map paks under test
            manifest, data = build(test=True, maps=True)
            code = beta_code(MAPS_CODE, "diag-maps-")
            upload(manifest, data, f"beta-{code}")
            print(f"published to the map test channel too (code: {code}; map tests: {', '.join(Path(r).name for r in maps_test_files()) or 'none'})")
        elif args.beta:
            code = beta_code()
            upload(manifest, data, f"beta-{code}")
            print(f"published to the test channel (launcher Settings > Test channel, code: {code})")
        else:
            save_rollback()
            upload(manifest, data)
            print(f"published: {BASE_URL}manifest.json")
        prune()


if __name__ == "__main__":
    main()

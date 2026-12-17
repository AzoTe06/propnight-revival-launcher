using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading.Tasks;

namespace PropnightRevival
{
    /// <summary>
    /// The game's own server browser (2026-11-27: the main menu's Quick Play card opens it, the mod draws it,
    /// browser.lua). The launcher is its link to the server, through files in Win64:
    /// - revival-browser.txt: the public games (the SERVERS tab's list, same route), written at each refresh (every 5 s)
    ///   while the mod says the browser is open ("browser on" / "browser off" in revival-social-actions.txt);
    /// - revival-browser-dlc.txt: every pack of the manifest and its state here (on, off, downloading, queued, restart:
    ///   installed while the game ran, its maps after a restart; failed), written when it changes and with the download's
    ///   progress (the DLC queue's own pace, 400 ms).
    /// The mod asks: "browserjoin PORT HOST MAP", "browserhost ROLE", "dlcinstall ID" (the DLC tab's own queue: the download
    /// works with the game running, Updater.InstallWhileRunning). Each file is written whole then renamed over the old one:
    /// the mod never reads half of it.
    /// </summary>
    partial class ShellForm
    {
        bool serversTabOn, gameBrowserOpen;
        string dlcText;   // the download's own progress line (MB, speed, time left)
        // packs installed (or tried) while the game runs: not mounted by it, its maps not playable until it restarts
        readonly HashSet<string> dlcNotMounted = new HashSet<string>();
        readonly HashSet<string> dlcFailed = new HashSet<string>();
        string gameDlcLast;
        int browserMsgSeq;
        string browserMsg, browserNear;
        List<Dictionary<string, object>> browserServers;
        Dictionary<string, object> browserStats;

        /// <summary>A pack the running game can play: on, and not installed since it started.</summary>
        bool DlcReady(string id)
        {
            if (!settings.DlcOn(id)) return false;
            if (dlcNotMounted.Count == 0) return true;
            if (!playing && !GameInstall.IsRunning() && dlcCurrent == null) { dlcNotMounted.Clear(); dlcFailed.Clear(); return true; }
            return !dlcNotMounted.Contains(id);
        }

        string BrowserDir() => GameInstall.IsGameRoot(settings.GameRoot) ? GameInstall.Win64(settings.GameRoot) : null;

        static void WriteWhole(string path, string text)
        {
            var tmp = path + ".tmp";
            File.WriteAllText(tmp, text, new UTF8Encoding(false));
            if (File.Exists(path)) File.Replace(tmp, path, null);
            else File.Move(tmp, path);
        }

        static string Field(string s) => (s ?? "").Replace('\t', ' ').Replace('\r', ' ').Replace('\n', ' ').Trim();

        /// <summary>The manifest's pack for a map: a map entry naming its key ("key"), else its name as the launcher shows it,
        /// else the classic pack the server gives; null for the game's own maps.</summary>
        string DlcOfMap(string key, string pack)
        {
            var packs = updater?.Manifest?.Objs("dlc").ToList();
            if (packs == null || string.IsNullOrEmpty(key)) return null;
            var name = MapName(key);
            foreach (var p in packs)
                foreach (var m in p.Objs("maps"))
                    if (string.Equals(m.Str("key"), key, StringComparison.OrdinalIgnoreCase)
                        || string.Equals(m.Str("name"), name, StringComparison.OrdinalIgnoreCase))
                        return p.Str("id");
            var byPack = pack ?? ClassicPackOf(key);
            var id = byPack == null ? null : byPack == "rb" ? "reborn-beta" : byPack == "km" ? "keymaster" : "classic-" + byPack;
            return id != null && packs.Any(p => p.Str("id") == id) ? id : null;
        }

        string DlcStateOf(string id)
        {
            if (id == dlcCurrent) return "downloading";
            if (dlcQueue.Contains(id)) return "queued";
            if (dlcFailed.Contains(id)) return "failed";
            if (!settings.DlcOn(id)) return "off";
            return DlcReady(id) ? "on" : "restart";
        }

        /// <summary>revival-browser-dlc.txt: "p ID STATE PROGRESS SIZE_MB TITLE", then "t TEXT" (the download's line).
        /// Only while the game runs, and only when it changed.</summary>
        void WriteGameDlcState(bool force = false)
        {
            var dir = BrowserDir();
            if (dir == null || updater?.Manifest == null) return;
            if (!force && !gameBrowserOpen && dlcCurrent == null && dlcNotMounted.Count == 0) return;
            if (!playing && !GameInstall.IsRunning()) return;
            var sb = new StringBuilder();
            foreach (var p in updater.Manifest.Objs("dlc"))
            {
                var id = p.Str("id");
                var progress = id == dlcCurrent && dlcProgress >= 0 ? dlcProgress.ToString("0.000", System.Globalization.CultureInfo.InvariantCulture) : "-";
                sb.Append($"p\t{Field(id)}\t{DlcStateOf(id)}\t{progress}\t{p.Long("size") / 1_000_000}\t{Field(DlcTitle(p))}\n");
            }
            if (dlcCurrent != null && dlcText != null) sb.Append("t\t" + Field(dlcText) + "\n");
            var text = sb.ToString();
            if (text == gameDlcLast) return;
            try { WriteWhole(Path.Combine(dir, "revival-browser-dlc.txt"), text); gameDlcLast = text; }
            catch (Exception e) when (e is IOException || e is UnauthorizedAccessException) { Log.Write("game browser dlc: " + e.Message); }
        }

        /// <summary>revival-browser.txt: "s GAMES PLAYERS", "m SEQ TEXT" (a message to show once), "n ID" (the game near the
        /// player its Create a game offered), then a line a game: "g ID PORT HOST MAP NAME PLAYERS MAX PHASE PING REGION AGE
        /// MINE JOINED DLC KILLERFREE SAMEBUILD LIVE SLOTS": LIVE "machines/need/alive/survivors" in a match (the server's, from the
        /// host's replay), else "-"; SLOTS the players' roles and ranks, never a name: "k:Gold II|s:Unranked|..." (k killer, s survivor).</summary>
        void WriteGameBrowser(List<Dictionary<string, object>> servers, Dictionary<string, object> stats)
        {
            if (!playing && !GameInstall.IsRunning())
            {
                // the game closed with its browser open
                gameBrowserOpen = false;
                if (!serversTabOn) serversTimer.Stop();
                return;
            }
            browserServers = servers ?? browserServers;
            browserStats = stats ?? browserStats;
            var dir = BrowserDir();
            if (dir == null) return;
            var sb = new StringBuilder();
            sb.Append($"s\t{browserStats?.Long("public") ?? 0}\t{browserStats?.Long("online") ?? 0}\n");
            if (browserMsg != null) sb.Append($"m\t{browserMsgSeq}\t{Field(browserMsg)}\n");
            if (browserNear != null) sb.Append($"n\t{Field(browserNear)}\n");
            var mine = settings.GameBuild;
            foreach (var g in browserServers ?? new List<Dictionary<string, object>>())
            {
                var key = new string((g.Str("map") ?? "").Where(c => char.IsLetterOrDigit(c) || c == '_').ToArray());
                var dlc = g.Bool("dlc") || g.Str("pack") != null ? DlcOfMap(key, g.Str("pack")) : DlcOfMap(key, null);
                var ping = g.ContainsKey("ping") && g["ping"] != null ? g.Long("ping").ToString() : "-";
                var build = g.Str("build");
                var same = build == null || mine == null ? "-" : build == mine ? "1" : "0";
                sb.Append(string.Join("\t", new[] { "g", Field(g.Str("id")), g.Long("port").ToString(), IsIPv4(g.Str("host")) ? g.Str("host") : "-",
                    key, Field(MapName(key)), g.Long("players").ToString(), g.Long("max").ToString(), Field(g.Str("phase") ?? "lobby"), ping,
                    Field(g.Str("regionName") ?? g.Str("region") ?? ""), g.Long("phaseAge").ToString(), g.Bool("mine") ? "1" : "0",
                    g.Bool("joined") ? "1" : "0", dlc ?? "-", g.Bool("killerFree") ? "1" : "0", same, LiveField(g), SlotsField(g) }) + "\n");
            }
            try { WriteWhole(Path.Combine(dir, "revival-browser.txt"), sb.ToString()); }
            catch (Exception e) when (e is IOException || e is UnauthorizedAccessException) { Log.Write("game browser: " + e.Message); }
        }

        static string LiveField(Dictionary<string, object> g)
        {
            var l = g.Obj("live");
            if (l == null) return "-";
            return $"{l.Long("machines")}/{l.Long("need")}/{l.Long("alive")}/{l.Long("survivors")}";
        }

        static string SlotsField(Dictionary<string, object> g)
        {
            var parts = new List<string>();
            foreach (var slot in g.Objs("slots"))
                parts.Add((slot.Str("role") == "killer" ? "k:" : "s:") + Field(slot.Str("rank") ?? "Unranked").Replace("|", " ").Replace(":", " "));
            return parts.Count > 0 ? string.Join("|", parts) : "-";
        }

        void BrowserMessage(string text)
        {
            browserMsgSeq++;
            browserMsg = text;
            WriteGameBrowser(null, null);
        }

        /// <summary>What the game's browser asks (ModSocialActions).</summary>
        async Task GameBrowserAction(string verb, string arg)
        {
            switch (verb)
            {
                case "browser":
                    gameBrowserOpen = arg == "on";
                    Log.Write("game browser " + (gameBrowserOpen ? "open" : "closed"));
                    if (gameBrowserOpen)
                    {
                        browserMsg = null;
                        browserNear = null;
                        WriteGameDlcState(true);
                        serversTimer.Start();
                        await RefreshServers();
                    }
                    else if (!serversTabOn) serversTimer.Stop();
                    break;
                case "browserrefresh":
                    if (gameBrowserOpen) await RefreshServers();
                    break;
                case "browserjoin":
                {
                    var a = arg.Split(' ');
                    if (a.Length < 2 || !int.TryParse(a[0], out var port)) return;
                    var map = a.Length > 2 ? new string(a[2].Where(c => char.IsLetterOrDigit(c) || c == '_').ToArray()) : null;
                    var dlc = DlcOfMap(map, null);
                    if (dlc != null && !DlcReady(dlc))
                    {
                        BrowserMessage(settings.DlcOn(dlc) ? "restart" : "missing");
                        return;
                    }
                    await JoinFriend(port, "a public game", ClassicPackOf(map) != null, MapName(map), a[1] == "-" ? null : a[1]);
                    break;
                }
                case "browserhost":
                    await HostFromGame(arg);
                    break;
                case "dlcinstall":
                    var id = new string(arg.Where(c => char.IsLetterOrDigit(c) || c == '-' || c == '_').ToArray());
                    if (updater?.Manifest == null || !updater.Manifest.Objs("dlc").Any(p => p.Str("id") == id)) { Log.Write("game browser: unknown pack " + id); return; }
                    Log.Write("game browser: download " + id);
                    if (dlcFailed.Remove(id)) settings.Dlc[id] = false;   // tried again: queued as new
                    var _ = QueueDlc(new List<string> { id });
                    WriteGameDlcState(true);
                    break;
            }
        }

        /// <summary>The browser's Create a game: the SERVERS tab's (HostPublic), its answers for the game instead of the page.</summary>
        async Task HostFromGame(string role)
        {
            role = role == "killer" || role == "survivor" ? role : "any";
            try
            {
                var r = await api.HostPublic(role, ClassicPacks());
                if (!r.Bool("ok"))
                {
                    var near = r.Obj("near");
                    browserNear = near?.Str("id");
                    BrowserMessage("near");
                    return;
                }
                var map = new string((r.Str("map") ?? "").Where(char.IsLetterOrDigit).ToArray());
                var chosen = new string((r.Str("role") ?? "any").Where(char.IsLetter).ToArray());
                Log.Write($"game browser: creating a public game on {map} as {chosen}");
                File.WriteAllText(Path.Combine(GameInstall.Win64(settings.GameRoot), "revival-map-command.txt"), $"hostpublic {map} {chosen}");
            }
            catch (ApiException e) { BrowserMessage("refused " + e.Message); }
            catch (Exception e) { Log.Write("game browser host: " + e.Message); BrowserMessage("offline"); }
        }

        /// <summary>At PLAY (the game closed): the last session's browser files go.</summary>
        void ClearGameBrowserFiles()
        {
            var dir = BrowserDir();
            gameBrowserOpen = false;
            gameDlcLast = null;
            dlcNotMounted.Clear();
            dlcFailed.Clear();
            if (dir == null) return;
            foreach (var name in new[] { "revival-browser.txt", "revival-browser-dlc.txt" })
                try { File.Delete(Path.Combine(dir, name)); } catch (Exception e) when (e is IOException || e is UnauthorizedAccessException) { }
        }
    }
}

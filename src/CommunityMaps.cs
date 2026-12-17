using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;

namespace PropnightRevival
{
    /// <summary>
    /// Community maps (2026-11-27): their names and pictures are set in the admin (server communitymaps.mjs) and shown
    /// everywhere. The page reads GET /revival/community-maps (DLC tab, friends list; through CommunityCall): its answer
    /// comes here too, for the launcher's own names (Discord activity, the in-game browser's file) and for the game:
    /// - Win64\revival-community-maps.txt (mod mapselect.lua R.communityMap): "v 1", then a line a map:
    ///   "c KEY NAME PACK STATE PICTURE CREATOR" (tabs), STATE the pack's here (on: mounted, hostable; restart: installed while
    ///   the game ran; off, downloading, queued, failed; none: in no release here), PICTURE "revival-maps/FILE.jpg" or "-";
    /// - Win64\revival-maps\KEY_HASH.jpg: the admin's picture as the server's JPEG copy (960 x 540, ImportFileAsTexture2D
    ///   reads JPEG and PNG, not WebP), downloaded once (HASH from its address: a new picture, a new file).
    /// Written whole then renamed, only when it changed: at each answer, when a pack's state changes (SendDlcState) and at PLAY.
    /// </summary>
    partial class ShellForm
    {
        sealed class CommunityMapInfo { public string Key, Name, Pack, GameImage, Creator; }
        // key -> what the server says (its "names", the shown packs' maps): read on the UI thread, replaced whole
        static Dictionary<string, CommunityMapInfo> communityMaps = new Dictionary<string, CommunityMapInfo>(StringComparer.OrdinalIgnoreCase);
        static readonly Regex CommunityKey = new Regex(@"^[A-Za-z][A-Za-z0-9_]{1,40}$");
        static readonly Regex CommunityPicture = new Regex(@"^https://api\.propnightrevival\.online/revival/suggestion-img/[0-9a-f]{24}\.jpg$");
        const long CommunityPictureMax = 2 << 20;
        int communitySeq;
        string communityFileLast;
        readonly object communityWrite = new object();

        static CommunityMapInfo CommunityMap(string key) => key != null && communityMaps.TryGetValue(key, out var m) ? m : null;

        /// <summary>A pack's name as players see it: a community pack's from the admin (its map's), else the manifest's.</summary>
        static string DlcTitle(Dictionary<string, object> p)
        {
            var id = p?.Str("id");
            var own = p?.Str("kind") == "community" ? communityMaps.Values.FirstOrDefault(m => m.Pack == id)?.Name : null;
            return own ?? p?.Str("title") ?? id;
        }

        /// <summary>The page's answer of GET /revival/community-maps.</summary>
        void OnCommunityMaps(Dictionary<string, object> d)
        {
            if (d == null) return;
            var next = new Dictionary<string, CommunityMapInfo>(StringComparer.OrdinalIgnoreCase);
            void Add(string key, Dictionary<string, object> m, string pack, string creator)
            {
                if (key == null || !CommunityKey.IsMatch(key) || m == null || string.IsNullOrWhiteSpace(m.Str("name"))) return;
                var img = m.Str("gameImage");
                next[key] = new CommunityMapInfo { Key = key, Name = Field(m.Str("name")), Pack = pack ?? m.Str("pack"),
                    GameImage = img != null && CommunityPicture.IsMatch(img) ? img : null, Creator = creator ?? (next.TryGetValue(key, out var had) ? had.Creator : null) };
            }
            foreach (var kv in d.Obj("names") ?? new Dictionary<string, object>()) Add(kv.Key, kv.Value as Dictionary<string, object>, null, null);
            foreach (var p in d.Objs("maps"))
                foreach (var m in p.Objs("maps")) Add(m.Str("key"), m, p.Str("id"), p.Obj("creator")?.Str("name"));
            communityMaps = next;
            WriteCommunityMaps();
        }

        /// <summary>The game's copy: every community map the server names and every map key of the manifest's community packs
        /// (one installed but hidden since: still hostable), its pack's state here; the pictures downloaded first.</summary>
        void WriteCommunityMaps()
        {
            var dir = BrowserDir();
            if (dir == null) return;
            var known = communityMaps;
            var rows = new List<(string key, string name, string pack, string state, string url, string creator)>();
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var packs = updater?.Manifest?.Objs("dlc").ToList() ?? new List<Dictionary<string, object>>();
            string PackOf(string key) => packs.Where(p => p.Str("kind") == "community")
                .FirstOrDefault(p => p.Objs("maps").Any(m => string.Equals(m.Str("key"), key, StringComparison.OrdinalIgnoreCase)))?.Str("id");
            foreach (var m in known.Values)
            {
                var pack = packs.Any(p => p.Str("id") == m.Pack) ? m.Pack : PackOf(m.Key);
                rows.Add((m.Key, m.Name, pack ?? m.Pack ?? "-", pack != null ? DlcStateOf(pack) : "none", m.GameImage, m.Creator));
                seen.Add(m.Key);
            }
            foreach (var p in packs.Where(p => p.Str("kind") == "community"))
                foreach (var m in p.Objs("maps"))
                {
                    var key = m.Str("key");
                    if (key == null || !CommunityKey.IsMatch(key) || !seen.Add(key)) continue;
                    rows.Add((key, Field(m.Str("name") ?? p.Str("title") ?? key), p.Str("id"), DlcStateOf(p.Str("id")), null, p.Obj("creator")?.Str("name")));
                }
            var seq = ++communitySeq;
            Task.Run(async () =>
            {
                try
                {
                    var folder = Path.Combine(dir, "revival-maps");
                    var sb = new StringBuilder("v\t1\n");
                    var keep = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                    foreach (var r in rows)
                    {
                        string pic = null;
                        if (r.url != null)
                        {
                            try { pic = await CommunityPictureFile(folder, r.key, r.url).ConfigureAwait(false); }
                            catch (Exception e) { Log.Write("community map picture " + r.key + ": " + e.Message); }
                        }
                        if (pic != null) keep.Add(pic);
                        sb.Append(string.Join("\t", new[] { "c", r.key, Field(r.name), Field(r.pack), r.state, pic != null ? "revival-maps/" + pic : "-",
                            string.IsNullOrWhiteSpace(r.creator) ? "-" : Field(r.creator) })).Append('\n');
                    }
                    var text = sb.ToString();
                    lock (communityWrite)
                    {
                        if (seq != communitySeq || text == communityFileLast) return;
                        var path = Path.Combine(dir, "revival-community-maps.txt");
                        for (var tries = 0; ; tries++)   // the game may be reading it at that moment
                        {
                            try { WriteWhole(path, text); break; }
                            catch (IOException) when (tries < 4) { System.Threading.Thread.Sleep(150); }
                        }
                        communityFileLast = text;
                        // the pictures no map uses any more
                        if (Directory.Exists(folder))
                            foreach (var f in Directory.GetFiles(folder, "*.jpg"))
                                if (!keep.Contains(Path.GetFileName(f))) try { File.Delete(f); } catch (IOException) { } catch (UnauthorizedAccessException) { }
                    }
                    Log.Write($"community maps: {rows.Count} for the game, {keep.Count} pictures");
                }
                catch (Exception e) { Log.Write("community maps file: " + e.Message); }
            });
        }

        /// <summary>The picture's file name in Win64\revival-maps (downloaded once), null when it is not a JPEG.</summary>
        static async Task<string> CommunityPictureFile(string folder, string key, string url)
        {
            string hash;
            using (var sha = System.Security.Cryptography.SHA1.Create())
                hash = Hash.Hex(sha.ComputeHash(Encoding.UTF8.GetBytes(url))).Substring(0, 12);
            var name = key + "_" + hash + ".jpg";
            var file = Path.Combine(folder, name);
            if (File.Exists(file)) return name;
            Directory.CreateDirectory(folder);
            byte[] data;
            using (var resp = await Api.Http.GetAsync(url, HttpCompletionOption.ResponseHeadersRead).ConfigureAwait(false))
            {
                resp.EnsureSuccessStatusCode();
                if (resp.Content.Headers.ContentLength > CommunityPictureMax) throw new IOException("picture too large");
                data = await resp.Content.ReadAsByteArrayAsync().ConfigureAwait(false);
            }
            if (data.Length > CommunityPictureMax || data.Length < 4 || data[0] != 0xFF || data[1] != 0xD8 || data[2] != 0xFF) throw new IOException("not a JPEG");
            var tmp = file + ".tmp";
            File.WriteAllBytes(tmp, data);
            if (File.Exists(file)) File.Delete(tmp); else File.Move(tmp, file);
            return name;
        }
    }
}

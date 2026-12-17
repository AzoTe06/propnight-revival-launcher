using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Text;
using System.Threading.Tasks;

namespace PropnightRevival
{
    /// <summary>
    /// Brings the game install to the signed manifest (revival/release/release.py):
    /// only files whose SHA-256 differs are downloaded, each download is checked
    /// against the manifest before it replaces anything, and game files are backed
    /// up once in &lt;game&gt;\revival-backups before they are first replaced.
    /// </summary>
    class Updater
    {
        readonly Settings settings;
        readonly Action<string, double> report;   // status text, progress 0..1 (-1 = indeterminate)
        public Dictionary<string, object> Manifest;
        /// <summary>
        /// Anti-cheat (2026-10-30): the manifest's files a fresh Plan found changed since the launcher last read them
        /// (edited by hand: a mod script, the UE4SS settings); the update puts them back, the server hears of it.
        /// </summary>
        public readonly List<string> Changed = new List<string>();

        public Updater(Settings settings, Action<string, double> report) { this.settings = settings; this.report = report; }

        /// <summary>The update's step, for the PLAY button's title: "download" or "rebuild" (null: checking, one step).
        /// A pak rebuilt from the player's files is a download of its changes, then a rebuild of the whole file: shown as
        /// two steps (2026-12-15: the player saw "4303 MB" and thought it was all downloaded, then a second pass).</summary>
        public string Phase;
        string step = "";   // "Step 1/2 · " … in the texts while an update has both steps
        static string Mb(double bytes) => bytes < 10e6 ? $"{bytes / 1e6:0.0}" : $"{bytes / 1e6:0}";

        /// <summary>
        /// The game files of a manifest, in 12 hex digits: two games play together only with the same build
        /// (the server matches quick play by it, the launcher refuses to join another). Not the manifest's version,
        /// which also changes for a launcher-only release; optional content (DLC) is left out.
        /// </summary>
        public static string BuildOf(Dictionary<string, object> manifest)
        {
            if (manifest == null) return null;
            var files = manifest.Objs("files").Select(f => f.Str("path") + ":" + f.Str("sha256")).OrderBy(x => x, StringComparer.Ordinal);
            return Hash.Sha256(System.Text.Encoding.UTF8.GetBytes(string.Join("\n", files))).Substring(0, 12).ToLowerInvariant();
        }

        public async Task LoadManifest()
        {
            report("Checking for updates…", -1);
            var basis = Config.UpdatesBase(settings.BetaCode);
            var data = await Api.Http.GetByteArrayAsync(basis + "manifest.json?t=" + DateTime.UtcNow.Ticks);
            var sig = Convert.FromBase64String((await Api.Http.GetStringAsync(basis + "manifest.sig?t=" + DateTime.UtcNow.Ticks)).Trim());
            if (!Hash.VerifyManifest(data, sig)) throw new Exception("The update manifest is not signed by Propnight Revival. Nothing was changed.");
            Manifest = Json.Parse(Encoding.UTF8.GetString(data));
            Log.Write("manifest " + Manifest.Str("version"));
        }

        /// <summary>Version of a newer launcher in the manifest, or null.</summary>
        public string LauncherUpdate()
        {
            var l = Manifest.Obj("launcher");
            if (l == null) return null;
            var v = new Version(l.Str("version"));
            // the test channel can hold a newer launcher: back on the public release, its own launcher is installed
            return v > new Version(Config.Version) || (!Config.IsBetaCode(settings.BetaCode) && settings.LeftBeta && v != new Version(Config.Version))
                ? l.Str("version") : null;
        }

        /// <summary>
        /// Downloads the newer launcher and puts it in place of this exe, then starts it (it waits for this one to exit).
        /// A running exe can be renamed: this one becomes "<name>.old" (deleted by the next start), the new one takes its
        /// name. No helper script (1.34.0: the hidden .cmd that waited, moved and deleted itself looked like malware to
        /// Windows Defender's heuristics). A failure leaves this exe as it was and the new one in the data folder (reported
        /// at the next start).
        /// </summary>
        public async Task InstallLauncherUpdate()
        {
            var l = Manifest.Obj("launcher");
            var current = Process.GetCurrentProcess().MainModule.FileName;
            var fresh = Path.Combine(Config.DataDir, "PropnightRevival.new.exe");
            await Download(l.Str("sha256"), l.Long("size"), fresh, "launcher " + l.Str("version"));
            var old = current + ".old";
            try { if (File.Exists(old)) File.Delete(old); }
            catch (Exception) { old = current + "." + DateTime.UtcNow.Ticks + ".old"; }   // an older one still held
            File.Move(current, old);
            try { File.Copy(fresh, current); }
            catch (Exception) { File.Move(old, current); throw; }
            try { File.Delete(fresh); } catch (Exception) { }
            Process.Start(new ProcessStartInfo(current, "--after-update " + Process.GetCurrentProcess().Id) { UseShellExecute = false });
            Log.Write("launcher updated to " + l.Str("version"));
        }

        /// <summary>
        /// Game files that differ from the manifest (nothing is changed). fresh (PLAY): the small files (scripts, UE4SS
        /// settings, DLLs, Blueprint paks: under 64 MB, a fraction of a second) are read again even when their size and
        /// date did not change: an edited file whose date was put back passed (UE4SS-settings.ini: the Live View that
        /// edits any value in the game). The maps' paks keep the cached hash (GB each).
        /// </summary>
        public async Task<List<Dictionary<string, object>>> Plan(string root, bool fresh = false)
        {
            var files = Manifest.Objs("files").ToList();
            var todo = new List<Dictionary<string, object>>();
            Changed.Clear();
            for (int i = 0; i < files.Count; i++)
            {
                var f = files[i];
                if (!Wanted(f)) continue;   // optional content turned off
                var path = Local(root, f.Str("path"));
                var size = f.Long("size");
                report($"Checking files ({i + 1}/{files.Count})", (double)i / files.Count);
                var small = fresh && size < 64L << 20;
                string knownStamp = null;
                var known = small ? settings.KnownSha256(path, out knownStamp) : null;
                if (File.Exists(path) && new FileInfo(path).Length == size)
                {
                    var name = Path.GetFileName(path);
                    var sha = await Task.Run(() => settings.CachedSha256(path, done => report($"Checking {name}", (double)done / size), small));
                    if (sha == f.Str("sha256")) continue;
                    if (known != null && sha != known) Changed.Add(f.Str("path"));   // not what the launcher left there
                }
                else if (known != null && File.Exists(path))
                {
                    // another size: an older release's file is fine, as long as it is the one the launcher last read
                    var info = new FileInfo(path);
                    if ($"{info.Length}:{info.LastWriteTimeUtc.Ticks}" != knownStamp) Changed.Add(f.Str("path"));
                }
                todo.Add(f);
            }
            settings.Save();
            return todo;
        }

        public async Task UpdateGame(string root, List<Dictionary<string, object>> todo = null)
        {
            todo = todo ?? await Plan(root);
            var jobs = new List<Job>();
            foreach (var f in todo)
            {
                var path = Local(root, f.Str("path"));
                var label = Path.GetFileName(path).Replace("Propnight-WindowsNoEditor_", "");
                var tmp = path + ".download";
                var waiting = File.Exists(tmp) && File.Exists(tmp + ".sha") && File.ReadAllText(tmp + ".sha").Trim() == f.Str("sha256");
                jobs.Add(new Job { F = f, Path = path, Tmp = tmp, Label = label, Rebuild = waiting ? null : await PrepareRebuild(root, f, label) });
            }
            // 1. what really comes from the internet (whole files, and the changes of the paks rebuilt below): the player saw
            // one count of everything, downloads and rebuilds mixed, and could not tell what was downloaded (2026-12-12)
            var download = jobs.Sum(j => j.Rebuild == null ? j.F.Long("size") : j.Rebuild.DeltaFetch + j.Rebuild.Fetch.Sum(x => x.size));
            var twoSteps = download > 0 && jobs.Any(j => j.Rebuild != null);
            Phase = "download";
            step = twoSteps ? "Step 1/2 · downloading the changes · " : "";
            long before = 0;
            var watch = Stopwatch.StartNew();
            foreach (var j in jobs)
            {
                if (j.Rebuild == null)
                {
                    // no whole file on the server: only a finished download kept beside it (InstallWhileRunning) is checked
                    if (j.F.Bool("rebuildOnly") && !(File.Exists(j.Tmp + ".sha") && File.ReadAllText(j.Tmp + ".sha").Trim() == j.F.Str("sha256")))
                        throw new Exception($"{j.Label} could not be rebuilt from your files. Press UPDATE again.");
                    await Download(j.F.Str("sha256"), j.F.Long("size"), j.Tmp, j.Label, before, download, watch);
                    before += j.F.Long("size");
                }
                else
                    before = await FetchParts(j.Rebuild, j.Label, before, download, watch);
            }
            // 2. the paks rebuilt from the ones on the disk (all of them still the old ones: nothing is replaced before 3)
            var rebuilt = jobs.Where(j => j.Rebuild != null).ToList();
            var rebuildTotal = rebuilt.Sum(j => j.F.Long("size"));
            if (rebuilt.Count > 0) Phase = "rebuild";
            step = twoSteps ? "Step 2/2 · rebuilding from your files · " : "";
            before = 0;
            watch = Stopwatch.StartNew();
            foreach (var j in rebuilt)
            {
                if (!await Rebuild(j.Rebuild, j.F, j.Tmp, j.Label, before, rebuildTotal, watch))
                {
                    if (j.F.Bool("rebuildOnly")) throw new Exception($"{j.Label} could not be rebuilt. Press UPDATE again.");
                    Phase = "download";
                    step = "";
                    await Download(j.F.Str("sha256"), j.F.Long("size"), j.Tmp, j.Label);
                    Phase = "rebuild";
                    step = twoSteps ? "Step 2/2 · rebuilding from your files · " : "";
                }
                before += j.F.Long("size");
            }
            step = "";
            Phase = null;
            // 3. in place
            foreach (var j in jobs)
            {
                Backup(root, j.F.Str("path"));
                if (File.Exists(j.Path)) File.Delete(j.Path);
                File.Move(j.Tmp, j.Path);
                settings.RememberSha256(j.Path, j.F.Str("sha256"));   // checked by Download / Rebuild
                Log.Write("updated " + j.F.Str("path"));
            }
            settings.Save();
            PatchExe(root);
            ApplyBankAddons(root);
            GameInstall.EnableMods(root, Manifest.Strs("modsEnabled"));
            try { await Task.Run(() => CleanBackups(root)); } catch (Exception e) { Log.Write("revival-backups cleanup: " + e.Message); }
        }

        class Job
        {
            public Dictionary<string, object> F;
            public string Path, Tmp, Label;
            public RebuildPlan Rebuild;
        }

        class RebuildPlan
        {
            public List<(int src, long offset, long length)> Parts;
            public List<string> Sources;   // local path of each source
            public byte[] Tail;
            public string DeltaSha, DeltaPath;   // null: nothing to download
            public long DeltaSize;
            public List<(long offset, long length)> DeltaRanges;   // null: the whole delta
            public long DeltaFetch;   // the delta bytes downloaded
            // rebuildOnly (no whole file on the server): the source paks missing here, downloaded whole first
            public List<(string sha, long size, string path)> Fetch = new List<(string sha, long size, string path)>();
        }

        /// <summary>The downloads a rebuild needs (its missing sources, its delta). Returns before + their bytes.</summary>
        async Task<long> FetchParts(RebuildPlan r, string label, long before, long total, Stopwatch watch)
        {
            foreach (var (sha, size, path) in r.Fetch)
            {
                if (!File.Exists(path) || Hash.Sha256File(path) != sha) await Download(sha, size, path, label, before, total, watch);
                before += size;
            }
            if (r.DeltaRanges != null)
            {
                try { await DownloadRanges(r.DeltaSha, r.DeltaSize, r.DeltaPath, r.DeltaRanges, label, before, total, watch); }
                catch (Exception e)
                {
                    Log.Write($"download {label}: parts of the delta not possible ({e.Message}), the whole delta instead");
                    try { File.Delete(r.DeltaPath); } catch (Exception) { }
                    r.DeltaRanges = null;
                    r.DeltaPath = r.DeltaPath.Substring(0, r.DeltaPath.Length - ".ranges".Length);
                    total += r.DeltaSize - r.DeltaFetch;
                    r.DeltaFetch = r.DeltaSize;
                }
            }
            if (r.DeltaPath != null && r.DeltaRanges == null)
            {
                if (!File.Exists(r.DeltaPath) || Hash.Sha256File(r.DeltaPath) != r.DeltaSha)
                    await Download(r.DeltaSha, r.DeltaSize, r.DeltaPath, label, before, total, watch);
            }
            return before + r.DeltaFetch;
        }

        const long RangeGap = 1 << 20;   // two ranges closer than this: one request
        const int MaxRanges = 400;

        /// <summary>
        /// Only the given byte ranges of a server file, each written at its own offset of target (the rest left empty):
        /// the rebuilt pak's SHA-256 checks them. Throws when a range cannot be had (the caller downloads the whole file).
        /// </summary>
        async Task DownloadRanges(string sha, long size, string target, List<(long offset, long length)> ranges, string label, long before, long total, Stopwatch watch)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(target));
            var r2 = Manifest.Str("filesUrl") + sha;
            var mirror = Config.Api + "/files/" + sha;
            var buffer = new byte[1 << 20];
            long got = 0, shown = -1000;
            using (var dst = new FileStream(target, FileMode.Create, FileAccess.ReadWrite, FileShare.None, 1 << 20))
            {
                dst.SetLength(size);
                foreach (var (offset, length) in ranges)
                {
                    long done = 0;
                    var useMirror = r2Failed && mirrorFast;
                    for (int attempt = 1; done < length; attempt++)
                    {
                        var url = useMirror ? mirror : r2;
                        try
                        {
                            using (var req = new HttpRequestMessage(HttpMethod.Get, url))
                            {
                                req.Headers.Range = new System.Net.Http.Headers.RangeHeaderValue(offset + done, offset + length - 1);
                                HttpResponseMessage answered;
                                using (var wait = new System.Threading.CancellationTokenSource(url == r2 ? R2AnswerTimeout : Api.Http.Timeout))
                                    answered = await Api.Http.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, wait.Token);
                                using (var resp = answered)
                                {
                                    resp.EnsureSuccessStatusCode();
                                    if (resp.StatusCode != System.Net.HttpStatusCode.PartialContent) throw new NotSupportedException("no byte ranges");
                                    dst.Position = offset + done;
                                    using (var src = await resp.Content.ReadAsStreamAsync())
                                        while (done < length)
                                        {
                                            var read = src.ReadAsync(buffer, 0, (int)Math.Min(buffer.Length, length - done));
                                            if (await Task.WhenAny(read, Task.Delay(ReadTimeout)) != read)
                                            {
                                                src.Dispose();
                                                var _ = read.ContinueWith(t => t.Exception, TaskContinuationOptions.OnlyOnFaulted);
                                                throw new StalledException($"nothing received for {ReadTimeout.TotalSeconds:0} s");
                                            }
                                            int n = await read;
                                            if (n == 0) break;
                                            await dst.WriteAsync(buffer, 0, n);
                                            done += n;
                                            got += n;
                                            if (watch.ElapsedMilliseconds - shown < 250) continue;
                                            shown = watch.ElapsedMilliseconds;
                                            report($"{step}{Mb(before + got)} / {Mb(total)} MB · {label}", (double)(before + got) / total);
                                        }
                                }
                            }
                            if (done < length) throw new IOException($"the connection ended at {done / 1e6:0} of {length / 1e6:0} MB");
                        }
                        catch (Exception e) when (e is HttpRequestException || e is TaskCanceledException || e is IOException
                            || e is StalledException || e is ObjectDisposedException)
                        {
                            Log.Write($"download {label} part from {(url == mirror ? "the mirror" : "R2")} (try {attempt}): {e.Message}");
                            if (attempt >= Attempts) throw;
                            if (url == r2) { r2Failed = true; useMirror = true; } else useMirror = false;
                            report($"{step}Connection lost, resuming… · {label}", (double)(before + got) / total);
                            await Task.Delay(TimeSpan.FromSeconds(Math.Min(2 * attempt, 10)));
                        }
                    }
                }
            }
        }

        /// <summary>
        /// A pak rebuilt from the paks already on the disk, like Steam's updates (2026-11-29, the DLC packs' shared files
        /// moved to common paks: the same bytes, nothing to download). Since 2.0.48 any changed pak (release/pakdelta.py):
        /// the manifest file's "assemble" names a recipe: each entry of the new pak is a byte range of a pak the player may
        /// have (any of its sources) or, when no pak has it, of the recipe's small delta file (the only download), then the
        /// index and footer bytes. Here only the plan (the recipe read, the sources checked); null: the file is downloaded.
        /// </summary>
        async Task<RebuildPlan> PrepareRebuild(string root, Dictionary<string, object> f, string label)
        {
            var a = f.Obj("assemble");
            if (a == null) return null;
            try
            {
                var recipePath = Path.Combine(Config.DataDir, "recipes", a.Str("sha256") + ".json");
                if (!File.Exists(recipePath) || Hash.Sha256File(recipePath) != a.Str("sha256"))
                    await Download(a.Str("sha256"), a.Long("size"), recipePath, label);
                var recipe = Json.Parse(File.ReadAllText(recipePath, Encoding.UTF8));
                var sources = recipe.Objs("sources").ToList();
                var ok = new bool[sources.Count];
                var checkedSource = new bool[sources.Count];
                var plan = new List<(int src, long offset, long length)>();
                var rebuildOnly = f.Bool("rebuildOnly");
                var missing = new List<(int at, object[] alts)>();
                foreach (var e in (object[])recipe["entries"])
                {
                    var entry = (object[])e;
                    long length = Convert.ToInt64(entry[0]);
                    var pick = -2;   // -1: the delta file
                    long offset = 0;
                    foreach (var alt in (object[])entry[1])
                    {
                        var pair = (object[])alt;
                        int s = Convert.ToInt32(pair[0]);
                        if (s < 0)
                        {
                            if (recipe.Obj("delta") != null) { pick = -1; offset = Convert.ToInt64(pair[1]); break; }
                            continue;
                        }
                        if (!checkedSource[s])
                        {
                            checkedSource[s] = true;
                            var p = Local(root, sources[s].Str("path"));
                            if (File.Exists(p) && new FileInfo(p).Length == sources[s].Long("size"))
                            {
                                var name = Path.GetFileName(p);
                                var size = sources[s].Long("size");
                                ok[s] = await Task.Run(() => settings.CachedSha256(p, done => report($"Checking {name}", (double)done / size))) == sources[s].Str("sha256");
                            }
                        }
                        if (ok[s]) { pick = s; offset = Convert.ToInt64(pair[1]); break; }
                    }
                    if (pick < -1 && !rebuildOnly) { Log.Write($"rebuild {label}: a part is in none of the paks on this disk, downloaded instead"); return null; }
                    if (pick < -1) missing.Add((plan.Count, (object[])entry[1]));
                    plan.Add((pick, offset, length));
                }
                var paths = sources.Select(s => Local(root, s.Str("path"))).ToList();
                var fetch = new List<(string sha, long size, string path)>();
                // no whole file to download (rebuildOnly): the sources missing here are; each time the one that holds the
                // most of the parts still missing
                while (missing.Count > 0)
                {
                    var best = missing.SelectMany(m => m.alts.Select(x => Convert.ToInt32(((object[])x)[0])).Where(x => x >= 0).Distinct())
                                      .GroupBy(x => x).OrderByDescending(g => g.Count()).Select(g => g.Key).DefaultIfEmpty(-1).First();
                    if (best < 0) throw new Exception("a part is in no pak of the server");
                    var sha = sources[best].Str("sha256");
                    paths[best] = Path.Combine(Config.DataDir, "recipes", sha + ".src");
                    fetch.Add((sha, sources[best].Long("size"), paths[best]));
                    foreach (var m in missing.ToList())
                    {
                        var hit = m.alts.Select(x => (object[])x).FirstOrDefault(x => Convert.ToInt32(x[0]) == best);
                        if (hit == null) continue;
                        plan[m.at] = (best, Convert.ToInt64(hit[1]), plan[m.at].length);
                        missing.Remove(m);
                    }
                }
                var tail = Convert.FromBase64String(recipe.Str("tail"));
                if (plan.Sum(x => x.length) + tail.Length != f.Long("size")) { Log.Write($"rebuild {label}: recipe size mismatch"); return null; }
                var result = new RebuildPlan { Parts = plan, Sources = paths, Tail = tail, Fetch = fetch };
                if (plan.Any(x => x.src < 0))
                {
                    var d = recipe.Obj("delta");
                    result.DeltaSha = d.Str("sha256");
                    result.DeltaSize = d.Long("size");
                    result.DeltaPath = Path.Combine(Config.DataDir, "recipes", result.DeltaSha + ".delta");
                    result.DeltaFetch = result.DeltaSize;
                    // only the delta's byte ranges this disk lacks, when they are a small part of it: the delta also holds the
                    // parts found only in older paks (2.0.61, 2026-12-14: 2.1 GB downloaded for parts under 1 MB)
                    var ranges = new List<(long offset, long length)>();
                    foreach (var p in plan.Where(x => x.src < 0).OrderBy(x => x.offset))
                    {
                        if (ranges.Count > 0 && p.offset - (ranges[ranges.Count - 1].offset + ranges[ranges.Count - 1].length) <= RangeGap)
                            ranges[ranges.Count - 1] = (ranges[ranges.Count - 1].offset, Math.Max(ranges[ranges.Count - 1].offset + ranges[ranges.Count - 1].length, p.offset + p.length) - ranges[ranges.Count - 1].offset);
                        else ranges.Add((p.offset, p.length));
                    }
                    var needed = ranges.Sum(x => x.length);
                    if (needed < result.DeltaSize * 3 / 4 && ranges.Count <= MaxRanges)
                    {
                        result.DeltaRanges = ranges;
                        result.DeltaFetch = needed;
                        result.DeltaPath += ".ranges";
                    }
                }
                Log.Write($"rebuild {label} from {string.Join(", ", plan.Where(x => x.src >= 0).Select(x => x.src).Distinct().Select(s => Path.GetFileName(result.Sources[s])))}"
                          + (result.DeltaPath != null ? $" + {result.DeltaFetch >> 20} MB downloaded" + (result.DeltaRanges != null ? $" ({result.DeltaRanges.Count} part(s) of the {result.DeltaSize >> 20} MB delta)" : "") : "")
                          + (fetch.Count > 0 ? $" + {fetch.Count} missing source(s) downloaded ({fetch.Sum(x => x.size) >> 20} MB)" : ""));
                return result;
            }
            catch (Exception e)
            {
                Log.Write($"rebuild {label} not possible ({e.Message}), downloaded instead");
                return null;
            }
        }

        /// <summary>The pak written from its plan; false (nothing left behind): it is downloaded instead.</summary>
        async Task<bool> Rebuild(RebuildPlan r, Dictionary<string, object> f, string target, string label, long before, long total, Stopwatch watch)
        {
            try
            {
                var expected = f.Long("size");
                long free;
                try { free = new DriveInfo(Path.GetPathRoot(Path.GetFullPath(target))).AvailableFreeSpace; } catch { free = long.MaxValue; }
                if (free < expected + (512L << 20)) { Log.Write($"rebuild {label}: not enough room ({free >> 20} MB free)"); return false; }
                var got = await Task.Run(() =>
                {
                    // background priority (disk, memory, CPU) while it copies GBs: the PC stays usable (2026-11-29: at full
                    // speed, ~350 MB/s, the user's PC lagged)
                    var background = SetThreadPriority(GetCurrentThread(), ThreadModeBackgroundBegin);
                    var streams = new Dictionary<int, FileStream>();
                    var buffer = new byte[4 << 20];
                    long done = 0, shown = -1000;
                    try
                    {
                        using (var sha = System.Security.Cryptography.SHA256.Create())
                        using (var dst = new FileStream(target, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 20))
                        {
                            foreach (var (s, offset, length) in r.Parts)
                            {
                                if (!streams.TryGetValue(s, out var src))
                                    streams[s] = src = new FileStream(s < 0 ? r.DeltaPath : r.Sources[s], FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20, FileOptions.SequentialScan);
                                src.Position = offset;
                                for (long left = length; left > 0;)
                                {
                                    int n = src.Read(buffer, 0, (int)Math.Min(buffer.Length, left));
                                    if (n <= 0) throw new IOException("unexpected end of " + (s < 0 ? "the delta" : Path.GetFileName(r.Sources[s])));
                                    dst.Write(buffer, 0, n);
                                    sha.TransformBlock(buffer, 0, n, null, 0);
                                    left -= n;
                                    done += n;
                                    // inside the copy: one entry can be hundreds of MB
                                    if (watch.ElapsedMilliseconds - shown >= 250)
                                    {
                                        shown = watch.ElapsedMilliseconds;
                                        report($"{step}{(step == "" ? "rebuilding from your files · " : "")}{Mb(before + done)} / {Mb(total)} MB · {label}", (double)(before + done) / total);
                                    }
                                }
                            }
                            dst.Write(r.Tail, 0, r.Tail.Length);
                            sha.TransformFinalBlock(r.Tail, 0, r.Tail.Length);
                            return Hash.Hex(sha.Hash);
                        }
                    }
                    finally
                    {
                        foreach (var st in streams.Values) st.Dispose();
                        if (background) SetThreadPriority(GetCurrentThread(), ThreadModeBackgroundEnd);
                    }
                });
                if (got != f.Str("sha256"))
                {
                    File.Delete(target);
                    Log.Write($"rebuild {label}: checksum mismatch, downloaded instead");
                    return false;
                }
                Log.Write($"rebuilt {label} ({expected >> 20} MB, {(r.DeltaPath != null ? $"{r.DeltaFetch >> 20} MB downloaded" : "nothing downloaded")})");
                if (r.DeltaPath != null) try { File.Delete(r.DeltaPath); } catch (Exception) { }
                foreach (var x in r.Fetch) try { File.Delete(x.path); } catch (Exception) { }
                return true;
            }
            catch (Exception e)
            {
                try { if (File.Exists(target)) File.Delete(target); } catch (Exception) { }
                Log.Write($"rebuild {label} failed ({e.Message}), downloaded instead");
                return false;
            }
        }

        const int ThreadModeBackgroundBegin = 0x00010000, ThreadModeBackgroundEnd = 0x00020000;
        [System.Runtime.InteropServices.DllImport("kernel32.dll")] static extern IntPtr GetCurrentThread();
        [System.Runtime.InteropServices.DllImport("kernel32.dll")] static extern bool SetThreadPriority(IntPtr thread, int priority);

        /// <summary>
        /// A pack's files downloaded while the game runs (the in-game server browser, 2026-11-27): a file that is not there
        /// yet goes in place (the game mounts paks only at its start, it never opens a new one); one already there (in use,
        /// or held read only until the game ends) is never touched: its download stays beside it (.download and its .sha),
        /// and the next PLAY's update finds it complete and moves it in without downloading it again. No exe patch, sound
        /// bank or mods.txt here (PLAY does them). Returns how many files wait for the next PLAY.
        /// </summary>
        public async Task<int> InstallWhileRunning(string root, List<Dictionary<string, object>> todo)
        {
            var total = todo.Sum(f => f.Long("size"));
            long before = 0;
            var deferred = 0;
            var watch = Stopwatch.StartNew();
            foreach (var f in todo)
            {
                var path = Local(root, f.Str("path"));
                var tmp = path + ".download";
                var label = Path.GetFileName(path).Replace("Propnight-WindowsNoEditor_", "");
                var r = await PrepareRebuild(root, f, label);
                var built = false;
                if (r != null)
                {
                    await FetchParts(r, label, before, total, watch);
                    built = await Rebuild(r, f, tmp, label, before, total, watch);
                }
                if (!built)
                {
                    if (f.Bool("rebuildOnly")) throw new Exception($"{label} could not be rebuilt. Try again.");
                    await Download(f.Str("sha256"), f.Long("size"), tmp, label, before, total, watch);
                }
                before += f.Long("size");
                if (File.Exists(path))
                {
                    File.WriteAllText(tmp + ".sha", f.Str("sha256"));   // complete: the next PLAY only checks and moves it
                    deferred++;
                    Log.Write("downloaded while the game runs, put in place at the next PLAY: " + f.Str("path"));
                    continue;
                }
                File.Move(tmp, path);
                settings.RememberSha256(path, f.Str("sha256"));   // checked by Download / Assemble
                Log.Write("installed while the game runs " + f.Str("path"));
            }
            settings.Save();
            return deferred;
        }

        /// <summary>
        /// Sound bank addons (BankAddon): a manifest file "X.bank.ezaddon" makes X.bank from the original bank, kept in
        /// revival-backups. No addon in the manifest any more: the original is put back. A bank that is neither the
        /// original nor the result (another game version) is left alone, logged. Any bank of the game's FMOD folder
        /// (2.0.54; Master.bank only before).
        /// </summary>
        const string BankDir = "Propnight/Content/FMOD/desktop/";
        void ApplyBankAddons(string root)
        {
            var banks = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var f in Manifest.Objs("files"))
            {
                var p = f.Str("path") ?? "";
                if (p.StartsWith(BankDir, StringComparison.OrdinalIgnoreCase) && p.EndsWith(".bank.ezaddon", StringComparison.OrdinalIgnoreCase))
                    banks.Add(p.Substring(0, p.Length - ".ezaddon".Length));
            }
            foreach (var b in BankBackups(root)) banks.Add(BankDir + Path.GetFileName(b));
            foreach (var bank in banks) ApplyBankAddon(root, bank);
        }

        /// <summary>The original banks an addon replaced, kept in revival-backups.</summary>
        static string[] BankBackups(string root)
        {
            var dir = Path.Combine(root, "revival-backups", BankDir.Replace('/', '\\'));
            return Directory.Exists(dir) ? Directory.GetFiles(dir, "*.bank") : new string[0];
        }

        void ApplyBankAddon(string root, string bankPath)
        {
            var name = Path.GetFileName(bankPath);
            var addon = Manifest.Objs("files").FirstOrDefault(f => string.Equals(f.Str("path"), bankPath + ".ezaddon", StringComparison.OrdinalIgnoreCase) && Wanted(f));
            var target = Local(root, bankPath);
            var backup = Path.Combine(root, "revival-backups", bankPath.Replace('/', '\\'));
            if (!File.Exists(target)) return;
            try
            {
                if (addon == null)
                {
                    if (File.Exists(backup) && settings.CachedSha256(target) != settings.CachedSha256(backup))
                    {
                        File.Copy(backup, target, true);
                        settings.CachedSha256(target);
                        Log.Write("sound bank addon: none any more, the original " + name + " put back");
                    }
                    return;
                }
                var addonPath = Local(root, addon.Str("path"));
                if (!File.Exists(addonPath)) return;
                var bytes = File.ReadAllBytes(addonPath);
                var h = BankAddon.Header(bytes, out _);
                var current = settings.CachedSha256(target);
                if (current == h.Str("out_sha256")) return;
                string source;
                if (current == h.Str("base_sha256")) { Backup(root, bankPath); source = target; }
                else if (File.Exists(backup) && settings.CachedSha256(backup) == h.Str("base_sha256")) source = backup;
                else { Log.Write("sound bank addon: " + name + " is not the bank it was made for, left as it is"); return; }
                report("Updating the game sounds…", -1);
                var result = BankAddon.Apply(File.ReadAllBytes(source), bytes);
                var tmp = target + ".download";
                File.WriteAllBytes(tmp, result);
                File.Delete(target);
                File.Move(tmp, target);
                settings.CachedSha256(target);
                settings.Save();
                Log.Write("sound bank addon: " + name + " made from the original (" + result.Length + " bytes)");
            }
            catch (Exception e) { Log.Write("sound bank addon " + name + " failed: " + e.Message); }
        }

        /// <summary>
        /// Optional content (launcher DLC tab). A pack not chosen yet counts as on when its files are
        /// already on disk (installs from before the DLC tab), off otherwise (the 4 GB maps are not
        /// downloaded unless asked for).
        /// </summary>
        /// <returns>true when the one classic maps pack of before the split was installed: its files were deleted, the
        /// three yearly packs are off, the launcher tells the player to pick the ones they want (2026-10-30)</returns>
        public bool DlcDefaults(string root)
        {
            var hadClassic = settings.Dlc.ContainsKey("classic-maps") && settings.DlcOn("classic-maps")
                             && Manifest.Objs("dlc").Any(p => (p.Str("id") ?? "").StartsWith("classic-2"));
            foreach (var pack in Manifest.Objs("dlc"))
            {
                var id = pack.Str("id");
                if (settings.Dlc.ContainsKey(id)) continue;
                // the one classic maps pack of before the split: the yearly packs start off (the player picks them)
                if (id.StartsWith("classic-") && settings.Dlc.ContainsKey("classic-maps"))
                {
                    settings.Dlc[id] = false;
                    Log.Write($"dlc {id}: off (the classic maps pack was split)");
                    continue;
                }
                var files = Manifest.Objs("files").Where(f => f.Str("dlc") == id && !f.ContainsKey("dlcAny")).ToList();
                settings.Dlc[id] = GameInstall.IsGameRoot(root) && files.Count > 0 && files.All(f => File.Exists(Local(root, f.Str("path"))));
                Log.Write($"dlc {id}: {(settings.DlcOn(id) ? "on (already installed)" : "off")}");
            }
            if (Manifest.Objs("dlc").Any(p => (p.Str("id") ?? "").StartsWith("classic-2")) && settings.Dlc.Remove("classic-maps") && hadClassic)
            {
                // the old pack's files go now (never loaded with the new ones): the paks the manifest lists as removed, and
                // the common files of the packs (the selector list) while none is on
                RemoveObsolete(root);
                foreach (var pack in Manifest.Objs("dlc").Where(p => (p.Str("id") ?? "").StartsWith("classic-")))
                    RemoveDlc(root, pack.Str("id"));
                settings.Save();
                return true;
            }
            settings.Save();
            return false;
        }

        /// <summary>The packs a manifest file belongs to (any of them installs it): "dlcAny", else "dlc"; none for the base files.</summary>
        public static List<string> PacksOf(Dictionary<string, object> f)
        {
            var any = f.Strs("dlcAny").ToList();
            if (any.Count > 0) return any;
            return f.Str("dlc") != null ? new List<string> { f.Str("dlc") } : new List<string>();
        }

        /// <summary>A manifest file this install wants: a base file, or one of a pack turned on.</summary>
        public bool Wanted(Dictionary<string, object> f)
        {
            var packs = PacksOf(f);
            return packs.Count == 0 || packs.Any(settings.DlcOn);
        }

        /// <summary>Deletes the files of an optional pack (they are downloaded again if it is turned back on), except the
        /// ones another pack still on needs (the classic packs' common files).</summary>
        public void RemoveDlc(string root, string id)
        {
            foreach (var f in Manifest.Objs("files").Where(x => PacksOf(x).Contains(id)))
            {
                if (PacksOf(f).Any(p => p != id && settings.DlcOn(p))) continue;
                var path = Local(root, f.Str("path"));
                if (File.Exists(path)) { File.Delete(path); Log.Write("removed " + f.Str("path")); }
            }
        }

        /// <summary>Files of older releases the manifest lists as removed ("removed": the one classic maps DLC's paks,
        /// replaced by the yearly packs' with the same paths inside: never loaded together). Deleted once the update is
        /// in, or before it when the disk lacks room for both (onlyIfShort). Returns the bytes freed.</summary>
        public long RemoveObsolete(string root, long needed = 0, bool onlyIfShort = false)
        {
            var paths = Manifest.Strs("removed").Select(p => Local(root, p)).Where(File.Exists).ToList();
            if (paths.Count == 0) return 0;
            if (onlyIfShort)
            {
                long free;
                try { free = new DriveInfo(Path.GetPathRoot(Path.GetFullPath(root))).AvailableFreeSpace; } catch { return 0; }
                if (free > needed + (1L << 30)) return 0;   // room enough: the old files stay until the new ones are in
                Log.Write($"not enough room for the update ({free >> 20} MB free, {needed >> 20} MB needed): older files removed first");
            }
            long freed = 0;
            foreach (var path in paths)
            {
                try { freed += new FileInfo(path).Length; File.Delete(path); Log.Write("removed (no longer in the release) " + path); }
                catch (Exception e) { Log.Write($"could not remove {path}: {e.Message}"); }
            }
            return freed;
        }

        /// <summary>
        /// Takes the revival out of the game folder: every file of the manifest is put back from
        /// revival-backups when the launcher replaced it (Propnight.exe, the Steam API), deleted
        /// otherwise; then the mods' folders, the relay agent, the mod's work files and the
        /// backups go. Returns the files that could not be restored (no backup).
        /// </summary>
        public List<string> Uninstall(string root)
        {
            var missing = new List<string>();
            var backups = Path.Combine(root, "revival-backups");
            var paths = Manifest.Objs("files").Select(f => f.Str("path")).ToList();
            var exe = Manifest.Obj("exePatch")?.Str("path");
            if (exe != null) paths.Add(exe);
            foreach (var relative in paths.Distinct())
            {
                var path = Local(root, relative);
                var backup = Path.Combine(backups, relative.Replace('/', '\\'));
                if (File.Exists(backup))
                {
                    File.Copy(backup, path, true);
                    Log.Write("restored " + relative);
                }
                else if (relative == exe || relative.EndsWith("steam_api64.dll", StringComparison.OrdinalIgnoreCase))
                {
                    missing.Add(relative);   // no original copy: Steam's "Verify integrity" puts it back
                }
                else if (File.Exists(path))
                {
                    File.Delete(path);
                    Log.Write("removed " + relative);
                }
                settings.HashCache.Remove(path);
            }
            // the sound banks an addon changed (ApplyBankAddons): their originals back, never deleted
            foreach (var bankBackup in BankBackups(root))
            {
                var relative = BankDir + Path.GetFileName(bankBackup);
                var bank = Local(root, relative);
                File.Copy(bankBackup, bank, true);
                settings.HashCache.Remove(bank);
                Log.Write("restored " + relative);
            }
            var win64 = GameInstall.Win64(root);
            foreach (var dir in new[] { @"Mods\PropnightLocalMap", @"Mods\PropnightLoginBypasser", @"Mods\" + GameInstall.AdminMod, "RevivalRelay", "revival-avatars" })
            {
                var full = Path.Combine(win64, dir);
                if (Directory.Exists(full)) Directory.Delete(full, true);
            }
            foreach (var pattern in new[] { "revival-*.txt", "revival-*.jsonl", "UE4SS*.log", "UE4SS_ObjectDump.txt" })
                foreach (var file in Directory.GetFiles(win64, pattern)) File.Delete(file);
            var mods = Path.Combine(win64, "Mods");
            if (Directory.Exists(mods) && !Directory.EnumerateDirectories(mods).Any()) Directory.Delete(mods, true);
            if (missing.Count == 0 && Directory.Exists(backups)) Directory.Delete(backups, true);
            settings.Dlc.Clear();
            settings.Save();
            return missing;
        }

        static string Local(string root, string relative)
        {
            var full = Path.GetFullPath(Path.Combine(root, relative.Replace('/', '\\')));
            if (!full.StartsWith(Path.GetFullPath(root).TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase))
                throw new Exception("Manifest path outside the game folder: " + relative);
            return full;
        }

        /// <summary>A file of the revival itself, never one of the game's: every pak but the game's own (it ships only
        /// Propnight-WindowsNoEditor.pak and .sig), the mods, UE4SS, the relay agent, the sound bank addon.</summary>
        static bool OwnFile(string relative)
        {
            var r = relative.Replace('\\', '/');
            var name = Path.GetFileName(r);
            bool Under(string dir) => r.StartsWith(dir, StringComparison.OrdinalIgnoreCase);
            return (Under("Propnight/Content/Paks/") && !name.Equals("Propnight-WindowsNoEditor.pak", StringComparison.OrdinalIgnoreCase)
                    && !name.Equals("Propnight-WindowsNoEditor.sig", StringComparison.OrdinalIgnoreCase))
                || Under("Propnight/Binaries/Win64/Mods/") || Under("Propnight/Binaries/Win64/RevivalRelay/")
                || new[] { "UE4SS.dll", "UE4SS-settings.ini", "dwmapi.dll" }.Any(n => name.Equals(n, StringComparison.OrdinalIgnoreCase))
                || name.EndsWith(".ezaddon", StringComparison.OrdinalIgnoreCase);
        }

        /// <summary>
        /// Copies older launchers kept in revival-backups of the revival's own files (2026-11-29: 24 GB of old DLC paks on
        /// the user's PC): deleted. The game's own originals (Propnight.exe, the Steam API, Master.bank) stay.
        /// </summary>
        public static void CleanBackups(string root)
        {
            var backups = Path.Combine(root, "revival-backups");
            if (!Directory.Exists(backups)) return;
            long freed = 0;
            int count = 0;
            foreach (var file in Directory.EnumerateFiles(backups, "*", SearchOption.AllDirectories).ToList())
            {
                var relative = file.Substring(backups.Length + 1);
                if (!OwnFile(relative)) continue;
                try { var size = new FileInfo(file).Length; File.Delete(file); freed += size; count++; }
                catch (Exception e) { Log.Write($"backup {relative} not deleted: {e.Message}"); }
            }
            foreach (var dir in Directory.EnumerateDirectories(backups, "*", SearchOption.AllDirectories).OrderByDescending(d => d.Length))
                try { if (!Directory.EnumerateFileSystemEntries(dir).Any()) Directory.Delete(dir); } catch (Exception) { }
            if (count > 0) Log.Write($"revival-backups: {count} copies of the revival's own files deleted ({freed >> 20} MB)");
        }

        void Backup(string root, string relative)
        {
            var path = Local(root, relative);
            var backup = Path.Combine(root, "revival-backups", relative.Replace('/', '\\'));
            if (!File.Exists(path) || File.Exists(backup)) return;
            // the revival's own files are no game file to put back (Uninstall deletes them): no copy of GBs, unseen, on the
            // update (2026-11-29)
            if (OwnFile(relative)) return;
            Directory.CreateDirectory(Path.GetDirectoryName(backup));
            File.Copy(path, backup);
        }

        // the files come from Cloudflare R2, unreachable or throttled in some countries (Russia: the speed drops until the
        // connection dies, 2026-10-14). A download that fails or stalls resumes where it stopped (HTTP Range). R2 stays the
        // source; the API's host mirrors the files (/files/, nginx cache) as a fallback, kept only while it is fast (the
        // user's rule: never a slow VPS download): once R2 failed and the mirror proved fast, the next files start on it.
        // 2026-11-09 (bug 208): R2 answered nothing at all on a PC (requests cancelled at 0 bytes after 30 s; its host has
        // IPv6 addresses, the mirror's has none) and every small file waited 30 s on R2 before the mirror, the button still
        // saying "Verifying" the file before: R2 now has 10 s to answer, and once it failed the small files (whose few
        // seconds never prove the mirror fast) go straight to the mirror.
        static bool r2Failed, mirrorFast;
        static readonly TimeSpan R2AnswerTimeout = TimeSpan.FromSeconds(10);
        const long SmallFile = 16_000_000;
        const double MirrorMinBytesPerSecond = 10e6 / 8;   // 10 Mbit/s, measured over its first MirrorProbe
        static readonly TimeSpan MirrorProbe = TimeSpan.FromSeconds(8);
        const int Attempts = 10;   // in a row without any progress (a try that got further starts the count again)
        const long StallBytes = 256 * 1024;                          // less than this in StallWindow: stalled
        static readonly TimeSpan StallWindow = TimeSpan.FromSeconds(20);
        static readonly TimeSpan ReadTimeout = TimeSpan.FromSeconds(30);   // nothing at all for this long: stalled

        class StalledException : Exception { public StalledException(string m) : base(m) { } }
        class SlowMirrorException : StalledException { public SlowMirrorException(string m) : base(m) { } }

        /// <summary>before / total / watch: the bytes and time of the whole update this file is part of.</summary>
        async Task Download(string sha, long size, string target, string label, long before = 0, long total = 0, Stopwatch watch = null)
        {
            if (total <= 0) total = size;
            watch = watch ?? Stopwatch.StartNew();
            Directory.CreateDirectory(Path.GetDirectoryName(target));
            var r2 = Manifest.Str("filesUrl") + sha;
            var mirror = Config.Api + "/files/" + sha;
            long done = 0, shown = -1000;
            var buffer = new byte[1 << 20];
            // what an earlier update left of this same file (its SHA-256 in the .sha beside it) goes on from there: on a
            // connection that keeps dropping, the 4 GB classic maps pak started from 0 at each UPDATE click and never ended
            var shaFile = target + ".sha";
            var resume = File.Exists(target) && File.Exists(shaFile) && File.ReadAllText(shaFile).Trim() == sha;
            if (!resume) File.WriteAllText(shaFile, sha);
            using (var dst = new FileStream(target, resume ? FileMode.OpenOrCreate : FileMode.Create, FileAccess.ReadWrite, FileShare.None, 1 << 20))
            {
                if (resume && dst.Length <= size) { done = dst.Length; Log.Write($"download {label}: resuming at {done / 1e6:0}/{size / 1e6:0} MB"); }
                else dst.SetLength(0);
                long resumed = done, lastFailAt = -1;
                int failures = 0;
                var useMirror = r2Failed && (mirrorFast || size <= SmallFile);
                for (int attempt = 1; done < size; attempt++)
                {
                    var url = useMirror ? mirror : r2;
                    try
                    {
                        using (var req = new HttpRequestMessage(HttpMethod.Get, url))
                        {
                            if (done > 0) req.Headers.Range = new System.Net.Http.Headers.RangeHeaderValue(done, null);
                            report($"{step}{Mb(before + done)} / {Mb(total)} MB · {label}", (double)(before + done) / total);
                            HttpResponseMessage answered;
                            using (var wait = new System.Threading.CancellationTokenSource(url == r2 ? R2AnswerTimeout : Api.Http.Timeout))
                                answered = await Api.Http.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, wait.Token);
                            using (var resp = answered)
                            {
                                resp.EnsureSuccessStatusCode();
                                if (done > 0 && resp.StatusCode != System.Net.HttpStatusCode.PartialContent)
                                {
                                    // this source ignored the range: from the start again
                                    dst.SetLength(0);
                                    done = 0;
                                }
                                dst.Position = done;
                                using (var src = await resp.Content.ReadAsStreamAsync())
                                {
                                    var window = Stopwatch.StartNew();
                                    long windowStart = done;
                                    var probe = url == mirror && !mirrorFast ? Stopwatch.StartNew() : null;
                                    long probeStart = done;
                                    while (true)
                                    {
                                        var read = src.ReadAsync(buffer, 0, buffer.Length);
                                        if (await Task.WhenAny(read, Task.Delay(ReadTimeout)) != read)
                                        {
                                            src.Dispose();   // ends the pending read
                                            var _ = read.ContinueWith(t => t.Exception, TaskContinuationOptions.OnlyOnFaulted);
                                            throw new StalledException($"nothing received for {ReadTimeout.TotalSeconds:0} s");
                                        }
                                        int n = await read;
                                        if (n == 0) break;
                                        await dst.WriteAsync(buffer, 0, n);
                                        done += n;
                                        if (probe != null && probe.Elapsed > MirrorProbe)
                                        {
                                            var rate = (done - probeStart) / probe.Elapsed.TotalSeconds;
                                            probe = null;
                                            if (rate < MirrorMinBytesPerSecond) throw new SlowMirrorException($"mirror too slow ({rate * 8 / 1e6:0.0} Mbit/s)");
                                            mirrorFast = true;
                                            Log.Write($"downloads: the mirror is fast ({rate * 8 / 1e6:0} Mbit/s), used while R2 fails");
                                        }
                                        if (window.Elapsed > StallWindow)
                                        {
                                            if (done - windowStart < StallBytes)
                                                throw new StalledException($"{(done - windowStart) / 1024} KB in {StallWindow.TotalSeconds:0} s");
                                            window.Restart();
                                            windowStart = done;
                                        }
                                        if (watch.ElapsedMilliseconds - shown < 250 && done < size) continue;   // 4 refreshes a second
                                        shown = watch.ElapsedMilliseconds;
                                        var now = before + done;
                                        var speed = (now - resumed) / 1e6 / Math.Max(watch.Elapsed.TotalSeconds, 0.1);
                                        var left = speed > 0 ? (total - now) / 1e6 / speed : 0;
                                        var eta = left < 60 ? $"{left:0} s left" : $"{left / 60:0} min left";
                                        // the numbers first: the line is cut on the right when it is too long
                                        report($"{step}{Mb(now)} / {Mb(total)} MB · {speed:0.0} MB/s · {eta} · {label}", (double)now / total);
                                    }
                                }
                            }
                        }
                        if (done < size) throw new IOException($"the connection ended at {done / 1e6:0} of {size / 1e6:0} MB");
                        break;
                    }
                    catch (Exception e) when (e is HttpRequestException || e is TaskCanceledException || e is IOException
                        || e is StalledException || e is ObjectDisposedException)
                    {
                        Log.Write($"download {label} from {(url == mirror ? "the mirror" : "R2")} at {done / 1e6:0}/{size / 1e6:0} MB (try {attempt}): {e.Message}");
                        if (done > lastFailAt) failures = 0;   // this try got further: not stuck
                        lastFailAt = done;
                        if (++failures >= Attempts)
                            throw new Exception($"{label}: the download keeps failing ({e.Message}). Check your connection and press UPDATE again: it goes on where it stopped.");
                        // R2 failed: the mirror for the next try (dropped at once if slow); the mirror failed or was slow: R2 again
                        if (url == r2) { r2Failed = true; useMirror = true; }
                        else { useMirror = false; if (e is SlowMirrorException) mirrorFast = false; }
                        report($"{step}Connection lost, resuming at {Mb(before + done)} MB… · {label}", (double)(before + done) / total);
                        await Task.Delay(TimeSpan.FromSeconds(Math.Min(2 * attempt, 10)));
                    }
                }
            }
            report($"{step}Verifying {label}…", -1);
            var got = await Task.Run(() => Hash.Sha256File(target));
            File.Delete(shaFile);
            if (got != sha) { File.Delete(target); throw new Exception($"{label}: download corrupted (checksum mismatch). Try again."); }
        }

        /// <summary>True when Propnight.exe is not the manifest's patched one yet (it is patched at PLAY, nothing to download).</summary>
        public bool ExePatchPending(string root)
        {
            var p = Manifest.Obj("exePatch");
            if (p == null) return false;
            var exe = Local(root, p.Str("path"));
            return File.Exists(exe) && settings.CachedSha256(exe) != p.Str("patchedSha256");
        }

        void PatchExe(string root)
        {
            var p = Manifest.Obj("exePatch");
            if (p == null) return;
            var exe = Local(root, p.Str("path"));
            var sha = settings.CachedSha256(exe);
            if (sha == p.Str("patchedSha256")) return;
            if (!p.Strs("acceptedSha256").Contains(sha))
                throw new Exception("Your Propnight.exe is not the latest Steam version. Verify the game files in Steam, then try again.");
            report("Patching Propnight.exe…", -1);
            var bytes = File.ReadAllBytes(exe);
            foreach (var patch in p.Objs("patches"))
            {
                int offset = (int)patch.Long("offset");
                var original = Hash.FromHex(patch.Str("original"));
                var replacement = Hash.FromHex(patch.Str("replacement"));
                var current = bytes.Skip(offset).Take(original.Length).ToArray();
                if (!current.SequenceEqual(original) && !current.SequenceEqual(replacement))
                    throw new Exception("Unexpected bytes in Propnight.exe (" + patch.Str("name") + ").");
                replacement.CopyTo(bytes, offset);
            }
            if (Hash.Sha256(bytes) != p.Str("patchedSha256")) throw new Exception("Propnight.exe patch check failed. Nothing was changed.");
            Backup(root, p.Str("path"));
            File.WriteAllBytes(exe + ".download", bytes);
            File.Delete(exe);
            File.Move(exe + ".download", exe);
            settings.CachedSha256(exe);
            Log.Write("Propnight.exe patched");
        }
    }
}

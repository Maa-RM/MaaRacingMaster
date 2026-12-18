using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net.Http;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using MaaRacingMaster.Shell;

namespace MaaRacingMaster.Shell.ContractProbe;

/// <summary>
/// 便携版更新协议合同：用本地目录源驱动正式实现，覆盖
/// 清单校验、来源解析、增量选择、增量失败回退整包、额外文件拒绝与版本排序。
/// 夹具完全在临时目录内构造，不访问网络，也不触碰真实安装树。
/// </summary>
internal static class PortableUpdateProbe
{
    private static readonly JsonSerializerOptions ManifestJson = new()
    {
        WriteIndented = true,
        PropertyNamingPolicy = null,
    };

    public static async Task RunAsync(string[] args)
    {
        _ = args;
        var work = Path.Combine(Path.GetTempPath(),
            "maarm-portable-probe-" + Guid.NewGuid().ToString("N")[..8]);
        Directory.CreateDirectory(work);
        try
        {
            CheckVersionOrdering();
            CheckTreeDigestVector();
            CheckCompatGate();
            CheckStartupReportShape();

            var oldFiles = new Dictionary<string, byte[]>
            {
                ["app/MaaRacingMaster.Shell.exe"] = Encoding.UTF8.GetBytes("shell-old"),
                ["runtime/python/python.exe"] = Encoding.UTF8.GetBytes("python"),
                ["maaracing_master/__init__.py"] = Encoding.UTF8.GetBytes("v1"),
                ["assets/icon.ico"] = Encoding.UTF8.GetBytes("icon"),
                ["remove-me.txt"] = Encoding.UTF8.GetBytes("bye"),
            };
            var newFiles = new Dictionary<string, byte[]>
            {
                ["app/MaaRacingMaster.Shell.exe"] = Encoding.UTF8.GetBytes("shell-new"),
                ["app/New.dll"] = Encoding.UTF8.GetBytes("new"),
                ["runtime/python/python.exe"] = Encoding.UTF8.GetBytes("python"),
                ["maaracing_master/__init__.py"] = Encoding.UTF8.GetBytes("v2"),
                ["assets/icon.ico"] = Encoding.UTF8.GetBytes("icon"),
            };

            var oldRoot = Path.Combine(work, "old");
            var newRoot = Path.Combine(work, "new");
            Materialize(oldRoot, oldFiles);
            Materialize(newRoot, newFiles);

            var oldEntries = Entries(oldFiles);
            var newEntries = Entries(newFiles);
            var payload = newEntries.Values
                .Where(e => !oldEntries.TryGetValue(e.Path, out var old) || old.Sha256 != e.Sha256)
                .Select(e => e.Path)
                .ToList();
            var removed = oldEntries.Keys.Where(path => !newEntries.ContainsKey(path)).ToList();

            var feed = Path.Combine(work, "feed");
            var tag = "v1.2.0";
            var assets = Path.Combine(feed, "assets", tag);
            Directory.CreateDirectory(assets);

            var fullZip = Path.Combine(assets, "MaaRacingMaster-1.2.0-win-x64.zip");
            ZipTree(newRoot, newEntries.Keys, fullZip);
            var deltaZip = Path.Combine(assets, "MaaRacingMaster-1.1.0-to-1.2.0-delta.zip");
            ZipTree(newRoot, payload, deltaZip);

            WriteManifest(feed, tag, oldEntries, newEntries, removed, fullZip, deltaZip);
            File.WriteAllText(Path.Combine(feed, "latest_release.json"),
                JsonSerializer.Serialize(new { tag, version = "1.2.0" }, ManifestJson));

            var endpoints = UpdateSourceCatalog.Parse("probe|" + feed, "probe");
            Program.Check("来源解析（本地目录）", endpoints.Count == 1
                && endpoints[0].Assets.LocalPath.EndsWith(Path.Combine("assets"), StringComparison.OrdinalIgnoreCase),
                $"count={endpoints.Count}");

            var transport = new FileUpdateTransport();
            var client = new UpdateSourceClient(transport, ProbeSigning.PublicKeyPem);
            var marker = await client.FetchMarkerAsync(endpoints[0], "stable", CancellationToken.None);
            Program.Check("版本标记按渠道读取（无 channels 的旧标记对任何渠道生效）",
                marker is not null && marker.Version == "1.2.0", $"marker={marker?.Version}");
            var release = await client.FetchManifestAsync(endpoints[0], marker!, CancellationToken.None);
            Program.Check("版本标记与清单读取（签名通过）", release.Version == "1.2.0"
                && release.Full.Files.Count == newEntries.Count,
                $"version={release.Version} files={release.Full.Files.Count}");

            CheckSignatureChecks(assets);

            await CheckChannelMarkers(work);

            var manifestPath = Path.Combine(assets, "MaaRacingMaster-1.2.0-update.json");
            var broken = File.ReadAllText(manifestPath).Replace("\"app/New.dll\"", "\"../New.dll\"");
            var rejected = false;
            try { UpdateProtocol.Parse(broken); }
            catch (UpdateProtocolException) { rejected = true; }
            Program.Check("清单拒绝越界路径", rejected, "坏路径未被拒绝");

            var stager = new UpdateStager(transport, Path.Combine(work, "cache"));
            var stageA = Path.Combine(work, "stage-a");
            var staged = await stager.StageAsync(release, endpoints[0].Assets, "1.1.0",
                oldRoot, stageA, null, CancellationToken.None);
            Program.Check("基线匹配 → 走直接增量", staged.Mode == StagedUpdate.ModeDelta,
                $"mode={staged.Mode} notes={string.Join("；", staged.Notes)}");
            Program.Check("增量暂存后与目标树逐文件相等",
                UpdateTree.Verify(stageA, release.Full).Count == 0,
                string.Join("；", UpdateTree.Verify(stageA, release.Full)));

            File.WriteAllBytes(deltaZip, new byte[] { 1, 2, 3, 4 });
            var stageB = Path.Combine(work, "stage-b");
            var fallback = await stager.StageAsync(release, endpoints[0].Assets, "1.1.0",
                oldRoot, stageB, null, CancellationToken.None);
            Program.Check("增量损坏 → 回退完整包并完成暂存",
                fallback.Mode == StagedUpdate.ModeFull
                && fallback.Notes.Any(note => note.Contains("完整包", StringComparison.Ordinal))
                && UpdateTree.Verify(stageB, release.Full).Count == 0,
                $"mode={fallback.Mode} notes={string.Join("；", fallback.Notes)}");

            // 没有匹配增量时无法区分「旧发行移除的文件」与玩家文件：用一份不含被移除文件的
            // 干净旧树验证整包路径；带移除文件的旧树由增量用例覆盖（remove 列表允许删除）。
            var cleanOldRoot = Path.Combine(work, "old-clean");
            Materialize(cleanOldRoot,
                oldFiles.Where(kv => kv.Key != "remove-me.txt").ToDictionary(kv => kv.Key, kv => kv.Value));
            var stageC = Path.Combine(work, "stage-c");
            var fullOnly = await stager.StageAsync(release, endpoints[0].Assets, "1.0.0",
                cleanOldRoot, stageC, null, CancellationToken.None);
            Program.Check("无匹配基线 → 直接使用完整包", fullOnly.Mode == StagedUpdate.ModeFull
                && UpdateTree.Verify(stageC, release.Full).Count == 0,
                $"mode={fullOnly.Mode}");

            await CheckManifestGateAsync(work, feed, release, cleanOldRoot).ConfigureAwait(false);

            // 正式发行 ZIP 的真实形状：根目录放稳定启动器，程序文件在 program\ 下。
            // 清单以 program\ 为根，暂存只取子树——启动器本身不参与替换。
            var prefixedRoot = Path.Combine(work, "prefixed");
            Materialize(prefixedRoot,
                newFiles.ToDictionary(kv => "program/" + kv.Key, kv => kv.Value));
            Directory.CreateDirectory(prefixedRoot);
            File.WriteAllBytes(Path.Combine(prefixedRoot, "MaaRacingMaster.exe"),
                Encoding.UTF8.GetBytes("launcher"));
            var prefixedTag = "v1.3.0";
            var prefixedAssets = Path.Combine(feed, "assets", prefixedTag);
            Directory.CreateDirectory(prefixedAssets);
            var prefixedZip = Path.Combine(prefixedAssets, "MaaRacingMaster-1.3.0-win-x64.zip");
            var prefixedPaths = newFiles.Keys.Select(path => "program/" + path)
                .Append("MaaRacingMaster.exe");
            ZipTree(prefixedRoot, prefixedPaths, prefixedZip);
            var prefixedManifest = new
            {
                schema = 1,
                tag = prefixedTag,
                version = "1.3.0",
                channel = "stable",
                platform = "win-x64",
                compat = new { layout = "program-v1", launcher_api = UpdateProtocol.SupportedLauncherApi },
                full = new
                {
                    file = Path.GetFileName(prefixedZip),
                    size = new FileInfo(prefixedZip).Length,
                    sha256 = UpdateTree.HashFile(prefixedZip),
                    tree_sha256 = UpdateProtocol.TreeDigest(newEntries.Values),
                    files = newEntries.Values
                        .OrderBy(e => e.Path, UpdateProtocol.Utf8PathComparer.Instance)
                        .Select(e => new object[] { e.Path, e.Size, e.Sha256 })
                        .ToList(),
                },
                deltas = Array.Empty<object>(),
                limits = new { max_delta_ratio = 0.30 },
            };
            var prefixedManifestPath = Path.Combine(prefixedAssets, "MaaRacingMaster-1.3.0-update.json");
            ProbeSigning.WriteSignedManifest(prefixedManifestPath,
                JsonSerializer.Serialize(prefixedManifest, ManifestJson));
            var prefixedRelease = UpdateProtocol.Parse(
                File.ReadAllText(prefixedManifestPath));
            var prefixedStage = Path.Combine(work, "stage-prefixed");
            var prefixedStaged = await new UpdateStager(new FileUpdateTransport(),
                    Path.Combine(work, "cache-prefixed"))
                .StageAsync(prefixedRelease, new Uri(Path.Combine(feed, "assets")), "9.9.9",
                    cleanOldRoot, prefixedStage, null, CancellationToken.None);
            Program.Check("正式包只暂存 program 子树，启动器不进暂存",
                prefixedStaged.Mode == StagedUpdate.ModeFull
                && UpdateTree.Verify(prefixedStage, prefixedRelease.Full).Count == 0
                && !File.Exists(Path.Combine(prefixedStage, "MaaRacingMaster.exe")),
                $"mode={prefixedStaged.Mode} notes={string.Join("；", prefixedStaged.Notes)}");

            // 恢复被故意破坏的增量与清单，再验证「额外文件不阻断增量」。
            // ZIP 重写后字节摘要会变（时间戳），必须按新清单重解析再交给暂存器。
            ZipTree(newRoot, payload, deltaZip);
            WriteManifest(feed, tag, oldEntries, newEntries, removed, fullZip, deltaZip);
            release = UpdateProtocol.Parse(File.ReadAllText(manifestPath));

            File.WriteAllText(Path.Combine(oldRoot, "user-note.txt"), "user data");
            var stageD = Path.Combine(work, "stage-d");
            var withExtra = await stager.StageAsync(release, endpoints[0].Assets, "1.1.0",
                oldRoot, stageD, null, CancellationToken.None);
            Program.Check("额外文件不阻断更新，也不带入新树",
                withExtra.Mode == StagedUpdate.ModeDelta
                && !File.Exists(Path.Combine(stageD, "user-note.txt"))
                && withExtra.Notes.Any(note => note.Contains("发行包之外", StringComparison.Ordinal))
                && UpdateTree.Verify(stageD, release.Full).Count == 0,
                $"mode={withExtra.Mode} notes={string.Join("；", withExtra.Notes)}");
            File.Delete(Path.Combine(oldRoot, "user-note.txt"));

            var modifiedRoot = Path.Combine(work, "old-modified");
            CopyTree(oldRoot, modifiedRoot);
            File.WriteAllText(
                Path.Combine(modifiedRoot, "runtime", "python", "python.exe"), "locally changed");
            var stageE = Path.Combine(work, "stage-e");
            var modified = await stager.StageAsync(release, endpoints[0].Assets, "1.1.0",
                modifiedRoot, stageE, null, CancellationToken.None);
            Program.Check("发行文件被改动 → 弃用增量、整包重建",
                modified.Mode == StagedUpdate.ModeFull
                && modified.Notes.Any(note => note.Contains("基线不一致", StringComparison.Ordinal))
                && UpdateTree.Verify(stageE, release.Full).Count == 0,
                $"mode={modified.Mode} notes={string.Join("；", modified.Notes)}");

            // 协调器接入：同一份本地来源，覆盖检查 → 下载暂存 → 提交交接。
            var installRoot = Path.Combine(work, "install");
            Directory.CreateDirectory(Path.Combine(installRoot, "program"));
            CopyTree(oldRoot, Path.Combine(installRoot, "program"));
            var fakeLauncher = Path.Combine(installRoot, "MaaRacingMaster.exe");
            File.Copy(Environment.ProcessPath!, fakeLauncher, overwrite: true);

            // 离线目录：没有 GitHub 对应物，照样按清单签名放行。
            var offlineCoord = new UpdateCoordinator(
                feedSource: "probe|" + feed,
                installRoot: installRoot,
                currentVersion: "1.1.0",
                initialSource: "probe",
                signingPublicKeyPem: ProbeSigning.PublicKeyPem);
            var offlineSnap = await offlineCoord.CheckAsync().ConfigureAwait(false);
            Program.Check("本地目录来源 → 签名通过，照常可用",
                offlineSnap.Phase == UpdateSnapshot.Available && !offlineSnap.ManualOnly
                && offlineSnap.TargetVersion == "1.2.0",
                $"phase={offlineSnap.Phase} manualOnly={offlineSnap.ManualOnly} error={offlineSnap.Error}");

            // 协调器接入：HTTP 镜像源 → 检查（先验签再解析）→ 下载暂存 → 提交交接。
            using var mirrorServer = new LoopbackFeedServer(feed);
            var applyingFired = false;
            var coordinator = new UpdateCoordinator(
                feedSource: $"cnb|http://127.0.0.1:{mirrorServer.Port}",
                installRoot: installRoot,
                currentVersion: "1.1.0",
                initialSource: "cnb",
                savePreferences: (_, _, _) => { },
                saveDismissedVersion: _ => { },
                saveAutoCheck: _ => { },
                signingPublicKeyPem: ProbeSigning.PublicKeyPem);
            coordinator.ApplyingStarted += () => applyingFired = true;

            var checkedSnapshot = await coordinator.CheckAsync();
            Program.Check("协调器便携检查 → available",
                checkedSnapshot.Phase == UpdateSnapshot.Available
                && checkedSnapshot.TargetVersion == "1.2.0"
                && checkedSnapshot.Managed,
                $"phase={checkedSnapshot.Phase} target={checkedSnapshot.TargetVersion} managed={checkedSnapshot.Managed}");

            await coordinator.StartDownloadAsync(checkedSnapshot.Revision);
            var ready = await WaitForPhaseAsync(coordinator, UpdateSnapshot.Ready,
                TimeSpan.FromSeconds(30));
            Program.Check("协调器下载 → ready 且暂存树等价",
                ready.Phase == UpdateSnapshot.Ready
                && UpdateTree.Verify(UpdateLauncher.StagingPath(installRoot), release.Full).Count == 0,
                $"phase={ready.Phase} error={ready.Error}");
            // 检查阶段取清单时同步取同名 .sig；下载阶段复用已验证的清单，不再重复取。
            Program.Check("检查阶段请求了清单与同名签名文件",
                mirrorServer.Paths.Any(p => p.EndsWith(UpdateSignature.SignatureSuffix, StringComparison.Ordinal)),
                $"paths={string.Join(",", mirrorServer.Paths)}");
            // 增量必须真跑到：增量验证失败会静默回退整包，这条断言确保增量路径确实执行过。
            var deltaName = release.AvailableDeltas.Count > 0 ? release.AvailableDeltas[0].File : null;
            Program.Check("下载阶段真的取用增量资产（不是静默回退整包）",
                deltaName is not null
                && mirrorServer.Paths.Any(p => p.EndsWith(deltaName, StringComparison.Ordinal)),
                $"delta={deltaName} paths={string.Join(",", mirrorServer.Paths)}");

            // 安装前的本地差异：程序目录里的玩家文件必须被识别；首版没有已装清单，
            // 只能报额外文件（BaselineKnown=false），不能假装识别了被改过的官方文件。
            File.WriteAllText(Path.Combine(installRoot, "program", "user-note.txt"), "mine");
            // 没有基线时，「本版移除的官方文件」与「玩家文件」无法区分，两个都会报成额外文件——
            // 这正是把已装清单留到下一次更新的理由。
            var inspect = await coordinator.InspectLocalChangesAsync();
            Program.Check("安装前识别额外文件（无基线时含发行包移除的文件）",
                inspect is not null && inspect.ExtraFiles == 2 && inspect.ModifiedFiles == 0
                && !inspect.BaselineKnown && inspect.Sample.Contains("user-note.txt"),
                inspect is null
                    ? "null"
                    : $"extra={inspect.ExtraFiles} modified={inspect.ModifiedFiles} baseline={inspect.BaselineKnown}");

            // 有已装清单时能识别「被改过的官方文件」：写入上一版基线并改一个官方文件。
            var installedPath = UpdateLauncher.InstalledManifestPath(installRoot);
            Directory.CreateDirectory(Path.GetDirectoryName(installedPath)!);
            var oldRelease = new UpdateRelease(1, "v1.1.0", "1.1.0", "stable", "win-x64",
                new UpdateCompat(UpdateProtocol.SupportedLayout, UpdateProtocol.SupportedLauncherApi),
                new UpdateFull("MaaRacingMaster-1.1.0-win-x64.zip", 1, new string('a', 64),
                    UpdateProtocol.TreeDigest(oldEntries.Values), oldEntries.Values.ToList()),
                Array.Empty<UpdateDelta>(), null);
            File.WriteAllText(installedPath, UpdateProtocol.Serialize(oldRelease));
            File.WriteAllText(
                Path.Combine(installRoot, "program", "runtime", "python", "python.exe"),
                "locally changed");
            var inspectBaseline = await coordinator.InspectLocalChangesAsync();
            Program.Check("有基线时识别被改过的官方文件",
                inspectBaseline is not null && inspectBaseline.BaselineKnown
                && inspectBaseline.ModifiedFiles == 1
                && inspectBaseline.Sample.Contains("runtime/python/python.exe"),
                inspectBaseline is null
                    ? "null"
                    : $"modified={inspectBaseline.ModifiedFiles} baseline={inspectBaseline.BaselineKnown}");

            // 备份落到「用户数据目录」而不是安装目录：只在本进程内改 APPDATA 指向临时目录。
            var appData = Path.Combine(work, "appdata");
            Environment.SetEnvironmentVariable("APPDATA", appData);

            var applied = await coordinator.ApplyAsync(backupExtras: true);
            var txPath = UpdateLauncher.TransactionPath(installRoot);
            Program.Check("协调器提交 → applying 且事务文件就绪",
                applied.Phase == UpdateSnapshot.Applying
                && applyingFired
                && File.Exists(txPath)
                && File.ReadAllText(txPath).Contains("target=1.2.0", StringComparison.Ordinal),
                $"phase={applied.Phase} error={applied.Error} fired={applyingFired}");
            Program.Check("选择备份后本地文件复制到用户数据目录",
                File.Exists(Path.Combine(appData, "MaaRacingMaster", "data", "_update_backup",
                    "1.1.0", "user-note.txt")),
                Path.Combine(appData, "MaaRacingMaster", "data", "_update_backup", "1.1.0"));
            Program.Check("交接写入启动汇报与清单副本",
                File.Exists(UpdateLauncher.PendingReportPath(installRoot))
                && File.Exists(UpdateLauncher.PendingManifestPath(installRoot)),
                UpdateLauncher.PendingReportPath(installRoot));
        }
        finally
        {
            try { Directory.Delete(work, recursive: true); } catch { /* 临时目录清理失败不影响结论 */ }
        }
    }

    private static void CheckVersionOrdering()
    {
        Program.Check("版本排序：0.32.2-dev.2 < 0.32.3-dev.1",
            SemanticVersion.Parse("0.32.2-dev.2").CompareTo(SemanticVersion.Parse("0.32.3-dev.1")) < 0, "");
        Program.Check("版本排序：dev.9 < dev.10",
            SemanticVersion.Parse("0.32.3-dev.9").CompareTo(SemanticVersion.Parse("0.32.3-dev.10")) < 0, "");
        Program.Check("版本排序：正式版高于同号预发布",
            SemanticVersion.Parse("0.32.3").CompareTo(SemanticVersion.Parse("0.32.3-dev.1")) > 0, "");
    }

    private static void CheckTreeDigestVector()
    {
        var entries = new List<UpdateFileEntry>
        {
            new("a.txt", 6, Sha(Encoding.UTF8.GetBytes("hello\n"))),
            new("lib/b.bin", 3, Sha(new byte[] { 0, 1, 2 })),
        };
        Program.Check("树摘要跨语言向量",
            UpdateProtocol.TreeDigest(entries) ==
            "bd9f746716f48e74ae8c7f97dc10566de195d3e92daae999dfd722b19a3de05f",
            UpdateProtocol.TreeDigest(entries));
    }

    private static void CheckStartupReportShape()
    {
        // 前端按 snake_case 读取；默认序列化输出 PascalCase 会让回滚被当成成功显示
        // （vundefined），这里锁住线上实际写出的字段名。
        var json = JsonSerializer.Serialize(new UpdateLauncher.StartupUpdateReport(
            "installed", "1.2.0", "delta", 1024, "probe", ""));
        Program.Check("启动汇报字段名为 snake_case",
            json.Contains("\"outcome\"", StringComparison.Ordinal)
            && json.Contains("\"version\"", StringComparison.Ordinal)
            && json.Contains("\"bytes\"", StringComparison.Ordinal),
            json);
    }

    private static void CheckCompatGate()
    {
        var hash = new string('a', 64);
        var baseRelease = new UpdateRelease(1, "v1.0.0", "1.0.0", "stable", "win-x64",
            new UpdateCompat("program-v1", UpdateProtocol.SupportedLauncherApi),
            new UpdateFull("f.zip", 1, hash, hash, Array.Empty<UpdateFileEntry>()),
            Array.Empty<UpdateDelta>(), null);
        Program.Check("兼容闸门：同接口放行", UpdateProtocol.IncompatibleReason(baseRelease) is null, "");

        var newerApi = baseRelease with
        {
            Compat = new UpdateCompat("program-v1", UpdateProtocol.SupportedLauncherApi + 1),
        };
        Program.Check("兼容闸门：要求更高的启动器接口 → 拒绝自动安装",
            UpdateProtocol.IncompatibleReason(newerApi) is not null,
            UpdateProtocol.IncompatibleReason(newerApi) ?? "");

        var otherLayout = baseRelease with { Compat = new UpdateCompat("flat-v0", 1) };
        Program.Check("兼容闸门：不同安装布局 → 拒绝自动安装",
            UpdateProtocol.IncompatibleReason(otherLayout) is not null,
            UpdateProtocol.IncompatibleReason(otherLayout) ?? "");
    }

    /// <summary>
    /// 用真实发布的 ZIP 与清单跑一遍暂存：发行包根目录带启动器、程序文件在 program\ 下，
    /// 这条回归锁住「正式包能通过验树」——发布流程里的 Python 自验不经过客户端代码。
    /// </summary>
    public static void StageRealPackage(string[] args)
    {
        var zip = Option(args, "--zip");
        var manifestPath = Option(args, "--manifest");
        var outDir = Option(args, "--out");
        if (zip is null || manifestPath is null || outDir is null)
        {
            Program.Check("stage 参数齐全", false, "需要 --zip / --manifest / --out");
            return;
        }

        var work = Path.Combine(Path.GetTempPath(),
            "maarm-stage-" + Guid.NewGuid().ToString("N")[..8]);
        try
        {
            var release = UpdateProtocol.Parse(File.ReadAllText(manifestPath));
            var incompatible = UpdateProtocol.IncompatibleReason(release);
            Program.Check("正式清单兼容当前客户端", incompatible is null, incompatible ?? "");

            var assets = Path.Combine(work, "assets", release.Tag);
            Directory.CreateDirectory(assets);
            File.Copy(zip, Path.Combine(assets, Path.GetFileName(zip)), overwrite: true);
            var contentRoot = Path.Combine(work, "current");
            Directory.CreateDirectory(contentRoot);
            if (Directory.Exists(outDir)) Directory.Delete(outDir, recursive: true);

            var stager = new UpdateStager(new FileUpdateTransport(), Path.Combine(work, "cache"));
            var staged = stager.StageAsync(release, new Uri(Path.Combine(work, "assets")),
                    "0.0.0-probe", contentRoot, outDir, null, CancellationToken.None)
                .GetAwaiter().GetResult();
            var problems = UpdateTree.Verify(outDir, release.Full);
            Program.Check("正式 ZIP 可暂存为程序树",
                staged.Mode == StagedUpdate.ModeFull && problems.Count == 0,
                string.Join("；", problems.Take(5)));
            Program.Check("暂存不含包根启动器",
                !File.Exists(Path.Combine(outDir, "MaaRacingMaster.exe")),
                "暂存根出现启动器");
        }
        catch (Exception ex)
        {
            Program.Check("正式 ZIP 暂存", false, ex.Message);
        }
        finally
        {
            try { Directory.Delete(work, recursive: true); } catch { /* 临时目录清理失败不影响结论 */ }
        }
    }

    private static string? Option(string[] args, string name)
    {
        var index = Array.IndexOf(args, name);
        return index >= 0 && index + 1 < args.Length ? args[index + 1] : null;
    }

    /// <summary>签名与两条本地自洽判据：有效签名通过、篡改/缺失/错公钥/畸形签名一律拒绝，
    /// 且验签按原始字节（含中文与 CRLF）进行，不经过字符串重编码。</summary>
    private static void CheckSignatureChecks(string assets)
    {
        var manifestPath = Path.Combine(assets, "MaaRacingMaster-1.2.0-update.json");
        var manifestBytes = File.ReadAllBytes(manifestPath);
        var sigBytes = File.ReadAllBytes(manifestPath + UpdateSignature.SignatureSuffix);

        static bool Rejects(byte[] data, byte[] sig, string? publicKey)
        {
            try
            {
                UpdateSignature.Verify(data, sig, publicKey);
                return false;
            }
            catch (UpdateSignatureException)
            {
                return true;
            }
        }

        var validMessage = "";
        try { UpdateSignature.Verify(manifestBytes, sigBytes, ProbeSigning.PublicKeyPem); }
        catch (Exception ex) { validMessage = ex.Message; }
        Program.Check("清单签名校验：正确签名通过", validMessage.Length == 0, validMessage);

        var prodKeyOk = true;
        try
        {
            using var ec = ECDsa.Create();
            ec.ImportFromPem(UpdateSignature.ProductionPublicKeyPem);
        }
        catch { prodKeyOk = false; }
        Program.Check("内置发布公钥可解析", prodKeyOk, "生产公钥 PEM 无法导入");

        var tampered = (byte[])manifestBytes.Clone();
        tampered[^1] ^= 0x01;
        Program.Check("清单签名校验：改一个字节即拒绝",
            Rejects(tampered, sigBytes, ProbeSigning.PublicKeyPem), "篡改未被拒绝");
        Program.Check("清单签名校验：缺少签名文件即拒绝",
            Rejects(manifestBytes, Array.Empty<byte>(), ProbeSigning.PublicKeyPem), "空签名未被拒绝");
        Program.Check("清单签名校验：公钥不匹配即拒绝",
            Rejects(manifestBytes, sigBytes, ProbeSigning.UnrelatedPublicKeyPem), "错公钥未被拒绝");
        Program.Check("清单签名校验：非法或截断签名即拒绝",
            Rejects(manifestBytes, Encoding.ASCII.GetBytes("not-base64!!"), ProbeSigning.PublicKeyPem)
            && Rejects(manifestBytes,
                Encoding.ASCII.GetBytes(Convert.ToBase64String(new byte[32])),
                ProbeSigning.PublicKeyPem),
            "畸形签名未被拒绝");

        var raw = Encoding.UTF8.GetBytes("{\n  \"notes\": \"中文说明\\r\\n\"\n}\n");
        var rawSig = Encoding.ASCII.GetBytes(Convert.ToBase64String(ProbeSigning.Sign(raw)));
        var rawPassed = true;
        try { UpdateSignature.Verify(raw, rawSig, ProbeSigning.PublicKeyPem); }
        catch { rawPassed = false; }
        Program.Check("清单签名校验：按原始字节（含中文与换行）", rawPassed, "重编码导致验签失败");

        Program.Check("tag 与版本号绑定：v1.2.0 ↔ 1.2.0 通过、错位拒绝",
            UpdateProtocol.TagVersionProblem("v1.2.0", "1.2.0") is null
            && UpdateProtocol.TagVersionProblem("v1.2.0", "1.3.0") is not null
            && UpdateProtocol.TagVersionProblem("1.2.0", "1.2.0") is not null,
            UpdateProtocol.TagVersionProblem("v1.2.0", "1.3.0") ?? "（没有拒绝）");
        Program.Check("渠道自洽：稳定/预发布与版本号格式一致",
            UpdateProtocol.ChannelVersionProblem("stable", "1.2.0") is null
            && UpdateProtocol.ChannelVersionProblem("preview", "1.2.0-dev.1") is null
            && UpdateProtocol.ChannelVersionProblem("stable", "1.2.0-dev.1") is not null
            && UpdateProtocol.ChannelVersionProblem("preview", "1.2.0") is not null,
            UpdateProtocol.ChannelVersionProblem("stable", "1.2.0-dev.1") ?? "（没有拒绝）");
    }

    /// <summary>
    /// 清单签名门禁 + 逐源降级 + 自动检查不清已确认目标：都在协调器这一层验。
    /// 夹具从正式 feed 复制后只改一处；改完不重签即模拟「来源换了清单」。
    /// </summary>
    private static async Task CheckManifestGateAsync(string work, string feed, UpdateRelease release,
                                                     string oldRoot)
    {
        var servers = new List<LoopbackFeedServer>();
        try
        {
            string Mirror(string feedDir, string name)
            {
                var server = new LoopbackFeedServer(feedDir);
                servers.Add(server);
                return $"http://127.0.0.1:{server.Port}";
            }

            UpdateCoordinator Coord(string sourceSpec, string name)
            {
                var install = Path.Combine(work, "gate-" + name);
                Directory.CreateDirectory(Path.Combine(install, "program"));
                CopyTree(oldRoot, Path.Combine(install, "program"));
                File.Copy(Environment.ProcessPath!,
                    Path.Combine(install, "MaaRacingMaster.exe"), overwrite: true);
                return new UpdateCoordinator(
                    feedSource: sourceSpec,
                    installRoot: install,
                    currentVersion: "1.1.0",
                    initialSource: sourceSpec.Contains('|') ? sourceSpec.Split('|')[0] : "cnb",
                    savePreferences: (_, _, _) => { },
                    saveDismissedVersion: _ => { },
                    saveAutoCheck: _ => { },
                    signingPublicKeyPem: ProbeSigning.PublicKeyPem);
            }

            string CopyFeed(string name)
            {
                var dir = Path.Combine(work, "gate-feed-" + name);
                CopyTree(feed, dir);
                return dir;
            }

            string ManifestOf(string feedDir, string version)
                => Path.Combine(feedDir, "assets", "v" + version,
                                $"MaaRacingMaster-{version}-update.json");

            // ① 来源改写清单（把 full.file 指向另一份资产）但不重签 → 验签失败，只给手动下载。
            var tamperFeed = CopyFeed("tamper");
            var tamperManifest = ManifestOf(tamperFeed, release.Version);
            var tamperText = File.ReadAllText(tamperManifest)
                .Replace($"\"file\": \"{release.Full.File}\"",
                         $"\"file\": \"MaaRacingMaster-{release.Version}-win-x64-alt.zip\"");
            File.WriteAllText(tamperManifest, tamperText);
            var tamperSnap = await Coord($"cnb|{Mirror(tamperFeed, "tamper")}", "tamper")
                .CheckAsync().ConfigureAwait(false);
            Program.Check("来源改写清单未重签 → 拒绝一键升级并降为手动下载",
                tamperSnap.Phase == UpdateSnapshot.Idle && tamperSnap.ManualOnly
                && (tamperSnap.Error ?? "").Contains("签名", StringComparison.Ordinal),
                $"phase={tamperSnap.Phase} manualOnly={tamperSnap.ManualOnly} error={tamperSnap.Error}");

            // ② 清单自称的版本与版本标记不一致（重签后仍由协议拦下）→ 拒绝并说明原因。
            var tagVerFeed = CopyFeed("tagver");
            var tagVerManifest = ManifestOf(tagVerFeed, release.Version);
            File.WriteAllText(tagVerManifest,
                File.ReadAllText(tagVerManifest)
                    .Replace($"\"version\": \"{release.Version}\"",
                             $"\"version\": \"{release.Version}.9\""));
            ProbeSigning.SignExistingManifest(tagVerManifest);
            var tagVerSnap = await Coord($"cnb|{Mirror(tagVerFeed, "tagver")}", "tagver")
                .CheckAsync().ConfigureAwait(false);
            Program.Check("清单版本与版本标记不成对 → 拒绝并说明原因",
                tagVerSnap.Phase == UpdateSnapshot.Idle
                && (tagVerSnap.Error ?? "").Contains("不一致", StringComparison.Ordinal),
                $"phase={tagVerSnap.Phase} error={tagVerSnap.Error}");

            // ③ 清单渠道与选定渠道不符（重签后仍由协议拦下）→ 拒绝。
            var channelFeed = CopyFeed("channel");
            var channelManifest = ManifestOf(channelFeed, release.Version);
            File.WriteAllText(channelManifest,
                File.ReadAllText(channelManifest)
                    .Replace("\"channel\": \"stable\"", "\"channel\": \"preview\""));
            ProbeSigning.SignExistingManifest(channelManifest);
            var channelSnap = await Coord($"cnb|{Mirror(channelFeed, "channel")}", "channel")
                .CheckAsync().ConfigureAwait(false);
            Program.Check("清单渠道与所选渠道不符 → 拒绝并说明原因",
                channelSnap.Phase == UpdateSnapshot.Idle
                && (channelSnap.Error ?? "").Contains("渠道不符", StringComparison.Ordinal),
                $"phase={channelSnap.Phase} error={channelSnap.Error}");

            // ④ 一个来源的高版本签名无效，不许遮蔽另一来源可装的版本（逐源降级）。
            var shadowFeed = CopyFeed("shadow");
            var shadowVersion = "1.3.0";
            var shadowManifest = ManifestOf(shadowFeed, shadowVersion);
            Directory.CreateDirectory(Path.GetDirectoryName(shadowManifest)!);
            File.WriteAllText(shadowManifest,
                File.ReadAllText(ManifestOf(shadowFeed, release.Version))
                    .Replace($"\"tag\": \"{release.Tag}\"", $"\"tag\": \"v{shadowVersion}\"")
                    .Replace($"\"version\": \"{release.Version}\"", $"\"version\": \"{shadowVersion}\""));
            // 不写 1.3.0 的 .sig → 该源签名缺失；另一源 1.2.0 签名有效。
            var shadowMarker = Path.Combine(shadowFeed, "latest_release.json");
            File.WriteAllText(shadowMarker,
                File.ReadAllText(shadowMarker)
                    .Replace($"\"tag\": \"{release.Tag}\"", $"\"tag\": \"v{shadowVersion}\"")
                    .Replace($"\"version\": \"{release.Version}\"", $"\"version\": \"{shadowVersion}\""));
            var shadowSnap = await Coord(
                    $"cnb|{Mirror(shadowFeed, "shadow")}\ngithub|{Mirror(feed, "shadow-gh")}", "shadow")
                .CheckAsync().ConfigureAwait(false);
            Program.Check("一源高版本签名缺失 → 只降级该源，另一源的可装版本仍可用",
                shadowSnap.Phase == UpdateSnapshot.Available
                && shadowSnap.TargetVersion == release.Version,
                $"phase={shadowSnap.Phase} target={shadowSnap.TargetVersion} error={shadowSnap.Error}");

            // ⑤ 自动检查遇签名异常不清掉已确认的目标；手动检查才如实退回手动下载。
            var flakyFeed = CopyFeed("flaky");
            var flaky = Coord($"cnb|{Mirror(flakyFeed, "flaky")}", "flaky");
            var first = await flaky.CheckAsync().ConfigureAwait(false);
            File.Delete(ManifestOf(flakyFeed, release.Version) + UpdateSignature.SignatureSuffix);
            var autoAfter = await flaky.CheckAsync(UpdateCheckTrigger.Auto).ConfigureAwait(false);
            Program.Check("自动检查遇签名缺失 → 保留已确认的可升级目标",
                first.Phase == UpdateSnapshot.Available
                && autoAfter.Phase == UpdateSnapshot.Available
                && autoAfter.TargetVersion == release.Version,
                $"first={first.Phase} auto={autoAfter.Phase}/{autoAfter.TargetVersion} error={autoAfter.Error}");
            var manualAfter = await flaky.CheckAsync().ConfigureAwait(false);
            Program.Check("手动检查遇签名缺失 → 如实退回手动下载入口",
                manualAfter.Phase == UpdateSnapshot.Idle && manualAfter.ManualOnly
                && (manualAfter.Error ?? "").Length > 0,
                $"phase={manualAfter.Phase} manualOnly={manualAfter.ManualOnly} error={manualAfter.Error}");
        }
        finally
        {
            foreach (var server in servers) server.Dispose();
        }
    }

    /// <summary>回环 HTTP 源：把探针夹具目录按「根下 latest_release.json + assets/tag/文件」对外提供。</summary>
    private sealed class LoopbackFeedServer : IDisposable
    {
        private readonly TcpListener _listener;
        private readonly CancellationTokenSource _cts = new();
        private readonly string _feedRoot;

        public LoopbackFeedServer(string feedRoot)
        {
            _feedRoot = feedRoot;
            _listener = new TcpListener(System.Net.IPAddress.Loopback, 0);
            _listener.Start();
            Port = ((System.Net.IPEndPoint)_listener.LocalEndpoint).Port;
            _ = AcceptLoopAsync();
        }

        public int Port { get; }

        /// <summary>收到过的请求路径：用来证明下载阶段真的取了哪个资产（增量还是整包）。</summary>
        public IReadOnlyCollection<string> Paths => _paths.ToArray();

        private readonly System.Collections.Concurrent.ConcurrentQueue<string> _paths = new();

        private async Task AcceptLoopAsync()
        {
            while (!_cts.IsCancellationRequested)
            {
                TcpClient client;
                try { client = await _listener.AcceptTcpClientAsync().WaitAsync(_cts.Token); }
                catch { break; }
                _ = HandleAsync(client);
            }
        }

        private async Task HandleAsync(TcpClient client)
        {
            try
            {
                using var _ = client;
                var stream = client.GetStream();
                var head = new byte[4096];
                var n = await stream.ReadAsync(head, _cts.Token);
                var text = System.Text.Encoding.ASCII.GetString(head, 0, n);
                var m0 = text.IndexOf(' ') + 1;
                var m1 = m0 > 0 ? text.IndexOf(' ', m0) : -1;
                var path = m1 > m0 ? text[m0..m1] : "/";
                _paths.Enqueue(path);

                byte[]? body = null;
                if (path.TrimEnd('/') == "/latest_release.json")
                {
                    body = await File.ReadAllBytesAsync(
                        Path.Combine(_feedRoot, "latest_release.json"), _cts.Token);
                }
                else
                {
                    var rel = path.TrimStart('/');
                    var asset = Path.GetFullPath(Path.Combine(_feedRoot, "assets", rel));
                    var assetsRoot = Path.GetFullPath(Path.Combine(_feedRoot, "assets"));
                    if (asset.StartsWith(assetsRoot, StringComparison.OrdinalIgnoreCase)
                        && File.Exists(asset))
                    {
                        body = await File.ReadAllBytesAsync(asset, _cts.Token);
                    }
                }

                if (body is null)
                {
                    await stream.WriteAsync(System.Text.Encoding.ASCII.GetBytes(
                        "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"),
                        _cts.Token);
                    return;
                }
                await stream.WriteAsync(System.Text.Encoding.ASCII.GetBytes(
                    $"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream"
                    + $"\r\nContent-Length: {body.Length}\r\nConnection: close\r\n\r\n"),
                    _cts.Token);
                await stream.WriteAsync(body, _cts.Token);
            }
            catch { /* 客户端断开不影响结论 */ }
        }

        public void Dispose()
        {
            _cts.Cancel();
            try { _listener.Stop(); } catch { /* 已停止 */ }
        }
    }

    private static async Task CheckChannelMarkers(string work)
    {
        var root = Path.Combine(work, "markers");
        Directory.CreateDirectory(root);
        var markerPath = Path.Combine(root, "latest_release.json");
        File.WriteAllText(markerPath, JsonSerializer.Serialize(new
        {
            tag = "v2.0.0-dev.1",
            version = "2.0.0-dev.1",
            channels = new
            {
                stable = new { tag = "v1.0.0", version = "1.0.0" },
                preview = new { tag = "v2.0.0-dev.1", version = "2.0.0-dev.1" },
            },
        }, ManifestJson));

        var endpoint = new UpdateSourceEndpoint("probe", new Uri(markerPath),
            new Uri(Path.Combine(root, "assets")));
        var client = new UpdateSourceClient(new FileUpdateTransport());
        var stable = await client.FetchMarkerAsync(endpoint, "stable", CancellationToken.None);
        var preview = await client.FetchMarkerAsync(endpoint, "preview", CancellationToken.None);
        var missing = await client.FetchMarkerAsync(endpoint, "nightly", CancellationToken.None);
        Program.Check("分渠道标记：各渠道取自己的版本，未声明渠道不回退顶层",
            stable?.Version == "1.0.0" && preview?.Version == "2.0.0-dev.1" && missing is null,
            $"stable={stable?.Version} preview={preview?.Version} nightly={missing?.Version}");
    }

    private static void WriteManifest(string feed, string tag,
                                      IReadOnlyDictionary<string, UpdateFileEntry> oldEntries,
                                      IReadOnlyDictionary<string, UpdateFileEntry> newEntries,
                                      IReadOnlyList<string> removed,
                                      string fullZip, string deltaZip)
    {
        var fullEntries = newEntries.Values
            .OrderBy(e => e.Path, UpdateProtocol.Utf8PathComparer.Instance)
            .Select(e => new object[] { e.Path, e.Size, e.Sha256 })
            .ToList();
        var manifest = new
        {
            schema = 1,
            tag,
            version = "1.2.0",
            channel = "stable",
            platform = "win-x64",
            compat = new { layout = "program-v1", launcher_api = UpdateProtocol.SupportedLauncherApi },
            full = new
            {
                file = Path.GetFileName(fullZip),
                size = new FileInfo(fullZip).Length,
                sha256 = UpdateTree.HashFile(fullZip),
                tree_sha256 = UpdateProtocol.TreeDigest(newEntries.Values),
                files = fullEntries,
            },
            deltas = new[]
            {
                new
                {
                    from_version = "1.1.0",
                    from_tree_sha256 = UpdateProtocol.TreeDigest(oldEntries.Values),
                    file = Path.GetFileName(deltaZip),
                    size = new FileInfo(deltaZip).Length,
                    sha256 = UpdateTree.HashFile(deltaZip),
                    tree_sha256 = UpdateProtocol.TreeDigest(newEntries.Values),
                    remove = removed,
                    ratio = 0.01,
                },
            },
            limits = new { max_delta_ratio = 0.30 },
        };
        var assets = Path.Combine(feed, "assets", tag);
        ProbeSigning.WriteSignedManifest(
            Path.Combine(assets, "MaaRacingMaster-1.2.0-update.json"),
            JsonSerializer.Serialize(manifest, ManifestJson));
    }

    private static Dictionary<string, UpdateFileEntry> Entries(Dictionary<string, byte[]> files)
        => files.ToDictionary(kv => kv.Key,
            kv => new UpdateFileEntry(kv.Key, kv.Value.LongLength, Sha(kv.Value)));

    private static void Materialize(string root, Dictionary<string, byte[]> files)
    {
        foreach (var (rel, data) in files)
        {
            var path = Path.Combine(root, rel.Replace('/', Path.DirectorySeparatorChar));
            Directory.CreateDirectory(Path.GetDirectoryName(path)!);
            File.WriteAllBytes(path, data);
        }
    }

    private static void ZipTree(string root, IEnumerable<string> paths, string zipPath)
    {
        if (File.Exists(zipPath)) File.Delete(zipPath);
        using var archive = ZipFile.Open(zipPath, ZipArchiveMode.Create);
        foreach (var rel in paths.OrderBy(p => p, UpdateProtocol.Utf8PathComparer.Instance))
        {
            var entry = archive.CreateEntry(rel, CompressionLevel.Optimal);
            using var output = entry.Open();
            using var input = File.OpenRead(
                Path.Combine(root, rel.Replace('/', Path.DirectorySeparatorChar)));
            input.CopyTo(output);
        }
    }

    private static async Task<UpdateSnapshot> WaitForPhaseAsync(
        UpdateCoordinator coordinator, string phase, TimeSpan timeout)
    {
        var deadline = DateTime.UtcNow + timeout;
        while (DateTime.UtcNow < deadline)
        {
            var snapshot = coordinator.GetStatus();
            if (snapshot.Phase == phase || snapshot.Phase == UpdateSnapshot.Available)
                return snapshot;
            await Task.Delay(200);
        }
        return coordinator.GetStatus();
    }

    private static void CopyTree(string source, string destination)
    {
        foreach (var file in Directory.EnumerateFiles(source, "*", SearchOption.AllDirectories))
        {
            var target = Path.Combine(destination, Path.GetRelativePath(source, file));
            Directory.CreateDirectory(Path.GetDirectoryName(target)!);
            File.Copy(file, target, overwrite: true);
        }
    }

    private static string Sha(byte[] data)
        => Convert.ToHexString(SHA256.HashData(data)).ToLowerInvariant();
}

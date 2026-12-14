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
            var client = new UpdateSourceClient(transport);
            var marker = await client.FetchMarkerAsync(endpoints[0], "stable", CancellationToken.None);
            Program.Check("版本标记按渠道读取（无 channels 的旧标记对任何渠道生效）",
                marker is not null && marker.Version == "1.2.0", $"marker={marker?.Version}");
            var release = await client.FetchManifestAsync(endpoints[0], marker!, CancellationToken.None);
            Program.Check("版本标记与清单读取", release.Version == "1.2.0"
                && release.Full.Files.Count == newEntries.Count,
                $"version={release.Version} files={release.Full.Files.Count}");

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

            await CheckGithubAnchorAsync(work, release, fullZip, tag, cleanOldRoot)
                .ConfigureAwait(false);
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
            File.WriteAllText(prefixedManifestPath,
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

            // 离线目录：没有 GitHub 对应物，检查只给手动入口（不硬接 API）。
            var offlineCoord = new UpdateCoordinator(
                feedSource: "probe|" + feed,
                installRoot: installRoot,
                currentVersion: "1.1.0",
                initialSource: "probe");
            var offlineSnap = await offlineCoord.CheckAsync().ConfigureAwait(false);
            Program.Check("本地目录离线来源 → 手动下载入口",
                offlineSnap.Phase == UpdateSnapshot.Idle && offlineSnap.ManualOnly
                && offlineSnap.TargetVersion == "1.2.0"
                && (offlineSnap.Error ?? "").Contains("离线", StringComparison.Ordinal),
                $"phase={offlineSnap.Phase} manualOnly={offlineSnap.ManualOnly} error={offlineSnap.Error}");

            // 协调器接入：HTTP 镜像源 + GitHub 摘要可取 → 检查 → 下载暂存 → 提交交接。
            // 回环 HTTP 服务喂同一份夹具；锚点桩按真实整包摘要返回 GitHub digest。
            using var mirrorServer = new LoopbackFeedServer(feed);
            var anchorTransport = new AnchorDigestStub(Path.Combine(feed, "assets"));
            var applyingFired = false;
            var coordinator = new UpdateCoordinator(
                feedSource: $"cnb|http://127.0.0.1:{mirrorServer.Port}",
                installRoot: installRoot,
                currentVersion: "1.1.0",
                initialSource: "cnb",
                savePreferences: (_, _, _) => { },
                saveDismissedVersion: _ => { },
                saveAutoCheck: _ => { },
                anchorFactory: _ => new UpdateAnchorClient(anchorTransport,
                    new GithubRepo("Maa-RM", "MaaRacingMaster")));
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
            // 检查阶段已经拿到发布详情（含各资产摘要）并缓存：下载阶段不该再问一次 GitHub，
            // 否则一次更新检查要花两次匿名配额，60 次/小时的限额会被无谓地啃掉。
            Program.Check("下载阶段不再向 GitHub 发第二次请求",
                anchorTransport.Requests == 1,
                $"requests={anchorTransport.Requests} tags={string.Join(",", anchorTransport.Tags)}");
            // 增量必须真跑到：桩里少了 delta 的 digest，增量验证会抛错后静默回退整包，
            // 那时这条更新链看上去照样「通过」，其实增量路径一次都没执行。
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

    /// <summary>
    /// GitHub 摘要锚点的合同：拿 GitHub 对同一资产记录的 digest 与本机字节比对。
    /// 全程用桩传输（不出网）：API 响应用固定 JSON，资产从探针自己造的真 ZIP 拷过去。
    /// 边界都按「拒绝自动更新」验，不许静默退化成正信自研清单。
    /// </summary>
    private static async Task CheckGithubAnchorAsync(string work, UpdateRelease release,
                                                     string fullZip, string tag, string contentRoot)
    {
        var githubBase = new Uri("https://github.com/Maa-RM/MaaRacingMaster/releases/download");
        var assetName = release.Full.File;
        var realDigest = UpdateTree.HashFile(fullZip);
        var cache = Path.Combine(work, "anchor-cache");

        static string ApiJson(string tagName, string assetName, string? digest,
                              bool? prerelease = null)
        {
            var asset = digest is null
                ? (object)new { name = assetName, size = 1 }
                : new { name = assetName, size = 1, digest };
            // 真实 API 一定会带 prerelease；缺字段在新契约里等于拒绝（渠道自洽不能靠猜）。
            return JsonSerializer.Serialize(new
            {
                tag_name = tagName,
                prerelease = prerelease ?? tagName.Contains('-'),
                assets = new[] { asset },
            });
        }

        async Task<(bool Threw, string Message, StagedUpdate? Staged)> Stage(
            Uri assetsBase, IUpdateTransport transport, string stageName)
        {
            var stager = new UpdateStager(transport, cache, new UpdateAnchorClient(transport));
            try
            {
                var staged = await stager
                    .StageAsync(release, assetsBase, "1.0.0", contentRoot,
                                Path.Combine(work, stageName), null, CancellationToken.None)
                    .ConfigureAwait(false);
                return (false, "", staged);
            }
            catch (Exception ex)
            {
                return (true, ex.Message, null);
            }
        }

        StubTransport For(Func<Uri, string> strings) => new(strings, _ => fullZip);

        // 1. 命中：GitHub 记录的摘要与下载字节一致 → 放行，且真的按 tag 问了 API。
        var hitTransport = For(_ => ApiJson(tag, assetName, "sha256:" + realDigest));
        var hit = await Stage(githubBase, hitTransport, "anchor-a").ConfigureAwait(false);
        var askedApi = hitTransport.Requests.Any(u => u.Host == "api.github.com"
            && u.AbsolutePath.EndsWith("/releases/tags/" + tag, StringComparison.Ordinal));
        Program.Check("GitHub 摘要一致 → 允许应用（并按 tag 取该版本的发布）",
            !hit.Threw && hit.Staged is not null && askedApi,
            hit.Threw ? hit.Message : $"askedApi={askedApi}");

        // 2. 摘要不符：GitHub 侧说另一个值 → 拒绝应用。
        var mismatch = await Stage(githubBase,
                For(_ => ApiJson(tag, assetName, "sha256:" + new string('0', 64))), "anchor-b")
            .ConfigureAwait(false);
        Program.Check("字节与 GitHub 摘要不符 → 拒绝应用",
            mismatch.Threw && mismatch.Message.Contains("拒绝应用", StringComparison.Ordinal)
            && mismatch.Message.Contains("GitHub", StringComparison.Ordinal), mismatch.Message);

        // 3. 资产没有 digest：老发布/非 GitHub 上传 → 拒绝，并提示可手动确认。
        var noDigest = await Stage(githubBase, For(_ => ApiJson(tag, assetName, null)), "anchor-c")
            .ConfigureAwait(false);
        Program.Check("资产没有 digest → 拒绝并提示手动核对",
            noDigest.Threw && noDigest.Message.Contains("digest", StringComparison.Ordinal)
            && noDigest.Message.Contains("手动", StringComparison.Ordinal), noDigest.Message);

        // 4. 版本与资产对不上：API 回的 tag 不是本次要装的版本 → 拒绝（不拿别的版本的摘要比）。
        var wrongTag = await Stage(githubBase,
                For(_ => ApiJson("v9.9.9", assetName, "sha256:" + realDigest)), "anchor-d")
            .ConfigureAwait(false);
        Program.Check("GitHub 发布 tag 与清单不符 → 拒绝",
            wrongTag.Threw && wrongTag.Message.Contains("不一致", StringComparison.Ordinal),
            wrongTag.Message);

        // 5. API 不可达：拒绝，不退化成只信清单。
        var unreachable = await Stage(githubBase,
                For(_ => throw new HttpRequestException("connection refused")), "anchor-e")
            .ConfigureAwait(false);
        Program.Check("GitHub API 不可达 → 拒绝并提示手动下载",
            unreachable.Threw
            && unreachable.Message.Contains("摘要", StringComparison.Ordinal)
            && unreachable.Message.Contains("手动安装", StringComparison.Ordinal),
            unreachable.Message);

        // 6. 资产名对不上（清单指向的资产在 GitHub 上不存在）→ 拒绝。
        var wrongAsset = await Stage(githubBase,
                For(_ => ApiJson(tag, "别的资产.zip", "sha256:" + realDigest)), "anchor-f")
            .ConfigureAwait(false);
        Program.Check("GitHub 上找不到清单指定的资产 → 拒绝",
            wrongAsset.Threw && wrongAsset.Message.Contains("没有资产", StringComparison.Ordinal),
            wrongAsset.Message);

        // 7. 非 GitHub 来源（本地目录/镜像）：没有锚点可比，但必须**可见**地写进更新说明。
        var localBase = new Uri(Path.Combine(work, "feed", "assets"));
        var unanchored = await Stage(localBase, new FileUpdateTransport(), "anchor-g")
            .ConfigureAwait(false);
        Program.Check("非 GitHub 来源：照常校验清单，但把「没有锚点」写进说明",
            !unanchored.Threw && unanchored.Staged is not null
            && unanchored.Staged.Notes.Any(n => n.Contains("没有 GitHub 侧摘要可核对",
                StringComparison.Ordinal)),
            unanchored.Threw
                ? unanchored.Message
                : string.Join("；", unanchored.Staged?.Notes ?? Array.Empty<string>()));

        // 8. GitHub 形状的来源但没接锚点客户端：直接拒绝（不给自己留不留痕的后门）。
        try
        {
            var bare = new UpdateStager(For(_ => ApiJson(tag, assetName, "sha256:" + realDigest)),
                cache);
            await bare.StageAsync(release, githubBase, "1.0.0", contentRoot,
                    Path.Combine(work, "anchor-h"), null, CancellationToken.None)
                .ConfigureAwait(false);
            Program.Check("GitHub 来源缺锚点客户端 → 拒绝", false, "没有拒绝");
        }
        catch (UpdateProtocolException ex)
        {
            Program.Check("GitHub 来源缺锚点客户端 → 拒绝",
                ex.Message.Contains("没有摘要锚点", StringComparison.Ordinal), ex.Message);
        }

        // 8b. 镜像形状（非 GitHub 主机）的 HTTP 来源同样必须接锚点客户端：缺了直接拒绝，
        // 不给自研清单自证留后门。
        var mirrorBase = new Uri("https://cnb.cool/Maa-RM/MaaRacingMaster/-/releases/download");
        try
        {
            var mirrorBare = new UpdateStager(For(_ => ""), cache);
            await mirrorBare.StageAsync(release, mirrorBase, "1.0.0", contentRoot,
                    Path.Combine(work, "anchor-h2"), null, CancellationToken.None)
                .ConfigureAwait(false);
            Program.Check("镜像 HTTP 来源缺锚点客户端 → 拒绝", false, "没有拒绝");
        }
        catch (UpdateProtocolException ex)
        {
            Program.Check("镜像 HTTP 来源缺锚点客户端 → 拒绝",
                ex.Message.Contains("没有摘要锚点", StringComparison.Ordinal), ex.Message);
        }

        // 7b. 公开类型自己也不许静默放行：接上锚点客户端但解析不到仓库的 HTTP 来源，
        // VerifyAsync 必须抛（只有本地目录才返回「离线」说明文本）。
        try
        {
            var noRepo = new UpdateStager(For(_ => ""), cache, new UpdateAnchorClient(For(_ => "")));
            await noRepo.StageAsync(release, mirrorBase, "1.0.0", contentRoot,
                    Path.Combine(work, "anchor-h3"), null, CancellationToken.None)
                .ConfigureAwait(false);
            Program.Check("锚点客户端解析不到仓库的 HTTP 来源 → 抛错而非放行", false, "没有拒绝");
        }
        catch (UpdateAnchorException ex)
        {
            Program.Check("锚点客户端解析不到仓库的 HTTP 来源 → 抛错而非放行",
                ex.Message.Contains("没有对应的 GitHub 仓库", StringComparison.Ordinal), ex.Message);
        }

        // 9. tag 与 version 必须成对、渠道与 prerelease 不能矛盾：口径本身单测一遍，
        // 免得只靠上面那条「整链跑通」间接覆盖。
        Program.Check("tag 与版本号绑定：v1.2.0 ↔ 1.2.0 通过、错位拒绝",
            UpdateAnchor.TagVersionProblem("v1.2.0", "1.2.0") is null
            && UpdateAnchor.TagVersionProblem("v1.2.0", "1.3.0") is not null
            && UpdateAnchor.TagVersionProblem("1.2.0", "1.2.0") is not null,
            UpdateAnchor.TagVersionProblem("v1.2.0", "1.3.0") ?? "（没有拒绝）");
        Program.Check("渠道自洽：预发布冒充稳定版 / 稳定版标成预发布都拒绝",
            UpdateAnchor.ChannelProblem(false, "stable", "1.2.0") is null
            && UpdateAnchor.ChannelProblem(true, "preview", "1.2.0-dev.1") is null
            && UpdateAnchor.ChannelProblem(true, "stable", "1.2.0") is not null
            && UpdateAnchor.ChannelProblem(false, "preview", "1.2.0-dev.1") is not null
            && UpdateAnchor.ChannelProblem(false, "stable", "1.2.0-dev.1") is not null,
            UpdateAnchor.ChannelProblem(true, "stable", "1.2.0") ?? "（没有拒绝）");
    }

    /// <summary>
    /// 清单自身也要锚定 + 逐源降级 + 自动检查不清已确认目标：都在协调器这一层验。
    /// 夹具一律从正式 feed 复制后只改一处——GitHub 侧摘要取原件的，于是「改清单」这条
    /// 路必须被清单字节比对拦住，而不是靠清单自洽性。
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

            UpdateCoordinator Coord(string sourceSpec, AnchorDigestStub anchor, string name)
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
                    anchorFactory: _ => new UpdateAnchorClient(anchor,
                        new GithubRepo("Maa-RM", "MaaRacingMaster")));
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

            var originalAssets = Path.Combine(feed, "assets");

            // ① 镜像改写清单（把 full.file 指向同发布的另一份资产）：自研校验全过，
            //    但清单原始字节与 GitHub 记录不符 → 只给手动下载。
            var tamperFeed = CopyFeed("tamper");
            var tamperManifest = ManifestOf(tamperFeed, release.Version);
            var tamperText = File.ReadAllText(tamperManifest)
                .Replace($"\"file\": \"{release.Full.File}\"",
                         $"\"file\": \"MaaRacingMaster-{release.Version}-win-x64-alt.zip\"");
            File.WriteAllText(tamperManifest, tamperText);
            var tamperAnchor = new AnchorDigestStub(originalAssets);
            var tamperSnap = await Coord($"cnb|{Mirror(tamperFeed, "tamper")}", tamperAnchor, "tamper")
                .CheckAsync().ConfigureAwait(false);
            Program.Check("镜像改写清单指向另一份合法资产 → 拒绝一键升级（清单字节不符）",
                tamperSnap.Phase == UpdateSnapshot.Idle && tamperSnap.ManualOnly
                && (tamperSnap.Error ?? "").Contains("清单的字节", StringComparison.Ordinal),
                $"phase={tamperSnap.Phase} manualOnly={tamperSnap.ManualOnly} error={tamperSnap.Error}");

            // ② 清单自称的版本与版本标记不一致（tag/版本号不成对的具体形态）→ 拒绝并说明原因。
            var tagVerFeed = CopyFeed("tagver");
            var tagVerManifest = ManifestOf(tagVerFeed, release.Version);
            File.WriteAllText(tagVerManifest,
                File.ReadAllText(tagVerManifest)
                    .Replace($"\"version\": \"{release.Version}\"",
                             $"\"version\": \"{release.Version}.9\""));
            var tagVerSnap = await Coord($"cnb|{Mirror(tagVerFeed, "tagver")}",
                    new AnchorDigestStub(originalAssets), "tagver")
                .CheckAsync().ConfigureAwait(false);
            Program.Check("清单版本与版本标记不成对 → 拒绝并说明原因",
                tagVerSnap.Phase == UpdateSnapshot.Idle
                && (tagVerSnap.Error ?? "").Contains("不一致", StringComparison.Ordinal),
                $"phase={tagVerSnap.Phase} error={tagVerSnap.Error}");

            // ③ 镜像把预发布版冒充稳定版：GitHub 上说 prerelease，清单写 stable → 拒绝。
            var spoofAnchor = new AnchorDigestStub(originalAssets) { ForcePrerelease = true };
            var spoofSnap = await Coord($"cnb|{Mirror(feed, "spoof")}", spoofAnchor, "spoof")
                .CheckAsync().ConfigureAwait(false);
            Program.Check("prerelease 冒充稳定版 → 拒绝一键升级",
                spoofSnap.Phase == UpdateSnapshot.Idle && spoofSnap.ManualOnly
                && (spoofSnap.Error ?? "").Contains("prerelease", StringComparison.Ordinal),
                $"phase={spoofSnap.Phase} manualOnly={spoofSnap.ManualOnly} error={spoofSnap.Error}");

            // ④ 镜像露出的高版本拿不到摘要，不许遮蔽另一来源可装的版本（逐源核，不整体降级）。
            var shadowFeed = CopyFeed("shadow");
            var shadowVersion = "1.3.0";
            var shadowManifest = ManifestOf(shadowFeed, shadowVersion);
            Directory.CreateDirectory(Path.GetDirectoryName(shadowManifest)!);
            File.WriteAllText(shadowManifest,
                File.ReadAllText(ManifestOf(shadowFeed, release.Version))
                    .Replace($"\"tag\": \"{release.Tag}\"", $"\"tag\": \"v{shadowVersion}\"")
                    .Replace($"\"version\": \"{release.Version}\"", $"\"version\": \"{shadowVersion}\""));
            var shadowMarker = Path.Combine(shadowFeed, "latest_release.json");
            File.WriteAllText(shadowMarker,
                File.ReadAllText(shadowMarker)
                    .Replace($"\"tag\": \"{release.Tag}\"", $"\"tag\": \"v{shadowVersion}\"")
                    .Replace($"\"version\": \"{release.Version}\"", $"\"version\": \"{shadowVersion}\""));
            var shadowAnchor = new AnchorDigestStub(originalAssets);
            shadowAnchor.FailTags.Add("v" + shadowVersion);
            var shadowSnap = await Coord(
                    $"cnb|{Mirror(shadowFeed, "shadow")}\ngithub|{Mirror(feed, "shadow-gh")}",
                    shadowAnchor, "shadow")
                .CheckAsync().ConfigureAwait(false);
            Program.Check("镜像高版本拿不到摘要 → 只降级该源，另一源的可装版本仍可用",
                shadowSnap.Phase == UpdateSnapshot.Available
                && shadowSnap.TargetVersion == release.Version,
                $"phase={shadowSnap.Phase} target={shadowSnap.TargetVersion} error={shadowSnap.Error}");

            // ⑤ 自动检查遇限流不清掉已确认的目标；手动检查才如实退回手动下载。
            var flakyAnchor = new AnchorDigestStub(originalAssets);
            var flaky = Coord($"cnb|{Mirror(feed, "flaky")}", flakyAnchor, "flaky");
            var first = await flaky.CheckAsync().ConfigureAwait(false);
            flakyAnchor.Fail = true;
            var autoAfter = await flaky.CheckAsync(UpdateCheckTrigger.Auto).ConfigureAwait(false);
            Program.Check("自动检查遇限流 → 保留已确认的可升级目标",
                first.Phase == UpdateSnapshot.Available
                && autoAfter.Phase == UpdateSnapshot.Available
                && autoAfter.TargetVersion == release.Version,
                $"first={first.Phase} auto={autoAfter.Phase}/{autoAfter.TargetVersion} error={autoAfter.Error}");
            var manualAfter = await flaky.CheckAsync().ConfigureAwait(false);
            Program.Check("手动检查遇限流 → 如实退回手动下载入口",
                manualAfter.Phase == UpdateSnapshot.Idle && manualAfter.ManualOnly
                && (manualAfter.Error ?? "").Length > 0,
                $"phase={manualAfter.Phase} manualOnly={manualAfter.ManualOnly} error={manualAfter.Error}");
        }
        finally
        {
            foreach (var server in servers) server.Dispose();
        }
    }

    /// <summary>探针用的更新传输桩：文本按闭包给，下载一律拷同一份真 ZIP。</summary>
    private sealed class StubTransport : IUpdateTransport
    {
        private readonly Func<Uri, string> _strings;
        private readonly Func<Uri, string> _file;

        public StubTransport(Func<Uri, string> strings, Func<Uri, string> file)
        {
            _strings = strings;
            _file = file;
        }

        public List<Uri> Requests { get; } = new();

        public Task<string> GetStringAsync(Uri uri, CancellationToken cancellationToken)
        {
            Requests.Add(uri);
            return Task.FromResult(_strings(uri));
        }

        public Task DownloadAsync(Uri uri, string destination, IProgress<long>? bytes,
                                  CancellationToken cancellationToken)
        {
            Requests.Add(uri);
            Directory.CreateDirectory(Path.GetDirectoryName(destination)!);
            File.Copy(_file(uri), destination, overwrite: true);
            bytes?.Report(new FileInfo(destination).Length);
            return Task.CompletedTask;
        }
    }

    /// <summary>锚点桩：按 tag 从夹具资产目录现算每个资产的摘要（清单自身、整包、**全部增量**），
    /// 模拟 GitHub 上传时给每个资产算 digest 的行为。少一份资产就会让那条路径静默回退——
    /// 那等于没测到增量，所以这里的资产集合必须与清单声明的一致。</summary>
    private sealed class AnchorDigestStub : IUpdateTransport
    {
        private readonly string _assetsRoot;

        public AnchorDigestStub(string assetsRoot) => _assetsRoot = assetsRoot;

        /// <summary>模拟 GitHub 不可达/限流。</summary>
        public bool Fail { get; set; }

        /// <summary>按 tag 模拟不可达：镜像露出的高版本拿不到摘要时，不许遮蔽另一来源。</summary>
        public HashSet<string> FailTags { get; } = new(StringComparer.Ordinal);

        /// <summary>模拟「GitHub 把该发布标成 prerelease」，与清单渠道对不上。</summary>
        public bool ForcePrerelease { get; set; }

        /// <summary>请求过的 tag（一次检查只该出现一次）。</summary>
        public List<string> Tags { get; } = new();

        public int Requests => Tags.Count;

        public Task<string> GetStringAsync(Uri uri, CancellationToken cancellationToken)
        {
            var tag = uri.Segments.Last().TrimEnd('/');
            Tags.Add(tag);
            if (Fail || FailTags.Contains(tag))
                throw new HttpRequestException("api rate limit exceeded");

            var version = tag.StartsWith("v", StringComparison.OrdinalIgnoreCase) ? tag[1..] : tag;
            var tagDir = Path.Combine(_assetsRoot, tag);
            var manifestName = UpdateSourceCatalog.ManifestName(version);
            var manifestText = File.ReadAllText(Path.Combine(tagDir, manifestName));
            var release = UpdateProtocol.Parse(manifestText);

            var assets = new List<object>
            {
                new
                {
                    name = manifestName,
                    size = manifestText.Length,
                    digest = "sha256:" + UpdateTree.HashText(manifestText),
                },
            };
            void Add(string? file)
            {
                if (string.IsNullOrEmpty(file)) return;
                var path = Path.Combine(tagDir, file);
                if (!File.Exists(path)) return;
                assets.Add(new
                {
                    name = file,
                    size = new FileInfo(path).Length,
                    digest = "sha256:" + UpdateTree.HashFile(path),
                });
            }
            Add(release.Full.File);
            foreach (var delta in release.AvailableDeltas) Add(delta.File);

            var json = JsonSerializer.Serialize(new
            {
                tag_name = tag,
                prerelease = ForcePrerelease || version.Contains('-'),
                assets,
            });
            return Task.FromResult(json);
        }

        public Task DownloadAsync(Uri uri, string destination, IProgress<long>? bytes,
                                  CancellationToken cancellationToken)
            => Task.CompletedTask;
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
        File.WriteAllText(Path.Combine(assets, "MaaRacingMaster-1.2.0-update.json"),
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

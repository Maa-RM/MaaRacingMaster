using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace MaaRacingMaster.Shell;

/// <summary>暂存完成的结果：模式（delta/full）、下载字节数与过程中的说明。</summary>
public sealed record StagedUpdate(UpdateRelease Release, string StageRoot, string Mode,
                                  long DownloadBytes, IReadOnlyList<string> Notes)
{
    public const string ModeDelta = "delta";
    public const string ModeFull = "full";
}

/// <summary>
/// 下载与暂存：把一个已解析、已校验的发布清单落成「完整的候选程序树」。
/// 顺序固定为：对拍本机发行文件（决定增量是否可用）→ 选直接增量或完整包 →
/// 下载并核对资产摘要 → 解包成完整树 → 逐文件对拍目标树。任何一步不满足
/// 都退回完整包；完整包仍不满足则失败，绝不把半成品交给安装交接。
///
/// 摘要核对是**两道**：先比清单里的 sha256（自研清单，与包同源），再比 GitHub 对同一资产
/// 记录的 digest（跨系统锚点，见 <see cref="UpdateAnchor"/>）。后者拿不到就拒绝，不退化成
/// 只信清单——清单与包放在同一台服务器上，一起被换时它自身是自洽的。
///
/// 程序目录只应放发行文件（玩家数据在 %APPDATA%）：目录里多出来的内容不阻断更新、
/// 也不带入新版本，只在说明里列出；旧目录在替换成功前一直保留，需要时仍可取回。
/// 本类不碰运行中的安装树：所有写入都落在暂存目录。
/// </summary>
public sealed class UpdateStager
{
    private readonly IUpdateTransport _transport;
    private readonly string _cacheDir;
    private readonly UpdateAnchorClient? _anchor;

    /// <summary>
    /// <paramref name="anchor"/> 缺省为 null：只允许「来源本来就不是 GitHub」的调用方省掉它
    /// （契约探针与离线演练用本地目录）；来源是 GitHub 时必须给，否则暂存直接拒绝。
    /// </summary>
    public UpdateStager(IUpdateTransport transport, string cacheDir, UpdateAnchorClient? anchor = null)
    {
        _transport = transport;
        _cacheDir = cacheDir;
        _anchor = anchor;
    }

    public async Task<StagedUpdate> StageAsync(UpdateRelease release, Uri assetsBase,
                                               string currentVersion, string contentRoot,
                                               string stageRoot, IProgress<int>? progress,
                                               CancellationToken cancellationToken)
    {
        var incompatible = UpdateProtocol.IncompatibleReason(release);
        if (incompatible is not null)
            throw new UpdateProtocolException($"该版本无法自动安装：{incompatible}");

        var target = release.Full.Files.ToDictionary(f => f.Path, StringComparer.OrdinalIgnoreCase);
        var current = UpdateTree.Scan(contentRoot);
        var delta = release.AvailableDeltas.FirstOrDefault(
            item => SameVersion(item.FromVersion, currentVersion));

        var notes = new List<string>();
        NoteAnchorAvailability(notes, assetsBase);
        // 本版基线 = 目标文件 + 本次发行移除的文件；其余才是「发行包之外」的内容。
        var baselinePaths = new HashSet<string>(target.Keys, StringComparer.OrdinalIgnoreCase);
        foreach (var removed in delta?.RemovedPaths ?? Array.Empty<string>())
            baselinePaths.Add(removed);
        var extras = current.Keys
            .Where(path => !baselinePaths.Contains(path))
            .OrderBy(path => path, UpdateProtocol.Utf8PathComparer.Instance)
            .ToList();
        if (extras.Count > 0)
        {
            notes.Add($"安装目录里有 {extras.Count} 个发行包之外的文件，未带入新版本: "
                      + string.Join("、", extras.Take(5)) + (extras.Count > 5 ? " 等" : ""));
        }

        // 增量基线只对发行文件求树摘要：多出来的文件不参与比较，
        // 免得一个无关文件把本可增量的更新推回整包。
        var managed = current
            .Where(pair => baselinePaths.Contains(pair.Key))
            .ToDictionary(pair => pair.Key, pair => pair.Value, StringComparer.OrdinalIgnoreCase);
        if (delta is not null)
        {
            if (!string.Equals(UpdateTree.Digest(managed), delta.FromTreeSha256,
                    StringComparison.OrdinalIgnoreCase))
            {
                notes.Add("本机发行文件与增量基线不一致，改用完整包");
            }
            else
            {
                try
                {
                    await StageDeltaAsync(release, delta, assetsBase, contentRoot, stageRoot,
                        progress, cancellationToken).ConfigureAwait(false);
                    VerifyStage(release, stageRoot);
                    return new StagedUpdate(release, stageRoot, StagedUpdate.ModeDelta,
                        delta.Size, notes);
                }
                catch (OperationCanceledException)
                {
                    throw;
                }
                catch (Exception ex)
                {
                    notes.Add($"直接增量不可用，改用完整包: {ex.Message}");
                }
            }
        }
        else
        {
            notes.Add("没有匹配本机版本的直接增量，使用完整包");
        }

        await StageFullAsync(release, assetsBase, stageRoot, notes, progress, cancellationToken)
            .ConfigureAwait(false);
        VerifyStage(release, stageRoot);
        return new StagedUpdate(release, stageRoot, StagedUpdate.ModeFull,
            release.Full.Size, notes);
    }

    /// <summary>
    /// 说明这次更新有几道摘要核对：GitHub 来源必须有锚点客户端（缺了直接拒绝，不靠清单
    /// 自证）；别的来源（CNB / 自建源 / 本地目录）没有 GitHub 侧的对应物，把这件事写进
    /// 更新说明——让「少一道校验」是可见的，而不是悄悄降级。
    /// </summary>
    private void NoteAnchorAvailability(List<string> notes, Uri assetsBase)
    {
        if (UpdateAnchor.TryLocate(assetsBase) is not null)
        {
            if (_anchor is null)
            {
                throw new UpdateProtocolException(
                    "更新源是 GitHub 但没有摘要锚点：拒绝自动更新（不能用自研清单自证）");
            }
            return;
        }
        const string marker = "没有 GitHub 侧摘要可核对";
        if (notes.Any(note => note.Contains(marker, StringComparison.Ordinal))) return;
        notes.Add($"更新源 {assetsBase.Host} 不是 GitHub，{marker}"
                  + "（仍按清单摘要校验；镜像/自建源要补这一道，需手工核对校验和）");
    }

    private static bool SameVersion(string left, string right)
    {
        if (SemanticVersion.TryParse(left, out var a) && SemanticVersion.TryParse(right, out var b))
            return a.Equals(b);
        return string.Equals(left.Trim(), right.Trim(), StringComparison.OrdinalIgnoreCase);
    }

    private async Task StageFullAsync(UpdateRelease release, Uri assetsBase, string stageRoot,
                                      List<string> notes, IProgress<int>? progress, CancellationToken ct)
    {
        ResetStage(stageRoot);
        var zipPath = await DownloadVerifiedAsync(
            UpdateSourceCatalog.AssetUri(assetsBase, release.Tag, release.Full.File),
            assetsBase, release.Tag, release.Full.File, release.Full.Size, release.Full.Sha256,
            progress, ct)
            .ConfigureAwait(false);
        ExtractZip(zipPath, stageRoot, release.Full, ct);
        progress?.Report(100);
    }

    private async Task StageDeltaAsync(UpdateRelease release, UpdateDelta delta, Uri assetsBase,
                                       string contentRoot, string stageRoot,
                                       IProgress<int>? progress, CancellationToken ct)
    {
        ResetStage(stageRoot);
        var zipPath = await DownloadVerifiedAsync(
            UpdateSourceCatalog.AssetUri(assetsBase, release.Tag, delta.File),
            assetsBase, release.Tag, delta.File, delta.Size, delta.Sha256, progress, ct)
            .ConfigureAwait(false);

        using var archive = ZipFile.OpenRead(zipPath);
        var payload = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var entry in archive.Entries)
        {
            if (string.IsNullOrEmpty(entry.Name)) continue;
            var rel = UpdateProtocol.NormalizeRel(entry.FullName);
            var problem = UpdateProtocol.ValidatePath(rel);
            if (problem is not null)
                throw new UpdateProtocolException($"增量包路径不合法: {problem}");
            payload.Add(rel);
        }
        var target = release.Full.Files.ToDictionary(f => f.Path, StringComparer.OrdinalIgnoreCase);
        foreach (var rel in payload)
        {
            if (!target.ContainsKey(rel))
                throw new UpdateProtocolException($"增量包含目标清单之外的文件: {rel}");
        }

        // 未变化文件从本机树取（随后统一对拍哈希）：基线缺件即视为增量不可用。
        foreach (var entry in release.Full.Files)
        {
            if (payload.Contains(entry.Path)) continue;
            var source = Path.Combine(contentRoot, entry.Path.Replace('/', Path.DirectorySeparatorChar));
            if (!File.Exists(source))
                throw new UpdateProtocolException($"本机缺少增量依赖的基线文件: {entry.Path}");
            var destination = Path.Combine(stageRoot, entry.Path.Replace('/', Path.DirectorySeparatorChar));
            Directory.CreateDirectory(Path.GetDirectoryName(destination)!);
            File.Copy(source, destination, overwrite: true);
        }

        // 解包变化文件（同名先删，避免残留占位）。
        foreach (var entry in archive.Entries)
        {
            if (string.IsNullOrEmpty(entry.Name)) continue;
            var rel = UpdateProtocol.NormalizeRel(entry.FullName);
            var destination = SafeTarget(stageRoot, rel);
            Directory.CreateDirectory(Path.GetDirectoryName(destination)!);
            if (File.Exists(destination)) File.Delete(destination);
            entry.ExtractToFile(destination, overwrite: false);
            ct.ThrowIfCancellationRequested();
        }

        foreach (var rel in delta.RemovedPaths)
        {
            var destination = SafeTarget(stageRoot, rel);
            if (File.Exists(destination)) File.Delete(destination);
        }
        progress?.Report(100);
    }

    private async Task<string> DownloadVerifiedAsync(Uri relativeOrAbsolute, Uri assetsBase,
                                                     string tag, string fileName,
                                                     long expectedSize, string expectedSha256,
                                                     IProgress<int>? progress, CancellationToken ct)
    {
        if (!relativeOrAbsolute.IsAbsoluteUri)
            throw new UpdateProtocolException("清单资产地址不是绝对地址");
        Directory.CreateDirectory(_cacheDir);
        var destination = Path.Combine(_cacheDir, fileName + ".part");
        if (File.Exists(destination)) File.Delete(destination);

        var meter = progress is null
            ? null
            : new ByteProgress(loaded => progress.Report(
                expectedSize <= 0 ? 0 : (int)Math.Clamp(loaded * 90 / expectedSize, 0, 90)));
        await _transport.DownloadAsync(relativeOrAbsolute, destination, meter, ct)
            .ConfigureAwait(false);

        var info = new FileInfo(destination);
        if (info.Length != expectedSize)
            throw new UpdateProtocolException(
                $"资产大小不符（期望 {expectedSize}，实际 {info.Length}）: {fileName}");
        // 第一道：自研清单里的摘要（与包同源，只证明「包没在这里被改坏」）。
        var actualSha256 = UpdateTree.HashFile(destination);
        if (!string.Equals(actualSha256, expectedSha256, StringComparison.OrdinalIgnoreCase))
            throw new UpdateProtocolException($"资产摘要不符: {fileName}");

        // 第二道：GitHub 对同一资产记录的摘要（跨系统锚点）。拿不到就抛，拒绝应用。
        if (_anchor is not null)
        {
            await _anchor.VerifyAsync(assetsBase, tag, fileName, actualSha256, ct)
                .ConfigureAwait(false);
        }

        var finalPath = Path.Combine(_cacheDir, fileName);
        if (File.Exists(finalPath)) File.Delete(finalPath);
        File.Move(destination, finalPath);
        return finalPath;
    }

    /// <summary>
    /// 解整包时以清单为准裁剪：发行 ZIP 根目录还放着稳定启动器与安装说明，清单只描述
    /// 可替换的程序子树。既能吃下带 <c>program/</c> 前缀的正式包，也能吃下直接平铺的
    /// 旧格式；清单之外的文件一律不进暂存（否则对拍会因多出启动器而失败）。
    /// </summary>
    private static void ExtractZip(string zipPath, string stageRoot, UpdateFull full,
                                   CancellationToken ct)
    {
        var allowed = new HashSet<string>(full.Files.Select(f => f.Path),
            StringComparer.OrdinalIgnoreCase);
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        const string contentPrefix = "program/";
        using var archive = ZipFile.OpenRead(zipPath);
        foreach (var entry in archive.Entries)
        {
            if (string.IsNullOrEmpty(entry.Name)) continue;
            var rel = UpdateProtocol.NormalizeRel(entry.FullName);
            var problem = UpdateProtocol.ValidatePath(rel);
            if (problem is not null)
                throw new UpdateProtocolException($"整包路径不合法: {problem}");

            var target = rel;
            if (!allowed.Contains(target))
            {
                if (!rel.StartsWith(contentPrefix, StringComparison.OrdinalIgnoreCase))
                    continue; // 包根稳定入口等：不属于可替换内容
                target = rel.Substring(contentPrefix.Length);
                if (!allowed.Contains(target)) continue;
            }
            if (!seen.Add(target))
                throw new UpdateProtocolException($"整包含重复文件: {target}");

            var destination = SafeTarget(stageRoot, target);
            Directory.CreateDirectory(Path.GetDirectoryName(destination)!);
            if (File.Exists(destination)) File.Delete(destination);
            entry.ExtractToFile(destination, overwrite: false);
            ct.ThrowIfCancellationRequested();
        }
    }

    private static string SafeTarget(string root, string rel)
    {
        var fullRoot = Path.GetFullPath(root);
        var target = Path.GetFullPath(Path.Combine(fullRoot,
            rel.Replace('/', Path.DirectorySeparatorChar)));
        var relative = Path.GetRelativePath(fullRoot, target);
        if (relative.StartsWith("..", StringComparison.Ordinal) || Path.IsPathRooted(relative))
            throw new UpdateProtocolException($"路径越界，拒绝写入: {rel}");
        return target;
    }

    private static void ResetStage(string stageRoot)
    {
        if (string.IsNullOrWhiteSpace(stageRoot))
            throw new UpdateProtocolException("暂存目录未配置");
        var full = Path.GetFullPath(stageRoot);
        if (Path.GetPathRoot(full)!.TrimEnd('\\', '/').Length == 0
            || full.Length <= Path.GetPathRoot(full)!.Length + 2)
        {
            throw new UpdateProtocolException("暂存目录过于靠上，拒绝清理");
        }
        if (Directory.Exists(full)) Directory.Delete(full, recursive: true);
        Directory.CreateDirectory(full);
    }

    private static void VerifyStage(UpdateRelease release, string stageRoot)
    {
        var errors = UpdateTree.Verify(stageRoot, release.Full);
        if (errors.Count > 0)
            throw new UpdateProtocolException("候选程序树与发布清单不一致: " + string.Join("；", errors));
    }

    /// <summary>把累计字节同步换算成百分比；不用 Progress&lt;T&gt;，避免回调被投递到
    /// 非预期的同步上下文后在下载结束后才到达。</summary>
    private sealed class ByteProgress : IProgress<long>
    {
        private readonly Action<long> _report;
        public ByteProgress(Action<long> report) => _report = report;
        public void Report(long value) => _report(value);
    }
}

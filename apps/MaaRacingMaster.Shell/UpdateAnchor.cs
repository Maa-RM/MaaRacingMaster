using System;
using System.Collections.Generic;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;

namespace MaaRacingMaster.Shell;

/// <summary>
/// GitHub 侧摘要锚点不成立（拿不到、不适用，或与下载到的字节不符）。
/// 消息面向玩家，不含本机路径；出现即意味着「本次自动更新被拒绝」。
/// </summary>
public sealed class UpdateAnchorException : Exception
{
    public UpdateAnchorException(string message) : base(message) { }
}

/// <summary>GitHub 仓库坐标，从资产根反推（而不是另外引用一份配置，免得两处漂移）。</summary>
public sealed record GithubRepo(string Owner, string Name);

/// <summary>
/// 一个 GitHub 发布的摘要视图：tag、是否预发布，以及「资产名 → 原始 digest」。
/// 一次 <c>/releases/tags/{tag}</c> 请求同时服务三件事——核清单自身的字节、核整包/增量的
/// 字节、核渠道与预发布标记是否自相矛盾——所以只取一次、缓存复用。
/// </summary>
public sealed record GithubRelease(string Tag, bool Prerelease,
                                  IReadOnlyDictionary<string, string> Digests);

/// <summary>
/// 更新链的最小完整性锚点：拿 GitHub 对该**同一个资产**记录的摘要，与本机算出的摘要比。
///
/// 为什么需要它：自研清单（<c>MaaRacingMaster-&lt;ver&gt;-update.json</c>）里的 <c>sha256</c> /
/// <c>tree_sha256</c> 与资产包放在同一台服务器上——若服务器或账号被换掉，清单和包会一起
/// 被替换，清单自洽性检查照样通过。GitHub 在**上传时**为每个发布资产计算 sha256 并对外提供
/// （REST：<c>GET /repos/{owner}/{repo}/releases/tags/{tag}</c> 的 <c>assets[].digest</c>，
/// 形如 <c>sha256:&lt;64 位十六进制&gt;</c>；2025-06 起自动生成、不可变），
/// 所以「本地字节 vs GitHub 记录的摘要」是一次**跨系统**的独立核对。
///
/// 能力边界（务必别当成签名）：它挡得住「传输被改」「镜像/自建源上的包被替换」「清单与包
/// 一起被换」。它**挡不住**「GitHub 账号被盗后同时替换资产与 digest」——那种攻击下两边仍然
/// 一致。要挡后者只能做签名体系（发布侧私钥签名 + 客户端内置公钥），本仓库目前不做。
/// 另外：私有仓的 API 需要鉴权，客户端没有令牌，按下面的「拒绝自动更新」处理。
/// </summary>
public static class UpdateAnchor
{
    public const string ApiOrigin = "https://api.github.com";

    /// <summary>GitHub 记录的摘要形式：<c>sha256:</c> + 64 位小写十六进制。</summary>
    private static readonly Regex Sha256Digest = new("^sha256:([0-9a-f]{64})$",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    /// <summary>
    /// 从资产根反推仓库坐标。GitHub 来源的资产根形如
    /// <c>https://github.com/{owner}/{repo}/releases/download</c>（见 <see cref="UpdateSourceCatalog"/>）；
    /// 本地目录、CNB 与自建源返回 null —— 它们没有 GitHub 侧的对应物，谈不上锚点。
    /// </summary>
    public static GithubRepo? TryLocate(Uri assetsBase)
    {
        if (!assetsBase.IsAbsoluteUri) return null;
        if (!assetsBase.Host.Equals("github.com", StringComparison.OrdinalIgnoreCase)) return null;
        var segments = assetsBase.AbsolutePath.Trim('/').Split('/');
        if (segments.Length < 4) return null;
        if (!segments[2].Equals("releases", StringComparison.OrdinalIgnoreCase)
            || !segments[3].Equals("download", StringComparison.OrdinalIgnoreCase)) return null;
        if (segments[0].Length == 0 || segments[1].Length == 0) return null;
        return new GithubRepo(segments[0], segments[1]);
    }

    /// <summary>
    /// 从端点集合里解析本次更新要核对的 GitHub 仓库坐标：优先用所选来源自己的
    /// GitHub 形状地址；选不到时退而取集合里另一个 GitHub 端点（镜像与 GitHub 同源，
    /// 资产是同一批）；都没有返回 null（本地目录等离线来源，谈不上锚点）。
    /// </summary>
    public static GithubRepo? ResolveRepo(IReadOnlyList<UpdateSourceEndpoint> endpoints,
                                          Uri chosenAssets)
    {
        var direct = TryLocate(chosenAssets);
        if (direct is not null) return direct;
        foreach (var endpoint in endpoints)
        {
            var viaOther = TryLocate(endpoint.Assets);
            if (viaOther is not null) return viaOther;
        }
        return null;
    }

    /// <summary>某个 tag 的发布详情（含全部资产与各自 digest）。</summary>
    public static Uri ReleaseUri(GithubRepo repo, string tag)
        => new($"{ApiOrigin}/repos/{Uri.EscapeDataString(repo.Owner)}/{Uri.EscapeDataString(repo.Name)}"
               + $"/releases/tags/{Uri.EscapeDataString(tag)}");

    /// <summary>版本对应的发布 tag 口径（与发布脚本、<c>latest_release.json</c> 一致）。</summary>
    public static string TagForVersion(string version) => "v" + version;

    /// <summary>
    /// tag 与 version 必须成对：`tag` 只能是 `v`+`version`。不绑这条，受控镜像可以给出
    /// `{tag: v0.32.0, version: 9.9.9}` 并配一份「自称 9.9.9」的清单指向旧版的真包——
    /// 摘要全都自洽，人被一路降级装回旧版本。返回 null 表示通过。
    /// </summary>
    public static string? TagVersionProblem(string tag, string version)
    {
        if (string.Equals(tag, TagForVersion(version), StringComparison.Ordinal))
            return null;
        return $"清单的 tag（{tag}）与版本号（{version}）不成对：tag 必须是 v+版本号";
    }

    /// <summary>
    /// 渠道与 GitHub 的预发布标记不能矛盾：`preview` ↔ 版本号带预发布段且 release 标了
    /// prerelease，`stable` ↔ 版本号无预发布段且 release 不是 prerelease。镜像把一份
    /// prerelease 冒充稳定版时，这条会拦下来。返回 null 表示通过。
    /// </summary>
    public static string? ChannelProblem(bool prerelease, string channel, string version)
    {
        // 与发布脚本同口径：构建元数据（+ 之后）不参与渠道判定。
        var core = version.Split('+')[0];
        var previewByVersion = core.Contains('-');
        if (prerelease != previewByVersion)
        {
            return $"该发布在 GitHub 上 prerelease={prerelease},但版本号 {version} "
                   + $"{(previewByVersion ? "带预发布段" : "不带预发布段")}（版本与发布标记对不上）";
        }
        var previewByChannel = string.Equals(channel, UpdateSnapshot.ChannelPreview,
            StringComparison.Ordinal);
        if (previewByChannel != prerelease)
        {
            return $"清单渠道 {channel} 与该发布标记 prerelease={prerelease} 矛盾"
                   + "（不能把预发布版当稳定版推给客户端）";
        }
        return null;
    }

    /// <summary>
    /// 从发布详情里取指定资产的 sha256（小写十六进制）。任何「对不上」都抛异常：
    /// tag 不一致（不能用别的版本的摘要来比）、没有该资产、资产没有 digest、算法不是 sha256。
    /// </summary>
    public static string ParseDigest(string json, string expectedTag, string assetName,
                                     string sourceLabel)
        => RequireDigest(ParseRelease(json, expectedTag, sourceLabel), assetName, sourceLabel);

    /// <summary>
    /// 解析发布详情：核 tag、读 prerelease、收全部资产的原始 digest（键不区分大小写）。
    /// 缺少 <c>prerelease</c> 字段直接拒绝——渠道自洽判据不能靠猜默认值。
    /// </summary>
    public static GithubRelease ParseRelease(string json, string expectedTag, string sourceLabel)
    {
        JsonDocument document;
        try
        {
            document = JsonDocument.Parse(json);
        }
        catch (JsonException ex)
        {
            throw new UpdateAnchorException(
                $"已拒绝本次自动更新：{sourceLabel} 返回的不是合法 JSON（{ex.Message}）");
        }

        using (document)
        {
            var root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
                throw new UpdateAnchorException($"已拒绝本次自动更新：{sourceLabel} 的发布详情不是对象");

            var tagName = root.TryGetProperty("tag_name", out var tagElement)
                          && tagElement.ValueKind == JsonValueKind.String
                ? tagElement.GetString()
                : null;
            if (!string.Equals(tagName, expectedTag, StringComparison.Ordinal))
            {
                throw new UpdateAnchorException(
                    $"已拒绝本次自动更新：{sourceLabel} 上该发布的 tag 是 {tagName ?? "（缺）"}，"
                    + $"与清单要求的 {expectedTag} 不一致（不能用别的版本的摘要来比对）");
            }

            if (!root.TryGetProperty("prerelease", out var preElement)
                || preElement.ValueKind is not (JsonValueKind.True or JsonValueKind.False))
            {
                throw new UpdateAnchorException(
                    $"已拒绝本次自动更新：{sourceLabel} 的发布 {expectedTag} 没有 prerelease 标记，"
                    + "无法核对渠道是否被冒充。请到发布页手动下载并核对校验和");
            }
            var prerelease = preElement.GetBoolean();

            if (!root.TryGetProperty("assets", out var assets)
                || assets.ValueKind != JsonValueKind.Array)
            {
                throw new UpdateAnchorException(
                    $"已拒绝本次自动更新：{sourceLabel} 的发布 {expectedTag} 没有资产列表");
            }

            var digests = new Dictionary<string, string>(StringComparer.Ordinal);
            foreach (var asset in assets.EnumerateArray())
            {
                if (asset.ValueKind != JsonValueKind.Object) continue;
                var name = asset.TryGetProperty("name", out var nameElement)
                           && nameElement.ValueKind == JsonValueKind.String
                    ? nameElement.GetString()
                    : null;
                if (string.IsNullOrEmpty(name) || digests.ContainsKey(name)) continue;
                var digest = asset.TryGetProperty("digest", out var digestElement)
                             && digestElement.ValueKind == JsonValueKind.String
                    ? digestElement.GetString()?.Trim().ToLowerInvariant()
                    : null;
                if (!string.IsNullOrEmpty(digest)) digests[name] = digest;
            }
            return new GithubRelease(expectedTag, prerelease, digests);
        }
    }

    /// <summary>取某资产的 sha256 摘要；缺资产、缺 digest、算法不是 sha256 都拒绝。</summary>
    public static string RequireDigest(GithubRelease release, string assetName, string sourceLabel)
    {
        if (!release.Digests.TryGetValue(assetName, out var digest))
        {
            if (release.Digests.Count == 0)
            {
                throw new UpdateAnchorException(
                    $"已拒绝本次自动更新：{sourceLabel} 的发布 {release.Tag} 里没有任何带 digest 的资产"
                    + "（2025-06 之前发布的资产不带 digest）。请到发布页手动下载并核对校验和");
            }
            throw new UpdateAnchorException(
                $"已拒绝本次自动更新：{sourceLabel} 的发布 {release.Tag} 里没有资产 {assetName}"
                + "（清单与 GitHub 上的资产对不上）");
        }

        var match = Sha256Digest.Match(digest);
        if (!match.Success)
        {
            throw new UpdateAnchorException(
                $"已拒绝本次自动更新：{sourceLabel} 上资产 {assetName} 的摘要不是 sha256"
                + $"（{digest}），客户端暂不支持该算法。请到发布页手动下载并核对校验和");
        }
        return match.Groups[1].Value;
    }
}

/// <summary>
/// 锚点核对：按 tag 取 GitHub 的发布详情，与本机下载到的字节对摘要。
/// 失败一律抛 <see cref="UpdateAnchorException"/>（拒绝更新，提示可手动确认），
/// **不**降级成「只信自研清单」——那等于把同一台服务器上的两份数据互相印证。
/// </summary>
public sealed class UpdateAnchorClient
{
    private readonly IUpdateTransport _transport;
    private readonly GithubRepo? _repoOverride;
    private readonly Dictionary<string, GithubRelease> _releases = new(StringComparer.Ordinal);
    private readonly object _releaseGate = new();

    /// <param name="repoOverride">镜像/自建源没有自己的 GitHub 形状地址，仓库坐标由
    /// 调用方按「同源 GitHub 仓」显式给出；不传则从资产地址反推（GitHub 直连源）。</param>
    public UpdateAnchorClient(IUpdateTransport transport, GithubRepo? repoOverride = null)
    {
        _transport = transport;
        _repoOverride = repoOverride;
    }

    /// <summary>
    /// 检查阶段用：取该 tag 的 GitHub 发布详情（缓存复用，一次检查只花一次匿名配额）。
    /// 拿不到一律抛 <see cref="UpdateAnchorException"/>，不退化成只信清单。
    /// </summary>
    public async Task<GithubRelease> ProbeReleaseAsync(string tag, CancellationToken cancellationToken)
    {
        var repo = _repoOverride ?? throw new UpdateAnchorException(NoRepoMessage);
        return await FetchReleaseAsync(repo, tag, cancellationToken).ConfigureAwait(false);
    }

    /// <summary>检查阶段用：GitHub 上该资产的摘要是否可取。返回 GitHub 记录的摘要
    /// （小写十六进制）；任何对不上都抛 <see cref="UpdateAnchorException"/>，不退化成只信清单。</summary>
    public async Task<string> ProbeDigestAsync(string tag, string assetName,
                                               CancellationToken cancellationToken)
    {
        var repo = _repoOverride ?? throw new UpdateAnchorException(NoRepoMessage);
        var release = await FetchReleaseAsync(repo, tag, cancellationToken).ConfigureAwait(false);
        return UpdateAnchor.RequireDigest(release, assetName, Label(repo));
    }

    /// <summary>
    /// 核清单自身的字节：镜像可以重写 <c>full.file</c>/<c>full.files</c>/<c>tree_sha256</c>
    /// 让清单自洽，却仍指向同发布下的另一份合法资产。清单在 GitHub 上也有 digest，
    /// 拉回的原始字节与它比一次，这条改写路就断了。复用同一次发布详情，零额外请求。
    /// </summary>
    public async Task VerifyManifestAsync(string tag, string manifestAssetName,
                                         string localSha256, CancellationToken cancellationToken)
    {
        var repo = _repoOverride ?? throw new UpdateAnchorException(NoRepoMessage);
        var release = await FetchReleaseAsync(repo, tag, cancellationToken).ConfigureAwait(false);
        var expected = UpdateAnchor.RequireDigest(release, manifestAssetName, Label(repo));
        if (!string.Equals(expected, localSha256, StringComparison.OrdinalIgnoreCase))
        {
            throw new UpdateAnchorException(
                $"已拒绝本次自动更新：更新清单的字节与 {Label(repo)} 记录的摘要不符"
                + $"（GitHub {Short(expected)} / 拉回 {Short(localSha256)}）。"
                + "清单可能被来源改写（指向同发布下的另一份资产、或删改了文件表），"
                + "请到发布页核对后手动安装");
        }
    }

    /// <summary>核对已下载资产的本机字节与 GitHub 记录摘要一致。返回 null 表示通过；
    /// 只有**本地目录**（离线来源）返回一条说明文本——HTTP 来源解析不到仓库时直接抛，
    /// 不留「公开类型自己静默放行」的缝。</summary>
    public async Task<string?> VerifyAsync(Uri assetsBase, string tag, string assetName,
                                           string localSha256, CancellationToken cancellationToken)
    {
        var repo = _repoOverride ?? UpdateAnchor.TryLocate(assetsBase);
        if (repo is null)
        {
            if (assetsBase.IsFile)
            {
                return "本地目录是离线来源，没有 GitHub 侧摘要可核对"
                       + "（请手动核对校验和）";
            }
            throw new UpdateAnchorException(
                $"未从 GitHub 取得可比对的外部摘要：更新源 {assetsBase.Host} 没有对应的 GitHub 仓库，"
                + "不能用自研清单自证。请到发布页核对摘要后手动安装");
        }
        var release = await FetchReleaseAsync(repo, tag, cancellationToken).ConfigureAwait(false);
        var expected = UpdateAnchor.RequireDigest(release, assetName, Label(repo));
        if (!string.Equals(expected, localSha256, StringComparison.OrdinalIgnoreCase))
        {
            throw new UpdateAnchorException(
                $"已拒绝应用：资产 {assetName} 的字节与 GitHub {repo.Owner}/{repo.Name} 记录的摘要不符"
                + $"（GitHub {Short(expected)} / 本机 {Short(localSha256)}）。"
                + "请到发布页重新下载；若确认发布端无误，请把这条日志报给维护者");
        }
        return null;
    }

    private string Label(GithubRepo repo) => $"GitHub {repo.Owner}/{repo.Name}";

    private async Task<GithubRelease> FetchReleaseAsync(GithubRepo repo, string tag,
                                                       CancellationToken cancellationToken)
    {
        lock (_releaseGate)
        {
            if (_releases.TryGetValue(tag, out var cached)) return cached;
        }

        var label = Label(repo);
        string json;
        try
        {
            // 无令牌：GitHub 匿名限额 60 次/小时/IP，一次更新检查只花 1 次（缓存复用）。
            // 私有仓会返回 401/404、限额用尽返回 403——都按「拿不到摘要」拒绝，不静默放行。
            json = await _transport
                .GetStringAsync(UpdateAnchor.ReleaseUri(repo, tag), cancellationToken)
                .ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            throw;
        }
        catch (Exception ex)
        {
            throw new UpdateAnchorException(
                $"未从 GitHub 取得 {label} 上 {tag} 的资产摘要"
                + $"（{ex.GetType().Name}: {ex.Message}）。请到发布页核对摘要后手动安装");
        }
        var release = UpdateAnchor.ParseRelease(json, tag, label);
        lock (_releaseGate)
        {
            _releases[tag] = release;
        }
        return release;
    }

    private const string NoRepoMessage =
        "未从 GitHub 取得可比对的外部摘要：当前配置里没有对应的 GitHub 仓库；"
        + "请到发布页核对摘要后手动安装";

    private static string Short(string hex) => hex.Length <= 12 ? hex : hex[..12] + "…";
}
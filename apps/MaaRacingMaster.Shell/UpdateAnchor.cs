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

    /// <summary>
    /// 从发布详情里取指定资产的 sha256（小写十六进制）。任何「对不上」都抛异常：
    /// tag 不一致（不能用别的版本的摘要来比）、没有该资产、资产没有 digest、算法不是 sha256。
    /// </summary>
    public static string ParseDigest(string json, string expectedTag, string assetName,
                                     string sourceLabel)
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

            if (!root.TryGetProperty("assets", out var assets)
                || assets.ValueKind != JsonValueKind.Array)
            {
                throw new UpdateAnchorException(
                    $"已拒绝本次自动更新：{sourceLabel} 的发布 {expectedTag} 没有资产列表");
            }

            foreach (var asset in assets.EnumerateArray())
            {
                if (asset.ValueKind != JsonValueKind.Object) continue;
                var name = asset.TryGetProperty("name", out var nameElement)
                           && nameElement.ValueKind == JsonValueKind.String
                    ? nameElement.GetString()
                    : null;
                if (!string.Equals(name, assetName, StringComparison.Ordinal)) continue;

                var digest = asset.TryGetProperty("digest", out var digestElement)
                             && digestElement.ValueKind == JsonValueKind.String
                    ? digestElement.GetString()?.Trim().ToLowerInvariant()
                    : null;
                if (string.IsNullOrEmpty(digest))
                {
                    throw new UpdateAnchorException(
                        $"已拒绝本次自动更新：{sourceLabel} 上资产 {assetName} 没有 digest 字段"
                        + "（2025-06 之前发布的资产，或不是经 GitHub 上传的资产）。"
                        + "请到发布页手动下载并核对校验和");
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

            throw new UpdateAnchorException(
                $"已拒绝本次自动更新：{sourceLabel} 的发布 {expectedTag} 里没有资产 {assetName}"
                + "（清单与 GitHub 上的资产对不上）");
        }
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

    /// <param name="repoOverride">镜像/自建源没有自己的 GitHub 形状地址，仓库坐标由
    /// 调用方按「同源 GitHub 仓」显式给出；不传则从资产地址反推（GitHub 直连源）。</param>
    public UpdateAnchorClient(IUpdateTransport transport, GithubRepo? repoOverride = null)
    {
        _transport = transport;
        _repoOverride = repoOverride;
    }

    /// <summary>检查阶段用：GitHub 上该资产的摘要是否可取。返回 GitHub 记录的摘要
    /// （小写十六进制）；任何对不上都抛 <see cref="UpdateAnchorException"/>，不退化成只信清单。</summary>
    public async Task<string> ProbeDigestAsync(string tag, string assetName,
                                               CancellationToken cancellationToken)
    {
        if (_repoOverride is null)
            throw new UpdateAnchorException(NoRepoMessage);
        return await FetchDigestAsync(_repoOverride, tag, assetName, cancellationToken)
            .ConfigureAwait(false);
    }

    /// <summary>核对已下载资产的本机字节与 GitHub 记录摘要一致。返回 null 表示通过；
    /// 来源没有 GitHub 对应物（离线目录）时返回一条说明文本，由调用方记进更新说明。</summary>
    public async Task<string?> VerifyAsync(Uri assetsBase, string tag, string assetName,
                                           string localSha256, CancellationToken cancellationToken)
    {
        var repo = _repoOverride ?? UpdateAnchor.TryLocate(assetsBase);
        if (repo is null)
        {
            return $"更新源 {assetsBase.Host} 没有 GitHub 侧摘要可核对（离线来源；请手动核对校验和）";
        }
        var expected = await FetchDigestAsync(repo, tag, assetName, cancellationToken)
            .ConfigureAwait(false);
        if (!string.Equals(expected, localSha256, StringComparison.OrdinalIgnoreCase))
        {
            throw new UpdateAnchorException(
                $"已拒绝应用：资产 {assetName} 的字节与 GitHub {repo.Owner}/{repo.Name} 记录的摘要不符"
                + $"（GitHub {Short(expected)} / 本机 {Short(localSha256)}）。"
                + "请到发布页重新下载；若确认发布端无误，请把这条日志报给维护者");
        }
        return null;
    }

    private async Task<string> FetchDigestAsync(GithubRepo repo, string tag, string assetName,
                                                CancellationToken cancellationToken)
    {
        var label = $"GitHub {repo.Owner}/{repo.Name}";
        string json;
        try
        {
            // 无令牌：GitHub 匿名限额 60 次/小时/IP，一次更新检查只花 1 次。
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
        return UpdateAnchor.ParseDigest(json, tag, assetName, label);
    }

    private const string NoRepoMessage =
        "未从 GitHub 取得可比对的外部摘要：当前配置里没有对应的 GitHub 仓库；"
        + "请到发布页核对摘要后手动安装";

    private static string Short(string hex) => hex.Length <= 12 ? hex : hex[..12] + "…";
}
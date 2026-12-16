using System;
using System.Security.Cryptography;
using System.Text;

namespace MaaRacingMaster.Shell;

/// <summary>
/// 更新清单签名校验不通过（缺失、格式错误或验签失败）。消息面向玩家，不含本机路径；
/// 出现即意味着这个来源的更新不能自动安装，只能手动下载。
/// </summary>
public sealed class UpdateSignatureException : Exception
{
    public UpdateSignatureException(string message) : base(message) { }
}

/// <summary>
/// 更新清单的发布侧签名校验：发布流水线在 Windows 构建里用私钥对清单**原始字节**做
/// ECDSA P-256 + SHA-256 签名，签名值按 IEEE P1363 定长 64 字节转 base64，存在清单同名
/// 的 <c>.sig</c> 资产里；客户端内置公钥离线验签，不访问任何外部接口。
///
/// 为什么签清单而不是签安装包：清单里钉着整包、增量包与每个文件的字节摘要，清单可信则
/// 所有资产自动受保护。验签在解析 JSON 之前、按拉回的原始字节完成，避免解码或换行差异
/// 把合法清单误判为失败。
///
/// 能力边界：能挡住来源上的清单/安装包被替换、传输被改；挡不住私钥本身泄露（那种情况下
/// 签名是真的）。私钥只在发布流水线的加密凭据里，客户端只带公钥。
/// </summary>
public static class UpdateSignature
{
    /// <summary>生产发布公钥（P-256，SPKI PEM）。与 scripts/release/update_signing_public.pem 同源。</summary>
    public const string ProductionPublicKeyPem = """
        -----BEGIN PUBLIC KEY-----
        MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEofLihex2cSgJnD5dAhYz485AgtLN
        YkivcxzZcaV4z5ok2i37ubPNiOFB9NAEBDovUW9/IEmGc23EFDAqTypTQw==
        -----END PUBLIC KEY-----
        """;

    /// <summary>签名文件后缀：与清单同名再加 .sig。</summary>
    public const string SignatureSuffix = ".sig";

    /// <summary>P-256 签名按 IEEE P1363 定长格式为 64 字节（r‖s）。</summary>
    private const int SignatureBytes = 64;

    /// <summary>base64 后 64 字节约 88 字符；上限防畸形文件拖死解析。</summary>
    private const int MaxSignatureTextLength = 256;

    /// <summary>
    /// 校验清单原始字节的签名；通过返回，不通过抛 <see cref="UpdateSignatureException"/>。
    /// <paramref name="publicKeyPem"/> 只给合同探针注入测试密钥；生产传 null 用内置公钥。
    /// </summary>
    public static void Verify(byte[] manifestBytes, byte[] signatureBytes, string? publicKeyPem = null)
    {
        var sig = DecodeSignature(signatureBytes);
        var pem = string.IsNullOrWhiteSpace(publicKeyPem) ? ProductionPublicKeyPem : publicKeyPem;
        try
        {
            using var ecdsa = ECDsa.Create();
            ecdsa.ImportFromPem(pem);
            var valid = ecdsa.VerifyData(manifestBytes, sig, HashAlgorithmName.SHA256,
                DSASignatureFormat.IeeeP1363FixedFieldConcatenation);
            if (!valid)
                throw new UpdateSignatureException("更新清单签名校验未通过，已拒绝自动安装，请到发布页手动下载");
        }
        catch (UpdateSignatureException)
        {
            throw;
        }
        catch (Exception)
        {
            throw new UpdateSignatureException("更新清单签名校验未通过，已拒绝自动安装，请到发布页手动下载");
        }
    }

    private static byte[] DecodeSignature(byte[] signatureBytes)
    {
        if (signatureBytes is null || signatureBytes.Length == 0)
            throw new UpdateSignatureException("更新清单缺少签名，无法确认来源，请到发布页手动下载");
        var sb = new StringBuilder(signatureBytes.Length);
        foreach (var b in signatureBytes)
        {
            var c = (char)b;
            if (char.IsWhiteSpace(c)) continue;
            sb.Append(c);
        }
        var text = sb.ToString();
        if (text.Length == 0 || text.Length > MaxSignatureTextLength)
            throw new UpdateSignatureException("更新清单的签名格式无效，已拒绝自动安装");
        byte[] sig;
        try
        {
            sig = Convert.FromBase64String(text);
        }
        catch (FormatException)
        {
            throw new UpdateSignatureException("更新清单的签名格式无效，已拒绝自动安装");
        }
        if (sig.Length != SignatureBytes)
            throw new UpdateSignatureException("更新清单的签名格式无效，已拒绝自动安装");
        return sig;
    }
}

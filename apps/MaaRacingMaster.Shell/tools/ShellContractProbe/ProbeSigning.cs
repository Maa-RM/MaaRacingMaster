using System;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using MaaRacingMaster.Shell;

namespace MaaRacingMaster.Shell.ContractProbe;

/// <summary>探针用清单签名密钥（每次进程运行生成临时 P-256 密钥对）：夹具清单用它签名，
/// 协调器通过 signingPublicKeyPem 注入对应公钥。</summary>
internal static class ProbeSigning
{
    private static readonly ECDsa Key = ECDsa.Create(ECCurve.NamedCurves.nistP256);
    private static readonly ECDsa OtherKey = ECDsa.Create(ECCurve.NamedCurves.nistP256);
    private static readonly object Gate = new();

    public static string PublicKeyPem { get; } = Key.ExportSubjectPublicKeyInfoPem();
    public static string UnrelatedPublicKeyPem { get; } = OtherKey.ExportSubjectPublicKeyInfoPem();

    public static byte[] Sign(byte[] data)
    {
        lock (Gate)
        {
            return Key.SignData(data, HashAlgorithmName.SHA256,
                DSASignatureFormat.IeeeP1363FixedFieldConcatenation);
        }
    }

    /// <summary>按原始字节写入清单并用测试私钥签出同名 .sig。</summary>
    public static void WriteSignedManifest(string path, string text)
    {
        var bytes = new UTF8Encoding(false).GetBytes(text);
        File.WriteAllBytes(path, bytes);
        var sig = Convert.ToBase64String(Sign(bytes));
        File.WriteAllBytes(path + UpdateSignature.SignatureSuffix, Encoding.ASCII.GetBytes(sig));
    }

    /// <summary>现读清单文件字节重新签名（覆盖测试里改写后的清单）。</summary>
    public static void SignExistingManifest(string path)
    {
        var bytes = File.ReadAllBytes(path);
        var sig = Convert.ToBase64String(Sign(bytes));
        File.WriteAllBytes(path + UpdateSignature.SignatureSuffix, Encoding.ASCII.GetBytes(sig));
    }
}

#!/usr/bin/env python3
"""生成 LMonitorServer 自签证书（不依赖 openssl 命令，只用包内 wheel 里的 cryptography）。

用法：
  python3 tools/gen_cert.py --ip 192.168.10.20 --out /etc/nginx/ssl/lmonitorserver.crt \
      --key /etc/nginx/ssl/lmonitorserver.key [--hostname 主机名] [--days 3650]

说明：
  - SAN 同时写入 IP 与主机名，保证用 IP 或主机名访问时证书都匹配；
  - 私钥文件权限设为 600；
  - 若目标参数不是合法 IP，则按 DNS 名写入 SAN。
"""
import argparse
import datetime
import ipaddress
import os
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", required=True, help="对外访问的 IP 或域名")
    ap.add_argument("--hostname", default="", help="额外写入 SAN 的主机名")
    ap.add_argument("--out", required=True, help="证书输出路径（.crt）")
    ap.add_argument("--key", required=True, help="私钥输出路径（.key）")
    ap.add_argument("--days", type=int, default=3650)
    args = ap.parse_args()

    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        sys.stderr.write("缺少 cryptography 模块，请确认 vendor 目录已解压\n")
        return 2

    # 构建 SAN：IP 与主机名都放进去
    sans = []
    target = args.ip.strip()
    try:
        sans.append(x509.IPAddress(ipaddress.ip_address(target)))
    except ValueError:
        sans.append(x509.DNSName(target))
    cn = target
    if args.hostname:
        hn = args.hostname.strip()
        if hn and hn != target:
            sans.append(x509.DNSName(hn))

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "LMonitorServer"),
        x509.NameAttribute(NameOID.COMMON_NAME, cn),
    ])
    now = datetime.datetime.utcnow()
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=args.days))
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )

    for path in (args.out, args.key):
        parent = os.path.dirname(os.path.abspath(path))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)

    with open(args.key, "wb") as fh:
        fh.write(key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        ))
    os.chmod(args.key, 0o600)
    with open(args.out, "wb") as fh:
        fh.write(cert.public_bytes(serialization.Encoding.PEM))
    os.chmod(args.out, 0o644)

    print("证书已生成：%s（SAN: %s）" % (
        args.out, ", ".join(str(getattr(s, "value", s)) for s in sans)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

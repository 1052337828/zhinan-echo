"""Build the Android APK using Android SDK 35 build-tools and Java 17+."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit
from xml.sax.saxutils import escape
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
PACKAGE = "cn.zhianxingluo.zhinan.echo"


def run(*args, cwd=None, env=None):
    subprocess.run([str(arg) for arg in args], cwd=cwd, env=env, check=True)


def signing_key(key_dir, keytool):
    key_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    password = key_dir / "password"
    key = key_dir / "zhinan-echo.p12"
    if not password.exists():
        fd = os.open(password, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as out:
            out.write(secrets.token_urlsafe(36) + "\n")
    if not key.exists():
        run(keytool, "-genkeypair", "-keystore", key, "-storetype", "PKCS12", "-alias", "zhinan-echo",
            "-storepass:file", password, "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
            "-dname", "CN=Zhinan Echo Android, O=Zhianxingluo")
        key.chmod(0o600)
    return key, password


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--server", default="https://122.51.170.64")
    cli.add_argument("--output", type=Path, default=PROJECT / "dist/android/ZhinanEcho-Android.apk")
    cli.add_argument("--reuse-web-build", action="store_true")
    args = cli.parse_args()
    origin = args.server.rstrip("/")
    host = urlsplit(origin)
    if host.scheme not in ("https", "http") or not host.hostname or host.username or host.path or host.query or host.fragment:
        cli.error("--server 需要一个 HTTP(S) 服务地址，例如 https://echo.example.com")

    sdk = Path(os.environ.get("ANDROID_HOME", os.environ.get("ANDROID_SDK_ROOT", Path.home() / "Library/Android/sdk")))
    tools = sdk / "build-tools" / "35.0.0"
    android_jar = sdk / "platforms/android-35/android.jar"
    java_home = os.environ.get("JAVA_HOME")
    env = dict(os.environ)
    if java_home:
        env["PATH"] = str(Path(java_home) / "bin") + os.pathsep + env["PATH"]
    java_executable = lambda name: str(Path(java_home) / "bin" / name) if java_home else name

    if not (tools / "aapt2").is_file() or not android_jar.is_file():
        cli.error("请通过 Android SDK 安装 platforms;android-35 和 build-tools;35.0.0")
    if args.output.exists():
        cli.error(f"输出文件已存在：{args.output}")

    frontend = PROJECT / "frontend"
    if not args.reuse_web_build:
        run("npm", "run", "build", cwd=frontend)
    web = frontend / "dist"
    if (not (web / "index.html").is_file() or not (web / "pdfjs/cmaps").is_dir()
            or not (web / "pdfjs/standard_fonts").is_dir() or not list((web / "assets").glob("pdf.worker.min-*.mjs"))):
        cli.error("前端产物缺少首页或 PDF 阅读资源")

    with tempfile.TemporaryDirectory(prefix="zhinan-echo-android-") as dirname:
        stage = Path(dirname)
        res = stage / "res"
        shutil.copytree(ROOT / "res", res)
        (res / "xml").mkdir()
        allow = ""
        if host.scheme == "http":
            allow = f'<domain-config cleartextTrafficPermitted="true"><domain includeSubdomains="false">{escape(host.hostname)}</domain></domain-config>'
        (res / "xml/network_security.xml").write_text(
            '<network-security-config><base-config cleartextTrafficPermitted="false" />' + allow + '</network-security-config>', encoding="utf-8")
        (res / "drawable").mkdir()
        shutil.copy2(PROJECT / "desktop/assets/icon.png", res / "drawable/echo_icon.png")
        assets = stage / "assets"
        shutil.copytree(web, assets / "web")
        generated = stage / "generated"
        generated.mkdir()
        run(tools / "aapt2", "compile", "--dir", res, "-o", stage / "res.zip", env=env)
        raw_apk = stage / "unsigned.apk"
        run(tools / "aapt2", "link", "-I", android_jar, "--manifest", ROOT / "AndroidManifest.xml", "--java", generated,
            "-A", assets, "-o", raw_apk, stage / "res.zip", env=env)
        config = generated / "BuildConfig.java"
        config.write_text(f"package {PACKAGE};\nfinal class BuildConfig {{ static final String SERVER_ORIGIN = {json.dumps(origin)}; }}\n", encoding="utf-8")
        classes = stage / "classes"
        classes.mkdir()
        sources = [*generated.rglob("*.java"), *ROOT.joinpath("src").rglob("*.java")]
        run(java_executable("javac"), "-source", "8", "-target", "8", "-encoding", "UTF-8", "-classpath", android_jar,
            "-d", classes, *sources, env=env)
        dex = stage / "dex"
        dex.mkdir()
        run(tools / "d8", "--min-api", "24", "--lib", android_jar, "--output", dex, *classes.rglob("*.class"), env=env)
        with ZipFile(raw_apk, "a") as apk:
            for file in dex.glob("*.dex"):
                apk.write(file, file.name)
        aligned = stage / "aligned.apk"
        run(tools / "zipalign", "-f", "4", raw_apk, aligned, env=env)
        key, password = signing_key(Path.home() / ".config/zhinan-echo/android-signing", java_executable("keytool"))
        signed = stage / "signed.apk"
        run(tools / "apksigner", "sign", "--ks", key, "--ks-pass", f"file:{password}", "--ks-key-alias", "zhinan-echo",
            "--out", signed, aligned, env=env)
        run(tools / "apksigner", "verify", "--verbose", signed, env=env)
        run(tools / "zipalign", "-c", "4", signed, env=env)
        with ZipFile(signed) as apk:
            assert apk.testzip() is None
            names = apk.namelist()
            assert "classes.dex" in names and "assets/web/index.html" in names
            assert all(not Path(name).name.startswith(".env") for name in names)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("xb") as target, signed.open("rb") as source:
            shutil.copyfileobj(source, target)
    print(f"APK 已生成：{args.output}")


if __name__ == "__main__":
    main()

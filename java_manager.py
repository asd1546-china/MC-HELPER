# -*- coding: utf-8 -*-
"""
Java 自动检测与下载 —— 供 main.py / launch_mc.py 共用。

特性：
  * 按优先级检测：显式配置 > JAVA_HOME > PATH > 常见安装目录 > 工程内 runtime/java
  * 解析 java -version 得到真实主版本（含 Java 8 的 "1.8.0_xxx" 格式）
  * 缺失或版本不符时可自动下载便携版 JDK 到工程内 runtime/java，不写系统目录
  * 下载源支持多源回退，解压防 zip-slip

用法：
  python java_manager.py --check [21]       # 检测并打印报告
  python java_manager.py --download [21]    # 强制下载安装
  python java_manager.py --ensure [21]      # 检测，缺失则下载
"""
import os
import re
import sys
import glob
import json
import shutil
import zipfile
import subprocess
import urllib.request

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
RUNTIME_DIR = os.path.join(PROJECT_DIR, "runtime", "java")
CACHE_FILE = os.path.join(PROJECT_DIR, "logs", "java_cache.json")

IS_WINDOWS = os.name == "nt"
EXE_NAME = "java.exe" if IS_WINDOWS else "java"

# 下载源按优先级排列；第一个失败自动换下一个
DOWNLOAD_SOURCES = [
    ("Microsoft Build of OpenJDK",
     "https://aka.ms/download-jdk/microsoft-jdk-{major}-windows-x64.zip"),
    ("Eclipse Temurin (Adoptium)",
     "https://api.adoptium.net/v3/binary/latest/{major}/ga/windows/x64/jdk/hotspot/normal/eclipse"),
]


# ======================= 候选路径 =======================
def _candidate_executables():
    """生成候选 java 可执行文件列表（去重，按优先级排序）。"""
    result = []
    seen = set()

    def add(path):
        if not path:
            return
        path = os.path.normpath(os.path.expandvars(os.path.expanduser(path)))
        key = path.lower() if IS_WINDOWS else path
        if key in seen:
            return
        seen.add(key)
        result.append(path)

    # JAVA_HOME
    java_home = os.environ.get("JAVA_HOME", "")
    if java_home:
        add(os.path.join(java_home, "bin", EXE_NAME))

    # PATH
    add(shutil.which("java"))

    # 常见安装根目录
    if IS_WINDOWS:
        roots = [
            r"C:\Program Files\Java",
            r"C:\Program Files\BellSoft",
            r"C:\Program Files\Microsoft",
            r"C:\Program Files\Eclipse Adoptium",
            r"C:\Program Files\Amazon Corretto",
            r"C:\Program Files\Zulu",
            r"C:\Program Files (x86)\Java",
        ]
    else:
        roots = ["/usr/lib/jvm", "/opt/java", "/opt/jdk"]

    patterns = ["jdk*", "jre*", "LibericaJDK*", "*jdk*", "*"]
    for root in roots:
        if not os.path.isdir(root):
            continue
        for pattern in patterns:
            for entry in glob.glob(os.path.join(root, pattern)):
                if not os.path.isdir(entry):
                    continue
                add(os.path.join(entry, "bin", EXE_NAME))
                # 部分发行版把 bin 直接放在根目录
                add(os.path.join(root, "bin", EXE_NAME))

    # 工程内已下载的运行时
    for exe in glob.glob(os.path.join(RUNTIME_DIR, "*", "bin", EXE_NAME)):
        add(exe)
    add(os.path.join(RUNTIME_DIR, "bin", EXE_NAME))

    return [p for p in result if os.path.isfile(p)]


def get_java_version(exe):
    """返回 (主版本号, 原始版本字符串)，解析失败返回 None。"""
    try:
        proc = subprocess.run(
            [exe, "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        text = proc.stdout or ""
    except Exception:
        return None

    match = re.search(r'(?:openjdk|java)\s+version\s+"([^"]+)"', text)
    if not match:
        return None
    raw = match.group(1)
    core = raw.split("-")[0].split("+")[0]
    parts = core.split(".")
    try:
        if parts[0] == "1" and len(parts) > 1:
            major = int(parts[1])  # Java 8 -> "1.8.0_xxx"
        else:
            major = int(parts[0])
    except (ValueError, IndexError):
        return None
    return major, raw


def list_all():
    """列出所有可用 Java：[{path, major, raw}, ...]，按主版本降序。"""
    found = []
    for exe in _candidate_executables():
        info = get_java_version(exe)
        if info:
            found.append({"path": exe, "major": info[0], "raw": info[1]})
    found.sort(key=lambda x: x["major"], reverse=True)
    return found


# ======================= 检测 =======================
def detect_java(required_major=21, verbose=False):
    """
    返回一个可用的 java.exe 路径，找不到返回 None。
    优先精确匹配所需主版本；否则选 >= 所需版本中最低的；都不行返回 None。
    """
    candidates = list_all()
    if verbose:
        if not candidates:
            print("[检测] 未找到任何可用 Java")
        else:
            print("[检测] 发现的 Java：")
            for item in candidates:
                mark = " <- 匹配" if item["major"] == required_major else ""
                print("  Java %d (%s)  %s%s" % (
                    item["major"], item["raw"], item["path"], mark))

    exact = [c for c in candidates if c["major"] == required_major]
    if exact:
        return exact[0]["path"]

    higher = [c for c in candidates if c["major"] > required_major]
    if higher:
        return higher[-1]["path"]

    return None


def ensure_java(required_major=21, explicit_path=None, auto_download=True, verbose=False):
    """
    启动链路主入口：显式路径 > 自动检测 > （可选）自动下载。
    返回 java.exe 路径，彻底失败返回 None（不抛异常，由调用方决定如何处理）。
    """
    if explicit_path and os.path.isfile(explicit_path):
        info = get_java_version(explicit_path)
        if info:
            if verbose:
                print("[Java] 使用显式配置：%s (Java %d)" % (explicit_path, info[0]))
            return explicit_path
        if verbose:
            print("[Java] 显式路径无法执行，回退自动检测：%s" % explicit_path)

    java = detect_java(required_major, verbose=verbose)
    if java:
        return java

    if auto_download:
        print("[Java] 未找到可用的 Java %d，开始自动下载..." % required_major)
        return download_java(required_major)

    return None


# ======================= 下载 =======================
def _download_with_progress(url, dest, timeout=900):
    """带进度地下载文件到 dest，返回是否成功。"""
    tmp = dest + ".part"
    os.makedirs(os.path.dirname(dest), exist_ok=True)

    req = urllib.request.Request(url, headers={"User-Agent": "MC-HELPER/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as f:
            total = resp.headers.get("Content-Length")
            total = int(total) if total and total.isdigit() else 0
            downloaded = 0
            last_percent = -1
            while True:
                chunk = resp.read(1024 * 512)
                if not chunk:
                    break
                f.write(chunk)
                downloaded += len(chunk)
                if total:
                    percent = downloaded * 100 // total
                    if percent // 10 != last_percent // 10:
                        last_percent = percent
                        print("  下载进度 %d%%" % percent, end="\r", flush=True)
            print("  下载完成：%.1f MB" % (downloaded / 1024 / 1024))
        os.replace(tmp, dest)
        return True
    except Exception as e:
        print("  下载失败：%s: %s" % (type(e).__name__, e))
        if os.path.exists(tmp):
            os.remove(tmp)
        return False


def _safe_extract(zip_path, target_dir):
    """解压 zip 并阻止 zip-slip 路径穿越。"""
    os.makedirs(target_dir, exist_ok=True)
    base = os.path.abspath(target_dir)
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.namelist():
            dest = os.path.abspath(os.path.join(base, member))
            if dest != base and not dest.startswith(base + os.sep):
                raise ValueError("压缩包包含非法路径，已拒绝解压：%s" % member)
        zf.extractall(target_dir)


def _find_java_in(directory):
    """在解压目录里找 java.exe。"""
    candidates = [os.path.join(directory, "bin", EXE_NAME)]
    candidates += sorted(glob.glob(os.path.join(directory, "*", "bin", EXE_NAME)))
    for exe in candidates:
        if os.path.isfile(exe):
            info = get_java_version(exe)
            if info:
                return exe, info
    return None, None


def download_java(major=21):
    """下载并安装指定主版本的 JDK 到工程 runtime/java，返回 java.exe 路径或 None。"""
    major = int(major)
    os.makedirs(RUNTIME_DIR, exist_ok=True)
    archive = os.path.join(RUNTIME_DIR, "_downloads", "jdk-%d.zip" % major)

    ok = False
    for name, url_tpl in DOWNLOAD_SOURCES:
        url = url_tpl.format(major=major)
        print("[下载] 源：%s" % name)
        print("  %s" % url)
        if _download_with_progress(url, archive):
            ok = True
            break
    if not ok:
        print("[下载] 所有源均失败，请检查网络或手动下载 JDK %d 放到：" % major)
        print("  %s" % archive)
        return None

    try:
        print("[安装] 正在解压到 %s ..." % RUNTIME_DIR)
        _safe_extract(archive, RUNTIME_DIR)
    except Exception as e:
        print("[安装] 解压失败：%s: %s" % (type(e).__name__, e))
        return None

    exe, info = _find_java_in(RUNTIME_DIR)
    if not exe:
        print("[安装] 解压完成但未找到可执行的 java：%s" % RUNTIME_DIR)
        return None

    print("[安装] 完成：%s (Java %d, %s)" % (exe, info[0], info[1]))
    _save_cache(major, exe, info)
    return exe


def _save_cache(major, exe, info):
    """缓存下载结果，便于后续快速定位。"""
    try:
        os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
        data = {}
        if os.path.isfile(CACHE_FILE):
            with open(CACHE_FILE, encoding="utf-8") as f:
                data = json.load(f)
        data[str(major)] = {"path": exe, "version": info[1]}
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass  # 缓存失败不影响主流程


def print_report(required_major=21):
    """打印人类可读的检测报告。"""
    found = list_all()
    print("\n===== Java 环境检测 =====")
    print("需求版本：Java %d" % required_major)
    if not found:
        print("未检测到任何可用 Java。")
    else:
        for item in found:
            mark = " <- 需求版本" if item["major"] == required_major else ""
            print("  Java %d  %s  %s%s" % (
                item["major"], item["raw"], item["path"], mark))
    chosen = detect_java(required_major)
    print("将使用：%s" % (chosen if chosen else "（无，需要下载）"))
    print("=========================\n")
    return found


# ======================= CLI =======================
def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else "--check"
    try:
        major = int(argv[1]) if len(argv) > 1 else 21
    except ValueError:
        print("版本号必须是整数，例如：21")
        return 2

    if command == "--check":
        print_report(major)
    elif command == "--download":
        download_java(major)
    elif command == "--ensure":
        exe = ensure_java(major, auto_download=True, verbose=True)
        print("结果：%s" % (exe if exe else "失败"))
    else:
        print("未知命令：%s" % command)
        print("用法：python java_manager.py [--check|--download|--ensure] [21]")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

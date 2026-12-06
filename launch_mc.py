# -*- coding: utf-8 -*-
"""
MC_RUN —— 用 minecraft_launcher_lib 启动 PCL2 实例的脚本
依赖库已随工程放在 ./lib 目录（自带，可移植）。

特性：
  * 默认测试实例：航空山谷（NeoForge，需 Java 21）
  * 【自动内存检测 + 优化】根据物理内存 / 可用内存 / CPU 核数，
    自动算出最适合整合包的 -Xmx / -Xms 与 G1GC 调优参数，
    并在最终命令里强制去重，保证优化参数一定生效。

用法：
  python launch_mc.py                      # 用顶部 INSTANCE 配置直接启动（默认位置）
  python launch_mc.py --run               # 真正启动（覆盖 DRY_RUN）
  python launch_mc.py --dry               # 强制只打印命令不启动
  python launch_mc.py --select            # 弹出菜单，手动选实例
  python launch_mc.py -i 航空山谷          # 直接指定实例（--instance 简写 -i）
  python launch_mc.py -d "G:\\other mc"   # 指定要扫描的 .minecraft 根目录（--dir 简写 -d）
  python launch_mc.py --xmx 6             # 手动指定最大内存 6GB（覆盖自动）
  python launch_mc.py --xms 4             # 手动指定初始内存 4GB

提示：任意位置参数都可被 main.py 统一菜单调用（run_launcher）。
"""
import os
import re
import sys
import argparse
import subprocess

# ===== 把工程自带的库目录加进搜索路径（让脚本不依赖外部已装的 mll）=====
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(PROJECT_DIR, "MC_RUN/lib"))

import minecraft_launcher_lib as mll
import java_manager

# ======================= 配置区（按需修改）=======================
# MINECRAFT_DIR: 留 None = 自动在候选位置里找含实例的 .minecraft 根目录；
# 也可直接填绝对路径强制指定，例如 r"E:\桌面资料\Python\.minecraft"。
# 还可用环境变量 MC_HELPER_DIR 临时覆盖（优先级最高）。
MINECRAFT_DIR = None
INSTANCE      = "航空山谷"               # PCL2 实例名（同时就是版本 id）

# 自动发现时按顺序检查这些位置（第一个含有效实例的胜出）
_DIR_CANDIDATES = [
    os.environ.get("MC_HELPER_DIR", ""),
    r"E:\桌面资料\Python\.minecraft",
    r"F:\.minecraft",
    r"G:\new word",
    os.path.join(PROJECT_DIR, ".minecraft"),
]


def _has_instances(path):
    """目录是否是可用的 .minecraft 根：versions/ 下至少有一个 <名>/<名>.json"""
    vdir = os.path.join(path, "versions")
    if not os.path.isdir(vdir):
        return False
    for name in os.listdir(vdir):
        full = os.path.join(vdir, name)
        if os.path.isdir(full) and os.path.isfile(os.path.join(full, name + ".json")):
            return True
    return False


def discover_minecraft_dir():
    """解析最终游戏目录：显式配置 > 环境变量 > 候选自动发现。"""
    if MINECRAFT_DIR:
        return MINECRAFT_DIR
    for candidate in _DIR_CANDIDATES:
        if candidate and _has_instances(candidate):
            return candidate
    # 全都没找到：返回首选候选，让报错信息指向明确位置
    for candidate in _DIR_CANDIDATES:
        if candidate:
            return candidate
    return ""


# 模块级解析一次，后续所有函数共用
MINECRAFT_DIR = discover_minecraft_dir()
GAME_DIR      = os.path.join(MINECRAFT_DIR, "versions", INSTANCE)  # PCL2 版本隔离目录

# Java：留 None = 自动检测（JAVA_HOME / PATH / 常见安装目录 / 工程内 runtime/java）
# 也可填绝对路径强制指定，例如 r"C:\Program Files\BellSoft\LibericaJDK-21\bin\java.exe"
JAVA_PATH          = None
AUTO_DOWNLOAD_JAVA = True   # 检测不到或版本不符时自动下载到工程 runtime/java

# 启动日志：默认静默，只保留错误提示和实例选择菜单
SILENT_LAUNCH  = True
VERBOSE_LAUNCH = False      # CLI 加 --verbose 可临时打开，便于排错


def _log(*args, **kwargs):
    """启动过程的信息输出；静默模式下不打印。错误提示直接 print，不走这里。"""
    if VERBOSE_LAUNCH or not SILENT_LAUNCH:
        print(*args, **kwargs)

USERNAME      = "Steve"                 # 离线模式显示名（进游戏后可在设置改）
DRY_RUN       = False                    # True=只打印命令不进游戏；False=直接启动游戏

# ---- 内存优化 ----
# None = 自动检测并优化；填数字（单位 GB）则强制使用，例如 FORCE_XMX_GB = 6
FORCE_XMX_GB  = None
FORCE_XMS_GB  = None
MODDED        = True                    # 整合包（含大量 mod）→ True，原版 → False
PRE_TOUCH     = True                    # 启动时一次性占满内存，消除运行期分配卡顿（启动略慢）

# ---- 第三方账号（外置登录 / authlib-injector）----
# 如果你要连第三方认证服务器的多人游戏，把下面三项填好并把开关打开。
# 纯单人/离线游玩保持 False 即可。
USE_AUTHLIB_INJECTOR = False
AUTHLIB_JAR = r""                       # 例如 G:\authlib-injector.jar
AUTH_SERVER  = r""                      # 例如 https://你的认证服务器/api/authlib-injector
# ===============================================================


# ======================= 自动内存检测 + 优化 =======================
def _system_memory_windows():
    """通过 kernel32.GlobalMemoryStatusEx 取物理内存（Windows 免依赖）"""
    try:
        import ctypes
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return stat.ullTotalPhys, stat.ullAvailPhys
    except Exception:
        pass
    return 0, 0


def get_physical_memory():
    """返回 (总物理内存字节, 当前可用物理内存字节)。优先 psutil，回退到系统 API。"""
    # 1) psutil（最准，含实时可用内存）
    try:
        import psutil
        vm = psutil.virtual_memory()
        return vm.total, vm.available
    except Exception:
        pass
    # 2) Windows 原生 API
    total, avail = _system_memory_windows()
    if total:
        return total, avail
    # 3) Linux / macOS 回退（只能取到总量，可用按总量估算）
    try:
        if hasattr(os, "sysconf"):
            ps = os.sysconf("SC_PAGE_SIZE")
            pn = os.sysconf("SC_PHYS_PAGES")
            if ps and pn:
                return ps * pn, ps * pn
    except Exception:
        pass
    return 0, 0


def _gb(byte_val):
    return byte_val / (1024 ** 3)


def recommend_memory(total_gb, available_gb, modded=True, cores=1):
    """
    根据内存规模给出最优 -Xmx（单位 GB，浮点），并返回“为何如此”的原因。
    模型要点：
      * 给系统预留一定内存，避免把机器拖到卡死；
      * 整合包 JVM 自身还有 metaspace / 线程栈 / 本地代码等额外开销；
      * G1GC 在大堆上停顿风险上升，设一个甜点上限；
      * 若当前可用内存不足，自动下调并提示。
    """
    # 系统预留（OS + 后台程序）
    os_reserve = 3.0 if total_gb >= 8 else (2.0 if total_gb >= 4 else 1.0)
    # JVM 非堆开销（整合包更吃这块）
    jvm_overhead = 1.5 if modded else 0.8
    # 甜点上限：再大对 MC 提升有限，反而增加 GC 停顿
    cap = 12.0 if modded else 8.0

    base = total_gb - os_reserve - jvm_overhead
    xmx = min(base, cap)
    reason = ""
    if xmx >= cap - 0.001:
        reason = f"已达甜点上限 {cap:.0f}GB（再大对 MC 帮助有限，反而增加 GC 停顿）"
    else:
        reason = f"按总量推算：{total_gb:.1f}GB - 系统预留 {os_reserve:.0f}GB - JVM 开销 {jvm_overhead:.1f}GB"

    xmx = max(xmx, 2.0)  # 无论如何不低于 2GB，否则整合包必崩

    # 尊重“当前可用”，避免启动时过度承诺导致分配失败
    avail_safe = available_gb * 0.85
    if xmx > avail_safe:
        xmx = max(2.0, avail_safe)
        reason = f"受当前可用内存限制（仅 {available_gb:.1f}GB），已安全下调以防分配失败"

    # 取整到 0.5GB，干净利落
    xmx = round(xmx * 2) / 2
    return xmx, reason


def build_jvm_optimizations(xmx_gb, xms_gb, cores, modded=True):
    """拼出一套整合包友好的 G1GC 优化参数。"""
    # 并行/并发 GC 线程数：按核心数给，封顶避免过多线程争抢
    parallel = max(1, min(cores, 8))
    concurrent = max(1, min(cores // 4, 4))

    # JVM 的 -Xmx/-Xms 不接受小数 GB（如 -Xmx4.5G 会直接报 Invalid maximum heap size），
    # 统一换算成整数 MB 传入，保留 0.5GB 粒度的同时保证参数合法。
    args = [
        f"-Xmx{int(xmx_gb * 1024)}M",
        f"-Xms{int(xms_gb * 1024)}M",
        "-XX:+UseG1GC",
        "-XX:+UnlockExperimentalVMOptions",
        "-XX:G1NewSizePercent=20",
        "-XX:G1ReservePercent=20",
        "-XX:MaxGCPauseMillis=50",
        "-XX:+DisableExplicitGC",           # 屏蔽 MC 偶发的 System.gc()，防卡顿
        f"-XX:ParallelGCThreads={parallel}",
        f"-XX:ConcGCThreads={concurrent}",
    ]
    if PRE_TOUCH:
        args.append("-XX:+AlwaysPreTouch")  # 启动即占满，消除运行期分配抖动
    if modded:
        # 整合包常见：元空间容易涨，给个上限防 OOM
        args.append("-XX:MaxMetaspaceSize=512M")
    return args


def _enforce_single_heap(command, xmx_gb, xms_gb):
    """
    在最终命令里去重 -Xmx/-Xms（移除任何其它来源的同名参数），
    并把我们算出的 -Xmx/-Xms 插到 Java 路径之后、其余 JVM 参数之前，确保生效。
    """
    out = []
    i = 0
    while i < len(command):
        tok = command[i]
        if tok in ("-Xmx", "-Xms"):
            # 形如 "-Xmx 6G" 的分隔开写法的标志位，跳过标志与紧随的值
            i += 1
            if i < len(command) and not command[i].startswith("-"):
                i += 1
            continue
        if tok.startswith("-Xmx") or tok.startswith("-Xms"):
            i += 1
            continue
        out.append(tok)
        i += 1
    # 在 java 可执行文件（index 0）之后插入我们的堆设置
    out[1:1] = [f"-Xmx{int(xmx_gb * 1024)}M", f"-Xms{int(xms_gb * 1024)}M"]
    return out


def _dedupe_path_lists(command):
    """
    去掉 -cp / -p 路径列表里重复的 jar。
    NeoForge 版本 json 常把「原版依赖」和「NeoForge 自带依赖」各列一份，
    mll 忠实拼接后 -cp 出现同路径两次；securejarhandler 的 UnionFileSystem
    用 Collectors.toMap 收集时会抛 "Duplicate key xxx.jar"，游戏直接启动失败。
    按首次出现顺序去重，不改变类加载顺序。
    """
    path_flags = ("-cp", "-classpath", "-p", "--module-path")
    out = list(command)
    for i, tok in enumerate(out):
        flag, eq, inline = tok.partition("=")
        if flag not in path_flags:
            continue
        idx = i if (eq and inline) else i + 1
        if idx >= len(out):
            continue
        raw = inline if (eq and inline) else out[idx]
        seen, uniq = set(), []
        for p in raw.split(os.pathsep):
            key = os.path.normcase(os.path.normpath(p)) if p else p
            if p and key not in seen:
                seen.add(key)
                uniq.append(p)
        out[idx] = (flag + "=" if (eq and inline) else "") + os.pathsep.join(uniq)
    return out


def detect_and_optimize(force_xmx=None, force_xms=None):
    """跑完检测 + 推荐，返回 (jvm_args, info_dict)。"""
    total_b, avail_b = get_physical_memory()
    cores = os.cpu_count() or 1
    total_gb, avail_gb = _gb(total_b), _gb(avail_b)

    if force_xmx is not None:
        xmx = float(force_xmx)
        note = "（手动指定，已覆盖自动检测）"
        reason = "用户手动指定"
    else:
        xmx, reason = recommend_memory(total_gb, avail_gb, MODDED, cores)
        note = "（自动检测优化）"

    # 初始堆：整合包建议 Xms = Xmx，避免运行期堆伸缩带来的卡顿
    if force_xms is not None:
        xms = float(force_xms)
    else:
        xms = xmx

    info = {
        "total_gb": total_gb,
        "avail_gb": avail_gb,
        "cores": cores,
        "xmx": xmx,
        "xms": xms,
        "note": note,
        "reason": reason,
    }
    jvm_args = build_jvm_optimizations(xmx, xms, cores, MODDED)
    return jvm_args, info


# ======================= 游戏实例选择 =======================
def list_instances(minecraft_dir=None):
    """
    扫描指定 .minecraft 根目录下的 versions，返回「可直接启动」的实例名列表。
    minecraft_dir 省略时回退到全局配置 MINECRAFT_DIR。
    判定标准：目录下存在与目录同名的 <实例名>.json（mll 才能构造启动命令）。
    PCL2 的「关联实例 / 服务器配置」没有版本 json，会被自动过滤掉。
    """
    base = minecraft_dir or MINECRAFT_DIR
    vdir = os.path.join(base, "versions")
    if not os.path.isdir(vdir):
        return []
    out = []
    for name in sorted(os.listdir(vdir)):
        full = os.path.join(vdir, name)
        if not os.path.isdir(full):
            continue
        if os.path.isfile(os.path.join(full, name + ".json")):
            out.append(name)
    return out


def select_instance(minecraft_dir=None):
    """交互式选择实例：打印编号菜单，支持输入序号或直接打实例名，回车用默认。"""
    base = minecraft_dir or MINECRAFT_DIR
    instances = list_instances(base)
    if not instances:
        print(f"[错误] 在 {base}\\versions 下没找到任何可启动的实例"
              f"（需要含 <实例名>.json）。")
        return None

    print("\n请选择要启动的游戏实例：")
    for i, name in enumerate(instances, 1):
        mark = "  *" if name == INSTANCE else ""
        print(f"  [{i}] {name}{mark}")
    if INSTANCE:
        print("  （* 为脚本默认实例；直接回车即选它）")

    while True:
        try:
            choice = input("输入序号或实例名（回车=默认）: ").strip()
        except (EOFError, KeyboardInterrupt):
            raise SystemExit("\n已取消。")
        if choice == "":
            return INSTANCE if INSTANCE in instances else instances[0]
        if choice.isdigit():
            idx = int(choice)
            if 1 <= idx <= len(instances):
                return instances[idx - 1]
            print("序号超出范围，重试。")
            continue
        if choice in instances:
            return choice
        print("未找到该实例，重试。")


# ======================= 启动命令构造 =======================
def _required_java_major(version, base):
    """从 version.json 读取所需 Java 主版本；缺失时按 MC 版本推断。"""
    import json
    meta = os.path.join(base, "versions", version, version + ".json")
    try:
        with open(meta, encoding="utf-8") as f:
            data = json.load(f)
        major = (data.get("javaVersion") or {}).get("majorVersion")
        if major:
            return int(major)
    except Exception:
        pass

    # 兜底推断：1.21+ -> 21，1.17~1.20 -> 17，更老 -> 8
    match = re.match(r"(\d+)\.(\d+)", version)
    if match:
        minor = int(match.group(2))
        if minor >= 21:
            return 21
        if minor >= 17:
            return 17
    return 21


def build_command(instance, minecraft_dir=None, force_xmx=None, force_xms=None):
    base = minecraft_dir or MINECRAFT_DIR
    version = instance
    ver_dir = os.path.join(base, "versions", version)
    if not os.path.isdir(ver_dir):
        raise SystemExit(f"[错误] 找不到版本目录：{ver_dir}\n请检查该游戏位置与实例名。")
    game_dir = ver_dir  # PCL2 版本隔离目录（mods/config/saves 都在这里）

    required_java = _required_java_major(version, base)
    java = java_manager.ensure_java(
        required_major=required_java,
        explicit_path=JAVA_PATH,
        auto_download=AUTO_DOWNLOAD_JAVA,
    )
    if not java:
        raise SystemExit(
            "[错误] 未找到可用的 Java %d，且自动下载失败。\n"
            "可手动运行：python java_manager.py --download %d" % (required_java, required_java)
        )

    # 1) 抽取原生库（.dll 等）到实例的 natives 目录，避免启动报缺库
    natives_dir = os.path.join(ver_dir, "natives")
    try:
        mll.natives.extract_natives(version, base, natives_dir)
        _log(f"[OK] 原生库已就绪：{natives_dir}")
    except Exception as e:
        _log(f"[警告] 抽取原生库时出现问题（通常可忽略）：{e}")

    # 2) 自动内存检测 + 优化
    jvm_args, mem = detect_and_optimize(force_xmx, force_xms)
    _print_memory_report(mem, jvm_args)

    # 3) 构造启动参数。generate_test_options 会给出合法的离线 uuid/token
    options = mll.utils.generate_test_options()
    options["username"] = USERNAME
    options["gameDirectory"] = game_dir
    options["executablePath"] = java
    options["nativesDirectory"] = natives_dir
    options["jvmArguments"] = jvm_args  # 我们的优化参数（会在命令里去重保证生效）

    # 4) 第三方账号：注入 authlib-injector（-javaagent）
    if USE_AUTHLIB_INJECTOR and AUTHLIB_JAR and AUTH_SERVER:
        if not os.path.exists(AUTHLIB_JAR):
            raise SystemExit(f"[错误] authlib-injector.jar 不存在：{AUTHLIB_JAR}")
        options.setdefault("jvmArguments", []).append(
            f"-javaagent:{AUTHLIB_JAR}={AUTH_SERVER}"
        )

    # 5) 生成完整启动命令
    command = mll.command.get_minecraft_command(version, base, options)
    # 强制去重 -Xmx/-Xms，确保我们的优化一定生效
    command = _enforce_single_heap(command, mem["xmx"], mem["xms"])
    # 去掉 -cp/-p 里重复的 jar，避免 NeoForge securejarhandler 抛 Duplicate key
    command = _dedupe_path_lists(command)
    return command, java, game_dir


def run_launcher(minecraft_dir=None, instance=None, force_xmx=None, force_xms=None,
                 dry=None, select=False):
    """
    统一启动入口：解析实例 -> 构造命令 -> （可选）启动。
    CLI 与 main.py 共用。minecraft_dir 省略时用全局 MINECRAFT_DIR。
    """
    base = minecraft_dir or MINECRAFT_DIR
    available = list_instances(base)

    # 解析要启动的实例
    if instance:
        if instance not in available:
            raise SystemExit(
                f"[错误] 在 {base}\\versions 下找不到实例：{instance}\n"
                f"可用实例：{', '.join(available) if available else '（无）'}"
            )
    elif select or not INSTANCE:
        instance = select_instance(base)
        if not instance:
            return
    else:
        instance = INSTANCE

    # 内存优先级：显式参数 > 全局 FORCE_* > 自动检测
    fx = force_xmx if force_xmx is not None else FORCE_XMX_GB
    fxs = force_xms if force_xms is not None else FORCE_XMS_GB

    # dry 优先级：显式指定 > 全局 DRY_RUN
    if dry is None:
        dry = DRY_RUN

    command, java, game_dir = build_command(instance, base, fx, fxs)

    _log("===== 启动命令 =====")
    _log(" ".join(command))
    _log("===================\n")

    if dry:
        _log("[DRY_RUN] 未真正启动。使用启动菜单的「启动」或把 DRY_RUN 设为 False 即可进游戏。")
        return

    _log("正在启动 Minecraft（实例：%s，位置：%s）..." % (instance, base))
    try:
        ret = subprocess.run(command, cwd=game_dir)
    except OSError as e:
        print("[启动失败] 无法运行 Java：%s" % e)
        return

    # 死后验尸：以前 Java 一退出就悄无声息，现在把退出码+时间落盘，
    # 即使控制台窗口被关掉，也能查到它是自己走的还是被掐死的。
    import datetime
    _log("\n===== Minecraft 已退出（退出码 %d）=====" % ret.returncode)
    try:
        log_dir = os.path.join(game_dir, "logs")
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "launcher_exit.log"), "a", encoding="utf-8") as f:
            f.write("%s | %s | exit=%d\n" % (
                datetime.datetime.now().isoformat(timespec="seconds"),
                instance, ret.returncode))
    except OSError:
        pass
    if ret.returncode != 0:
        print("[!] 非正常退出！请依次查看：")
        print("  1) %s\\crash-reports\\   （模组崩溃报告）" % game_dir)
        print("  2) %s\\hs_err_pid*.log    （JVM 原生崩溃，窗口直接消失多半是它）" % game_dir)
        print("  3) %s\\logs\\latest.log   （游戏日志尾部）" % game_dir)
    else:
        print("（正常退出）")


def _print_memory_report(mem, jvm_args):
    line = "=" * 52
    _log(line)
    _log("  自动内存检测 + JVM 优化报告")
    _log(line)
    if mem["total_gb"] > 0:
        _log(f"  物理内存总量 : {mem['total_gb']:.1f} GB")
        _log(f"  当前可用内存 : {mem['avail_gb']:.1f} GB")
    else:
        _log("  （无法读取系统内存，使用保守默认）")
    _log(f"  CPU 逻辑核心 : {mem['cores']}")
    _log(f"  整合包模式   : {'是 (modded)' if MODDED else '否 (原版)'}")
    _log(f"  >>> 分配 -Xmx {mem['xmx']:.1f} GB  -Xms {mem['xms']:.1f} GB  {mem['note']}")
    _log(f"      原因：{mem.get('reason', '')}")
    _log("-" * 52)
    _log("  JVM 优化参数:")
    for a in jvm_args:
        _log(f"    {a}")
    _log(line + "\n")


# ======================= 入口 =======================
def main_minecraftlauncher(argv=None):
    global VERBOSE_LAUNCH
    parser = argparse.ArgumentParser(description="MC_RUN 启动器（含自动内存优化 + 实例选择）")
    parser.add_argument("--run", action="store_true", help="真正启动游戏（否则只打印命令）")
    parser.add_argument("--dry", action="store_true", help="强制只打印命令不启动")
    parser.add_argument("--xmx", type=float, default=None, help="手动指定最大内存 GB，覆盖自动检测")
    parser.add_argument("--xms", type=float, default=None, help="手动指定初始内存 GB")
    parser.add_argument("--instance", "-i", default=None,
                        help="指定实例名（如 航空山谷）；省略且未配置默认实例则交互选择")
    parser.add_argument("--select", "-s", action="store_true", help="强制弹出实例选择菜单")
    parser.add_argument("--dir", "-d", default=None,
                        help="指定要扫描的 .minecraft 根目录（含 versions 子目录），覆盖默认位置")
    parser.add_argument("--verbose", action="store_true",
                        help="显示启动命令/内存报告等日志（默认静默）")
    args = parser.parse_args(argv)

    VERBOSE_LAUNCH = args.verbose

    dry = DRY_RUN
    if args.run:
        dry = False
    if args.dry:
        dry = True

    run_launcher(
        minecraft_dir=args.dir,
        instance=args.instance,
        force_xmx=args.xmx,
        force_xms=args.xms,
        dry=dry,
        select=args.select,
    )


if __name__ == "__main__":
    main_minecraftlauncher()

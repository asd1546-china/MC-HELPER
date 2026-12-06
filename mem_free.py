# -*- coding: utf-8 -*-
"""
MemFree —— MC 助手 · Windows 内存自动释放器（零第三方依赖，纯 ctypes）

【它到底做了什么】
调用 Windows API `EmptyWorkingSet`，把各进程「工作集」里暂时不用的内存页
赶到系统备用列表（Standby）。任务管理器里的占用会立刻下降，游戏需要时
系统会把这些页马上换回来 —— 不是压缩内存，也不是凭空变出内存。
效果最明显的清理对象是：浏览器、微信、QQ、IDE 这类后台吃内存大户。
默认【不碰 java / javaw】，也跳过当前前台窗口所属进程，避免清理瞬间让 MC 或 IDE 卡顿。

【用法】
    python mem_free.py                 常驻监控：内存超过阈值才自动释放
    python mem_free.py --once          立即清理一次就退出（忽略阈值/冷却）
    python mem_free.py --dry-run       演练：只打印会对谁动手，不真清
    python mem_free.py --deep          额外清空系统备用列表（需管理员）
    python mem_free.py -i 30 -t 80     覆盖配置：30 秒检查一次、80% 触发

【配置】同目录 mem_free_config.json（不存在会自动生成一份）

【挂进 main.py 菜单】（本文件不改动你的 main.py）
    import mem_free
    mem_free.main(["--once"])                      # 菜单里清一次
    # 或后台常驻：
    import threading
    threading.Thread(target=lambda: mem_free.main([]), daemon=True).start()
"""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import sys
import time
from ctypes import wintypes
from logging.handlers import RotatingFileHandler

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "mem_free_config.json")
LOG_PATH = os.path.join(BASE_DIR, "logs", "mem_free.log")

# ============================ 默认配置 ============================
DEFAULT_CONFIG = {
    "_说明": "改完保存即可生效（常驻模式每轮都会重读配置文件）",
    "interval_sec": 30,             # 每隔多少秒检查一次内存
    "threshold_percent": 50,        # 物理内存占用率「严格大于」这个值才自动清理
    "cooldown_sec": 300,            # 两次清理之间的最短间隔，防止频繁抖动
    "min_working_set_mb": 80,       # 只清工作集大于这个值的进程，省得白忙
    "clean_java": False,            # False=保护 java/javaw（MC 不卡）；True=连游戏一起清
    "protect_foreground": True,     # 跳过当前正在操作的窗口所属进程，避免手上的程序卡顿
    "deep_clean": False,            # True=额外清空系统备用列表，必须管理员运行
    "only_clean": [],               # 填了就只清这些进程名，如 ["chrome.exe", "WeChat.exe"]
    "protect": [                    # 永不触碰的进程名（不区分大小写）
        "System", "System Idle Process", "Registry", "Memory Compression",
        "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
        "services.exe", "lsass.exe", "svchost.exe", "dwm.exe",
        "fontdrvhost.exe", "audiodg.exe", "MsMpEng.exe",
        "cmd.exe", "conhost.exe", "WindowsTerminal.exe",
        "python.exe", "pythonw.exe", "py.exe",
    ],
}
# ================================================================


# ======================= Windows API 声明专区 =======================
# 关键坑：64 位下 HANDLE 是 8 字节，必须显式写 argtypes，
# 否则 ctypes 默认按 C int(4 字节) 传参，句柄会被截断导致莫名失败。
if sys.platform != "win32":
    raise SystemExit("MemFree 只能在 Windows 上运行。")

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
psapi = ctypes.WinDLL("psapi", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SET_QUOTA = 0x0100
ERROR_ALREADY_EXISTS = 183
TOKEN_ADJUST_PRIVILEGES = 0x0020
TOKEN_QUERY = 0x0008
SE_PRIVILEGE_ENABLED = 0x00000002
SYSTEM_MEMORY_LIST_INFORMATION = 80
MEMORY_PURGE_STANDBY_LIST = 4


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


class LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class LUID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]


class TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [("PrivilegeCount", wintypes.DWORD),
                ("Privileges", LUID_AND_ATTRIBUTES * 1)]


k32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
k32.GlobalMemoryStatusEx.restype = wintypes.BOOL

k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.OpenProcess.restype = wintypes.HANDLE
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CloseHandle.restype = wintypes.BOOL
k32.GetCurrentProcess.restype = wintypes.HANDLE
k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                           wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
k32.CreateMutexW.restype = wintypes.HANDLE

psapi.EnumProcesses.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD,
                                ctypes.POINTER(wintypes.DWORD)]
psapi.EnumProcesses.restype = wintypes.BOOL
psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE,
                                       ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                                       wintypes.DWORD]
psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
psapi.EmptyWorkingSet.restype = wintypes.BOOL

advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                      ctypes.POINTER(wintypes.HANDLE)]
advapi32.OpenProcessToken.restype = wintypes.BOOL
advapi32.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR,
                                           ctypes.POINTER(LUID)]
advapi32.LookupPrivilegeValueW.restype = wintypes.BOOL
advapi32.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL,
                                           ctypes.POINTER(TOKEN_PRIVILEGES), wintypes.DWORD,
                                           ctypes.c_void_p, ctypes.c_void_p]
advapi32.AdjustTokenPrivileges.restype = wintypes.BOOL

ntdll.NtSetSystemInformation.argtypes = [ctypes.c_int, ctypes.c_void_p, wintypes.ULONG]
ntdll.NtSetSystemInformation.restype = ctypes.c_long  # NTSTATUS
shell32.IsUserAnAdmin.restype = wintypes.BOOL
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
# ================================================================


log = logging.getLogger("MemFree")


def setup_logging(quiet: bool = False) -> None:
    """日志同时进控制台和 logs/mem_free.log（单文件最大 1MB，留 3 份）。"""
    if log.handlers:
        return
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    file_h = RotatingFileHandler(LOG_PATH, maxBytes=1024 * 1024,
                                 backupCount=3, encoding="utf-8")
    file_h.setFormatter(fmt)
    log.addHandler(file_h)
    if not quiet:
        con = logging.StreamHandler(sys.stdout)
        con.setFormatter(fmt)
        log.addHandler(con)


def load_config() -> dict:
    """读配置；文件不存在就自动生成一份默认配置。每轮重读，改完即时生效。"""
    if not os.path.isfile(CONFIG_PATH):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=2)
        log.info("已生成默认配置：%s", CONFIG_PATH)
        return {k: v for k, v in DEFAULT_CONFIG.items() if not k.startswith("_")}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            user_cfg = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        log.warning("配置读取失败(%s)，本轮使用默认配置", e)
        return {k: v for k, v in DEFAULT_CONFIG.items() if not k.startswith("_")}
    cfg = dict(DEFAULT_CONFIG)
    cfg.update({k: v for k, v in user_cfg.items() if not k.startswith("_")})
    return cfg


def memory_status() -> MEMORYSTATUSEX:
    """取全局物理内存状态：dwMemoryLoad 就是任务管理器里的百分比。"""
    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(stat)
    if not k32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        raise ctypes.WinError(ctypes.get_last_error())
    return stat


def list_pids() -> list[int]:
    """枚举系统里所有进程 PID（数组不够大就自动翻倍重试）。"""
    count = 1024
    while True:
        arr = (wintypes.DWORD * count)()
        needed = wintypes.DWORD(0)
        if not psapi.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        if needed.value < ctypes.sizeof(arr):
            return list(arr[:needed.value // ctypes.sizeof(wintypes.DWORD)])
        count *= 2


def process_name(handle: wintypes.HANDLE) -> str:
    buf = ctypes.create_unicode_buffer(260)
    size = wintypes.DWORD(260)
    if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
        return "?"
    return os.path.basename(buf.value)


def working_set_mb(handle: wintypes.HANDLE) -> float:
    pmc = PROCESS_MEMORY_COUNTERS()
    pmc.cb = ctypes.sizeof(pmc)
    if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
        return 0.0
    return pmc.WorkingSetSize / 1024 / 1024


def foreground_pid() -> int:
    """取当前正在操作的窗口所属 PID —— 别去清它，免得手上的程序突然卡一下。"""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return 0
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def is_admin() -> bool:
    return bool(shell32.IsUserAnAdmin())


def enable_privilege(name: str) -> bool:
    """给当前进程令牌开启指定特权（深度清理前置步骤）。"""
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(k32.GetCurrentProcess(),
                                     TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY,
                                     ctypes.byref(token)):
        return False
    try:
        luid = LUID()
        if not advapi32.LookupPrivilegeValueW(None, name, ctypes.byref(luid)):
            return False
        tp = TOKEN_PRIVILEGES()
        tp.PrivilegeCount = 1
        tp.Privileges[0].Luid = luid
        tp.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED
        ctypes.set_last_error(0)
        ok = advapi32.AdjustTokenPrivileges(token, False, ctypes.byref(tp),
                                            ctypes.sizeof(tp), None, None)
        return bool(ok) and ctypes.get_last_error() == 0
    finally:
        k32.CloseHandle(token)


def purge_standby_list() -> bool:
    """清空系统备用列表（Standby List）—— 需要管理员 + --deep 才走这里。"""
    if not is_admin():
        log.warning("深度清理需要管理员权限：右键 bat → 以管理员身份运行")
        return False
    if not enable_privilege("SeProfileSingleProcessPrivilege"):
        log.warning("无法启用 SeProfileSingleProcessPrivilege，跳过深度清理")
        return False
    cmd = ctypes.c_int(MEMORY_PURGE_STANDBY_LIST)
    status = ntdll.NtSetSystemInformation(SYSTEM_MEMORY_LIST_INFORMATION,
                                          ctypes.byref(cmd), ctypes.sizeof(cmd))
    if status != 0:
        log.warning("NtSetSystemInformation 返回 0x%08X，系统可能不支持", status & 0xFFFFFFFF)
        return False
    log.info("已清空系统备用列表 ✨")
    return True


def clean_once(cfg: dict, dry_run: bool = False, deep: bool = False) -> float:
    """核心：遍历进程 → 过滤 → EmptyWorkingSet。返回大约腾出的 MB 数。"""
    protect = {p.lower() for p in cfg.get("protect", [])}
    only = {p.lower() for p in cfg.get("only_clean", [])}
    min_mb = float(cfg.get("min_working_set_mb", 80))
    protect_java = not cfg.get("clean_java", False)
    self_pid = os.getpid()
    fg_pid = foreground_pid() if cfg.get("protect_foreground", True) else 0

    scanned = success = skipped = 0
    freed_mb = 0.0
    for pid in list_pids():
        if pid in (0, 4, self_pid, fg_pid):
            continue
        # 打开句柄：读信息 + 设置工作集配额，两者缺一不可
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_QUOTA,
                            False, pid)
        if not h:
            skipped += 1          # 系统保护进程 / 权限不足，正常现象
            continue
        try:
            name = process_name(h)
            low = name.lower()
            if (low in protect
                    or (protect_java and low in ("java.exe", "javaw.exe"))
                    or (only and low not in only)
                    or low in ("?", "")):
                continue
            before = working_set_mb(h)
            if before < min_mb:
                continue
            scanned += 1
            if dry_run:
                log.info("[演练] %-28s PID %-6d %8.1f MB", name, pid, before)
                continue
            if psapi.EmptyWorkingSet(h):
                after = working_set_mb(h)
                delta = max(0.0, before - after)
                freed_mb += delta
                success += 1
                if delta >= 20:
                    log.info("  %-28s %7.1f → %7.1f MB  (-%.1f)", name, before, after, delta)
            else:
                skipped += 1
        finally:
            k32.CloseHandle(h)

    prefix = "[演练] " if dry_run else ""
    log.info("%s扫描 %d 个进程，成功清理 %d 个，无权访问 %d 个，工作集裁剪合计 %.1f MB",
             prefix, scanned, success, skipped, freed_mb)
    if not dry_run:
        log.info("注：上面是「工作集」瞬时值，内存页只是挪到系统备用列表，"
                 "进程需要时会自动换回，不等于物理内存真的少了这么多")

    if deep and not dry_run:
        purge_standby_list()
    stat = memory_status()
    log.info("当前物理内存：%.1f GB 总共 / %.1f GB 可用 / 占用 %d%%",
             stat.ullTotalPhys / 1024 ** 3, stat.ullAvailPhys / 1024 ** 3,
             stat.dwMemoryLoad)
    return freed_mb


def single_instance() -> bool:
    """防止双击两次开出两个常驻进程，互相抢着清内存。"""
    ctypes.set_last_error(0)   # CreateMutexW 成功时不清零 last error，先手动清，避免误判
    k32.CreateMutexW(None, False, "Local\\MemFree_MC_Helper_SingleInstance")
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MemFree —— Windows 内存自动释放器")
    parser.add_argument("--once", action="store_true", help="立即清理一次后退出")
    parser.add_argument("--dry-run", action="store_true", help="只演练，不真正释放")
    parser.add_argument("--deep", action="store_true", help="额外清空系统备用列表（需管理员）")
    parser.add_argument("-i", "--interval", type=int, help="覆盖检查间隔（秒）")
    parser.add_argument("-t", "--threshold", type=int, help="覆盖触发阈值（%%）")
    parser.add_argument("--quiet", action="store_true", help="不打印到控制台（仍写日志）")
    parser.add_argument("--no-singleton", action="store_true", help="允许多个实例同时运行")
    args = parser.parse_args(argv)

    setup_logging(args.quiet)
    cfg = load_config()
    interval = args.interval or int(cfg["interval_sec"])
    threshold = args.threshold or int(cfg["threshold_percent"])
    cooldown = int(cfg.get("cooldown_sec", 300))
    deep = args.deep or bool(cfg.get("deep_clean", False))

    log.info("MemFree 启动 | 每 %ds 检查 | 阈值 %d%% | 冷却 %ds | 保护java=%s | 保护前台=%s | 深度=%s",
             interval, threshold, cooldown, not cfg.get("clean_java", False),
             cfg.get("protect_foreground", True), deep)
    if deep and not is_admin():
        log.warning("检测到 --deep 但当前不是管理员，深度清理会被跳过")

    if args.once:
        clean_once(cfg, args.dry_run, deep)
        return 0

    if not args.no_singleton and not single_instance():
        log.error("已经有一个 MemFree 在跑了，本次退出（如需多开加 --no-singleton）")
        return 1

    log.info("常驻监控中……按 Ctrl+C 退出；改配置无需重启")
    last_clean = 0.0
    try:
        while True:
            cfg = load_config()                      # 热重载配置
            interval = args.interval or int(cfg["interval_sec"])
            threshold = args.threshold or int(cfg["threshold_percent"])
            cooldown = int(cfg.get("cooldown_sec", 300))
            deep = args.deep or bool(cfg.get("deep_clean", False))
            stat = memory_status()
            now = time.time()
            if stat.dwMemoryLoad > threshold:
                elapsed = now - last_clean
                if elapsed >= cooldown:
                    log.info("内存占用 %d%% > 阈值 %d%%，开始释放 🧹", stat.dwMemoryLoad, threshold)
                    clean_once(cfg, args.dry_run, deep)
                    last_clean = now
                else:
                    log.info("内存 %d%% > 阈值 %d%%，冷却中（还需 %d 秒）⏳",
                             stat.dwMemoryLoad, threshold, int(cooldown - elapsed) + 1)
            else:
                log.info("内存 %d%%（阈值 %d%%），无需动手 💤", stat.dwMemoryLoad, threshold)
            time.sleep(max(5, interval))
    except KeyboardInterrupt:
        log.info("MemFree 已退出，回见 👋")
    return 0


if __name__ == "__main__":
    sys.exit(main())

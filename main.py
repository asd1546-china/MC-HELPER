import os
import shutil
import time
import threading

import launch_mc
import mem_free

# 当前要启动的实例（None = 用 launch_mc 里的 INSTANCE 默认实例；改了之后这里生效）
current_instance = None

MC_HELPER = 1


def mian():
    global current_instance
    print("欢迎使用python craft launcher")
    print("模式列表".center(20, '=') + "：")
    print("1.启动mine craft ")
    print("2.更改实例 ")
    print("3.指定位置扫描并启动 ")
    print("4.启动性能仪表盘")
    print("5.模组/存档转移")
    print("6.开启内存监控与自动释放")
    print("7.模组扫描")
    print("8.退出")
    choos = input("请输入代码： ")
    if choos == "1":
        # 已“更改实例”过就直接拉那个；否则弹出实例选择菜单
        launch_mc.run_launcher(
            instance=current_instance,
            select=(current_instance is None),
        )
    elif choos == "2":
        # 更改实例：在默认位置弹出选择菜单，并记住选择
        current_instance = launch_mc.select_instance()
        print("已切换实例 -> %s（下次选 1 会直接启动它）" % current_instance)
    elif choos == "3":
        # 指定位置的游戏实例扫描功能
        custom_location_flow()
    elif choos == "4":
        # 懒加载：testing_gpu_monitor 依赖 tkinter，仅在该选项用到时才导入，
        # 避免没有 tkinter 的 Python 环境下整个启动器 import 就崩。
        import testing_gpu_monitor
        testing_gpu_monitor.main_monitor()
    elif choos == "5":
        mod_replace()
    elif choos == "6":
        threading.Thread(target=lambda: mem_free.main(["--quiet"]), daemon=True).start()
        print("内存监控已交给后台线程（每 30 秒检查、>50% 释放；已有实例在跑时会自动跳过，详情见 logs/mem_free.log）")
    elif choos == "7":
        mod_scan()
    elif choos == "8":
        global MC_HELPER
        MC_HELPER = 0
    else:
        print("无效参数！")
        mian()


def custom_location_flow():
    """让用户输入一个 .minecraft 根目录，扫描其中的实例并启动。"""
    print("\n指定要扫描的游戏目录（需含 versions 子目录，例如 G:\\new word）：")
    path = input("路径: ").strip().strip('"')
    if not path:
        return
    path = os.path.expanduser(path)
    if not os.path.isdir(path):
        print("错误的目标地址！路径不存在：", path)
        return
    if not os.path.isdir(os.path.join(path, "versions")):
        print("错误：该目录下没有 versions 子目录，可能不是 .minecraft 根目录。")
        return
    # 交给 launch_mc 在该位置扫描并弹出实例选择菜单
    launch_mc.run_launcher(minecraft_dir=path, select=True, dry=False)


def mod_replace():
    """把 mod / 存档文件夹搬到目标目录（目录和单个文件都支持）"""
    print("欢迎使用模组转移工具,本工具基于shutil完成")
    src = input("请输入要移动的mod文件夹（输入 q 返回菜单）：").strip().strip('"')
    if src.lower() == "q":
        return
    # 先检查来源，别让异常发生后再去引用还没赋值的变量
    if not os.path.exists(src):
        print("错误的目标地址！路径不存在：", src)
        return
    dst = input("请输入要移动到哪里：").strip().strip('"')
    if dst.lower() == "q":
        return
    if not os.path.isdir(dst):
        print("错误：目标必须是已经存在的文件夹：", dst)
        return

    # 拼出最终落点，避免 shutil.move 把东西塞进同名子目录里
    target = os.path.join(dst, os.path.basename(src.rstrip("\\/")))
    if os.path.exists(target):
        print("目标位置已有同名项目，已跳过：", target)
        return
    try:
        shutil.move(src, target)
        print("转移完成 ✓", src, "→", target)
    except OSError as e:
        print("转移失败：", e)   # 只打印异常对象，不碰任何未赋值的变量

def mod_scan():
    print("欢迎使用模组扫描工具\n")
    src = input("请在这里输入要扫描的模组文件夹位置").strip().strip('"')
    if not src:
        return
    output = input("请在这里输入模组名单的输出位置").strip().strip('"')
    if not output:
        return
    if not os.path.isdir(src):
        print("错误的目标地址！文件夹不存在：", src)
        return
    try:
        names = sorted(os.listdir(src))
        # 注意：open() 需要文件路径，os.listdir() 返回的是列表，不能直接传进去
        with open(output, "w", encoding="utf-8") as f:
            for name in names:
                f.write(name + "\n")
        print("扫描完成，共 %d 项，名单已写入：%s" % (len(names), output))
    except OSError as e:
        print("错误！！！%s" % e)
while MC_HELPER:
    mian()

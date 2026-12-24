"""打包时的 OpenSSL 处理，供仓库根目录的三个 .spec 共用。"""
import os
import sys

OPENSSL_DLLS = ("libssl-3-x64.dll", "libcrypto-3-x64.dll")

OPENSSL_RUNTIME_HOOKS = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "pyi_rth_openssl_env.py")]
if os.environ.get("M7A_BUILD_SMART_TEAM") == "1":
    import re
    import tempfile

    sha = os.environ.get("GITHUB_SHA", "")
    if re.fullmatch("[a-fA-F0-9]{40}", sha):
        # 三个打包进程独立生成，运行时无需 Git 或环境变量。
        _hooks = tempfile.TemporaryDirectory()
        build_hook = os.path.join(_hooks.name, "pyi_rth_smart_build.py")
        with open(build_hook, "w", encoding="ascii") as stream:
            stream.write(f"import sys\nsys._m7a_build = '{sha[:8]}'\n")
        OPENSSL_RUNTIME_HOOKS.append(build_hook)
    OPENSSL_RUNTIME_HOOKS.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "pyi_rth_smart_team.py"))


def python_openssl_binaries() -> list[tuple[str, str]]:
    """返回构建解释器 DLLs 目录下的 OpenSSL，作为 Analysis 的 binaries 条目。

    PyInstaller 的 hook-PySide6.QtNetwork 按 PATH 查找同名 DLL，结果取决于构建机：
    GitHub runner 上收进过 Oracle 签名、启用 uplink 的版本（设置 SSLKEYLOGFILE 时进程直接退出），
    Git Bash 下则是 Git 自带的旧版本（_ssl 导入失败）。同名条目先到先得，hook 的条目又排在
    _ssl.pyd 的依赖之前；Analysis 的 binaries 参数排在所有条目之前，hook 的条目会在依赖分析前被丢弃。

    文件不存在时 PyInstaller 会报错中止构建，不会退回 PATH 查找。
    """
    dll_dir = os.path.join(sys.base_prefix, "DLLs")
    return [(os.path.join(dll_dir, name), ".") for name in OPENSSL_DLLS]

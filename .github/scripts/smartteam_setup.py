"""Build and exercise the per-user SmartTeam installer on a clean Windows runner."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import winreg

import pythoncom
from win32com.shell import shell, shellcon

KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\March7thAssistant-SmartTeam"


def registered():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_READ | winreg.KEY_WOW64_32KEY) as key:
            return Path(winreg.QueryValueEx(key, "InstallLocation")[0])
    except FileNotFoundError:
        return None


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def exercise(setup, root, source, *, custom=False, probe=False):
    assert registered() is None and not root.exists()
    app = root / "App"
    data = app / "userdata-smartteam/exports/characters.test.json"
    for attempt in range(2):
        # NSIS requires /D= as the final unquoted argument, including when it contains spaces.
        command = f'"{setup}" /S'
        if custom and not attempt:
            command += f" /D={root.parent}"
        subprocess.run(command, check=True, timeout=300)
        assert registered() == root, (registered(), root)
        for folder in (shellcon.CSIDL_DESKTOPDIRECTORY, shellcon.CSIDL_PROGRAMS):
            parent = Path(shell.SHGetFolderPath(0, folder, 0, 0))
            shortcut = parent / "SmartTeam 智能配队版.lnk"
            assert shortcut.is_file(), (shortcut, list(parent.glob("SmartTeam*")))
            link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                              shell.IID_IShellLink)
            link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(shortcut))
            target = Path(os.path.expandvars(link.GetPath(0)[0]))
            expected = app / "March7th Launcher.exe"
            print("Shortcut", shortcut, "points to", target, "expected", expected, flush=True)
            assert target.is_file() and expected.samefile(target)
            del link
        for name in ("m7a.exe", "March7th Launcher.exe", "assets/config/team_builder_catalog.json"):
            assert digest(source / name) == digest(app / name)
        if not attempt:
            assert not (app / "userdata-smartteam").exists()
            assert not (app / "config.yaml").exists()
            print("Clean installation verified before first launch", flush=True)
        if attempt:
            assert data.read_bytes() == b"test"
        else:
            data.parent.mkdir(parents=True, exist_ok=True)
            data.write_bytes(b"test")
        if not probe:
            subprocess.run([app / "m7a.exe", "--version"], cwd=app, check=True, timeout=60)
        if not attempt:
            (app / "assets/config/team_builder_catalog.json").write_bytes(b"old")
    uninstaller = root / "Uninstall.exe"
    subprocess.run(f'"{uninstaller}" /S _?={root}', check=True, timeout=180)
    assert not (app / "m7a.exe").exists() and registered() is None
    assert data.read_bytes() == b"test"
    print("Install, update, launch and uninstall passed", root, flush=True)


def main():
    assert os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_KIND") == "github-hosted"
    build = os.environ["GITHUB_SHA"][:8]
    dist = Path("dist").resolve()
    source = dist / "March7thAssistant"
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as tmp:
        work = Path(tmp)
        shutil.copyfile(Path(__file__).with_name("smartteam.nsi"), work / "setup.nsi")
        shutil.copyfile("LICENSE", work / "repo-license")
        root = work / "payload"
        probe = "--probe" in sys.argv
        if probe:
            source = work / "sample"
            (source / "assets/config").mkdir(parents=True)
            for name in ("m7a.exe", "March7th Launcher.exe"):
                shutil.copyfile(sys.executable, source / name)
            (source / "assets/config/team_builder_catalog.json").write_bytes(b"{}")
        shutil.copytree(source, root, ignore=shutil.ignore_patterns("userdata-smartteam"))
        for path in root.rglob("*"):
            assert path.name.casefold() not in {"userdata", "userdata-smartteam", ".local_data",
                                                "characters.json", "characters.auto.json", "accounts.json"}
            assert path.suffix.lower() != ".log"
        assert not (root / "config.yaml").exists()
        with (work / "remove.nsh").open("w", encoding="utf-8-sig") as out:
            # Never recursively remove the installation folder or any user-generated files.
            for path in sorted(root.rglob("*"), key=lambda p: (-len(p.parts), str(p))):
                relative = str(path.relative_to(root)).replace("$", "$$")
                action = "RMDir" if path.is_dir() else "Delete"
                print(f'{action} "$INSTDIR\\App\\{relative}"', file=out)
        subprocess.run([sys.argv[1], "/INPUTCHARSET", "UTF8", "/V3", f"/DBUILD_ID={build}", "setup.nsi"],
                       cwd=work, check=True, timeout=600)
        setup = work / f"SmartTeam-{build}-Win64-Setup.exe"
        other = work / "Mainline" / "March7thAssistant-SmartTeam"
        other.mkdir(parents=True)
        sentinel = other / "existing.txt"
        sentinel.write_bytes(b"keep")
        result = subprocess.run([setup, "/S", f"/D={other}"], timeout=60)
        assert result.returncode and list(other.iterdir()) == [sentinel] and sentinel.read_bytes() == b"keep"
        if not probe:
            exercise(setup, Path(os.environ["LOCALAPPDATA"]) / "March7thAssistant-SmartTeam", source)
        assert work.drive.lower() != os.environ["SystemDrive"].lower(), work
        exercise(setup, work / "中文 目录/March7thAssistant-SmartTeam", source, custom=True, probe=probe)
        if probe:
            return
        print("Verified installer SHA256", digest(setup).hex())
        shutil.move(setup, dist / setup.name)


if __name__ == "__main__":
    main()

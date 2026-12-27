import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "native" / "performance_counters"
OUTPUT = ROOT / "build" / "performance-counters"
HELPER_NAME = "EcoFlowMonitorCounterSetup.exe"


def _msvc_directory() -> Path:
    vswhere = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if not vswhere.is_file():
        raise RuntimeError("Visual Studio Build Tools with the MSVC x64 compiler are required")
    result = subprocess.run(
        [str(vswhere), "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
         "-property", "installationPath", "-utf8"],
        check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout.strip()
    if not result:
        raise RuntimeError("Install the MSVC x64 compiler through Visual Studio Installer")
    vc = Path(result) / "VC"
    version = (vc / "Auxiliary" / "Build" / "Microsoft.VCToolsVersion.default.txt").read_text(encoding="utf-8-sig").strip()
    return vc / "Tools" / "MSVC" / version


def _windows_sdk() -> tuple[Path, str]:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows Kits\Installed Roots") as key:
            root = Path(winreg.QueryValueEx(key, "KitsRoot10")[0])
    except FileNotFoundError as exc:
        raise RuntimeError("Install the Windows 10 or 11 SDK through Visual Studio Installer") from exc
    versions = sorted(root.joinpath("bin").glob("10.*"), key=lambda path: tuple(map(int, path.name.split("."))), reverse=True)
    for version in versions:
        if (version / "x64" / "ctrpp.exe").is_file() and (version / "x64" / "rc.exe").is_file():
            return root, version.name
    raise RuntimeError("The Windows SDK must include x64 CTRPP and Resource Compiler")


def build_setup() -> Path:
    msvc = _msvc_directory()
    sdk, version = _windows_sdk()
    sdk_bin = sdk / "bin" / version / "x64"
    sdk_include = sdk / "Include" / version
    sdk_lib = sdk / "Lib" / version
    msvc_bin = msvc / "bin" / "Hostx64" / "x64"
    environment = os.environ.copy()
    for variable in ("CL", "_CL_", "LINK", "_LINK_"):
        environment.pop(variable, None)
    environment["PATH"] = os.pathsep.join([str(sdk_bin), str(msvc_bin), environment.get("PATH", "")])
    environment["INCLUDE"] = os.pathsep.join(map(str, [msvc / "include", *(sdk_include / part for part in ("ucrt", "shared", "um"))]))
    environment["LIB"] = os.pathsep.join(map(str, [msvc / "lib" / "x64", sdk_lib / "ucrt" / "x64", sdk_lib / "um" / "x64"]))
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="compile-", dir=OUTPUT) as working:
        cwd = Path(working)
        manifest = shutil.copyfile(SOURCE / "EcoFlowMonitor.man", cwd / "EcoFlowMonitor.man").name
        subprocess.run([str(sdk_bin / "ctrpp.exe"), manifest, "-o", "counters.h", "-rc", "counters.rc"], cwd=cwd, check=True)
        subprocess.run([str(sdk_bin / "rc.exe"), "/nologo", "/l0409", "/focounters.res", "counters.rc"], cwd=cwd, check=True, env=environment)
        subprocess.run(
            [str(msvc_bin / "link.exe"), "/NOLOGO", "/DLL", "/NOENTRY", "/NODEFAULTLIB", "/MACHINE:X64",
             "/BREPRO", "/OUT:EcoFlowMonitorCounters.dll", "counters.res"],
            cwd=cwd, check=True, env=environment,
        )
        subprocess.run(
            [str(sdk_bin / "rc.exe"), "/nologo", "/l0409", "/fosetup.res", str(SOURCE / "setup.rc")],
            cwd=cwd, check=True, env=environment,
        )
        subprocess.run(
            [str(msvc_bin / "cl.exe"), "/nologo", "/std:c++17", "/permissive-", "/W4", "/WX", "/O2", "/MT", "/EHsc",
             "/DUNICODE", "/D_UNICODE", str(SOURCE / "setup.cpp"), "setup.res", "/link", "/SUBSYSTEM:WINDOWS",
             "/DEPENDENTLOADFLAG:0x800", "/DYNAMICBASE", "/NXCOMPAT", "/MANIFEST:EMBED",
             "/MANIFESTUAC:level='requireAdministrator' uiAccess='false'",
             f"/OUT:{HELPER_NAME}", "advapi32.lib", "shell32.lib", "ole32.lib", "uuid.lib"],
            cwd=cwd, check=True, env=environment,
        )
        target = OUTPUT / HELPER_NAME
        executable = cwd / HELPER_NAME
        with executable.open("rb") as binary:
            digest = hashlib.file_digest(binary, "sha256").hexdigest()
        sidecar = cwd / target.with_suffix(".sha256").name
        sidecar.write_text(digest + "\n", encoding="ascii")
        executable.replace(target)
        sidecar.replace(target.with_suffix(".sha256"))
    return target


def bundle_setup() -> tuple[Path, Path]:
    helper = build_setup()
    digest = helper.with_suffix(".sha256").read_text(encoding="ascii").strip()
    hook = OUTPUT / "setup_bundle_hook.py"
    hook.write_text(f"import sys\n\nsys._ecoflow_counter_setup_sha256 = {digest!r}\n", encoding="ascii")
    return helper, hook


if __name__ == "__main__":
    try:
        print(build_setup())
    except (KeyError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Counter setup build failed: {exc}")

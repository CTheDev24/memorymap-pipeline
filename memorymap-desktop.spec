from pathlib import Path
import ssl

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata


project_root = Path(SPECPATH)
package_root = project_root / "memorymap_pipeline"
datas = [
    (str(package_root / "desktop" / "assets"), "memorymap_pipeline/desktop/assets"),
    (str(package_root / "data" / "landmarks.v1.json"), "memorymap_pipeline/data"),
    (str(package_root / "desktop" / "viewer"), "memorymap_pipeline/desktop/viewer"),
]
# The build runtime may load an additional certificate trust policy beside
# ssl.py when constructing SSLContext. PyInstaller finds Python imports but
# cannot infer this PEM dependency. Preserve it beside the frozen ssl module.
ssl_policy = Path(ssl.__file__).with_name("codex-rejected-cas.pem")
if ssl_policy.is_file():
    datas.append((str(ssl_policy), "."))
datas += collect_data_files("rasterio")
datas += copy_metadata("osmnx", recursive=True)
hiddenimports = [
    "PySide6.QtWebChannel",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
] + collect_submodules("rasterio")
a = Analysis(
    ["memorymap_pipeline/desktop/__main__.py"], pathex=[], binaries=[], datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[], hooksconfig={}, runtime_hooks=[], excludes=[], noarchive=False,
)
# Qt uses Windows' system ICU API (unversioned exports). Build-host tools on
# PATH can supply an unrelated ICU DLL with version-suffixed exports instead.
# Never ship that same-named DLL and shadow the Windows component.
a.binaries = [entry for entry in a.binaries if entry[0].lower() != "icuuc.dll"]
# Pyogrio imports Cython helpers from native code, beyond Python's static import
# graph. Keep all its extension modules alongside the already collected GDAL DLLs.
collected_names = {entry[0].replace("\\", "/").lower() for entry in a.binaries}
for source, destination in collect_dynamic_libs("pyogrio", search_patterns=["*.pyd"]):
    target = (Path(destination) / Path(source).name).as_posix()
    if target.lower() not in collected_names:
        a.binaries.append((target, source, "BINARY"))
        collected_names.add(target.lower())
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="Trace Studio",
          icon=str(package_root / "desktop" / "assets" / "trace-studio.ico"), debug=False,
          bootloader_ignore_signals=False, strip=False, upx=True, console=False)

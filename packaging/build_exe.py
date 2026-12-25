"""
构建 AStock4A 桌面版单文件 exe。

用法（仓库根）：
    .venv\\Scripts\\python.exe packaging\\build_exe.py

产出：
    dist\\AStock4A.exe      单文件，拷到任意 Windows 机器双击即用

打包内容（严格排除敏感数据）：
  - backend 全部 .py 源码（保留目录结构，__file__ 链才正确）
  - frontend 静态资源（html/js）
  - seed/：从 examples + raw 干净种子生成的初始数据（无真实持仓/密钥）
  绝不打包：.env、backend/data 下任何真实数据、.secrets、profile/cases/snapshot 等。
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dist"
BUILD = ROOT / "build"
SEED = ROOT / "packaging" / "seed"
ENTRY = ROOT / "packaging" / "desktop_main.py"

# backend 下需要排除的目录（真实数据/缓存/密钥，一律不进包）
BACKEND_EXCLUDE_DIRS = {
    "data", "data-live", "__pycache__", ".tmp-diag", ".tmp-news-run2",
    ".workbuddy", "tools_internal",
}
BACKEND_EXCLUDE_FILES = {"desktop_main.pyc"}


def prepare_seed() -> None:
    """生成干净种子目录：平台种子 + 样例持仓/自选 + 默认配置。"""
    if SEED.exists():
        shutil.rmtree(SEED)
    (SEED / "raw").mkdir(parents=True)
    (SEED / "portfolio").mkdir(parents=True)

    # 公开种子（gitignore 明确允许入库的那几个）
    raw_src = ROOT / "backend" / "data" / "raw"
    for name in ("sectors_meta.json", "sector_bk_map.json",
                 "sector_klines_seed.json", "klines_extra.json",
                 "fed_register_2026-11-28.json"):
        p = raw_src / name
        if p.exists():
            shutil.copyfile(p, SEED / "raw" / name)
            print(f"  seed raw: {name}")

    # 样例持仓 / 自选 / 交易日历
    ex = ROOT / "examples"
    shutil.copyfile(ex / "holdings.example.json", SEED / "portfolio" / "holdings.json")
    shutil.copyfile(ex / "watchlist.example.json", SEED / "portfolio" / "watchlist.json")
    if (ex / "trading_calendar.example.json").exists():
        shutil.copyfile(ex / "trading_calendar.example.json",
                        SEED / "portfolio" / "trading_calendar.json")
    # 自动交易默认关闭
    (SEED / "portfolio" / "autotrade.json").write_text(
        '{"enabled": false, "max_positions": 12, "per_stock_amount": 50000}\n',
        encoding="utf-8")
    print("  seed portfolio: holdings / watchlist / trading_calendar / autotrade")

    # 默认 .env
    shutil.copyfile(ROOT / "packaging" / "desktop.env", SEED / "desktop.env")
    print("  seed: desktop.env")


def backend_datas() -> list[tuple[str, str]]:
    """把 backend 源码原样打进包，放 backend/ 下。"""
    datas: list[tuple[str, str]] = []
    src = ROOT / "backend"
    for path in src.rglob("*"):
        if path.is_dir():
            continue
        rel = path.relative_to(src)
        if any(part in BACKEND_EXCLUDE_DIRS for part in rel.parts):
            continue
        if path.name in BACKEND_EXCLUDE_FILES:
            continue
        # 只收源码与必要静态文件
        if path.suffix not in {".py", ".json"}:
            continue
        datas.append((str(path), str(Path("backend") / rel)))
    return datas


def frontend_datas() -> list[tuple[str, str]]:
    datas: list[tuple[str, str]] = []
    src = ROOT / "frontend"
    for name in ("index.html", "auth.js", "echarts.min.js",
                 "workspace.css", "workspace.js", "kline.css", "kline.js", "hithink_ui.js",
                 "autotrade.html", "config.html", "jobs.html", "ops.html"):
        p = src / name
        if p.exists():
            datas.append((str(p), str(Path("frontend") / name)))
    return datas


def hidden_imports() -> list[str]:
    """第三方依赖 + backend 全部模块。

    backend 必须进 PYZ：本环境下 onefile 解压目录里的松散 datas 文件不可读，
    从文件系统 import 会 ModuleNotFoundError。进 PYZ 后 importlib/runpy 从归档
    加载，稳定可靠。__file__ 链断裂的问题由 ASTOCK_FRONTEND_DIR 环境变量补齐
    （main.py 已支持），数据路径由 ASTOCK_DATA_DIR 补齐（data_paths 已支持）。
    """
    third_party = [
        "uvicorn", "uvicorn.loops.auto", "uvicorn.loops.asyncio",
        "uvicorn.protocols.http.auto", "uvicorn.protocols.http.h11_impl",
        "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on",
        "fastapi", "starlette", "pydantic", "anyio", "click", "h11",
        "apscheduler", "apscheduler.schedulers.background",
        "apscheduler.triggers.cron", "apscheduler.executors.pool",
        "PIL", "seed_payload",
    ]
    # backend 全部模块显式列出（collect_submodules 在 pathex 场景下收不到，
    # 必须按目录遍历 .py 文件）。这样 -m jobs.xxx / 动态 import 都能从 PYZ 加载。
    backend_mods: list[str] = []
    backend = ROOT / "backend"
    for p in backend.glob("*.py"):
        if p.stem != "__init__":
            backend_mods.append(p.stem)
    for subdir in ("config", "contracts", "datasource", "db", "engines",
                   "jobs", "producers", "scheduler", "tools"):
        d = backend / subdir
        if not d.is_dir():
            continue
        for p in d.glob("*.py"):
            if p.stem == "__init__":
                backend_mods.append(subdir)      # 包本身也要进 PYZ
            else:
                backend_mods.append(f"{subdir}.{p.stem}")
    return sorted(set(third_party + backend_mods))


def build() -> None:
    print("[1/4] 生成干净种子数据 + base64 载荷…")
    prepare_seed()
    import make_seed_payload
    make_seed_payload.build()

    print("[2/4] 收集打包清单…")
    # 全部内容都在 PYZ：种子+前端经 base64 编进 seed_payload，backend 模块进 hiddenimports。
    # 不放任何松散 datas —— 规避 onefile 解压目录 datas 文件不可读的问题。
    datas: list[tuple[str, str]] = []
    print("  内容全部进 PYZ（无松散数据文件）")

    print("[3/4] 生成 PyInstaller spec…")
    spec = ROOT / "packaging" / "AStock4A.spec"
    datas_repr = repr(datas)
    hidden_repr = repr(hidden_imports())
    spec.write_text(f"""# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

hidden = {hidden_repr}

a = Analysis(
    [r'{ENTRY}'],
    pathex=[r'{ROOT / "backend"}', r'{ROOT}'],
    binaries=[],
    datas={datas_repr},
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={{}},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas", "scipy"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(
    pyz, a.scripts, a.binaries, a.zipfiles, a.datas, [],
    name="AStock4A",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
""", encoding="utf-8")
    print(f"  spec: {spec}")

    print("[4/4] 调用 PyInstaller 构建（单文件 exe，可能需几分钟）…")
    import PyInstaller.__main__
    PyInstaller.__main__.run([
        str(spec),
        "--noconfirm",
        "--clean",
        "--distpath", str(OUT),
        "--workpath", str(BUILD),
    ])
    exe_path = OUT / "AStock4A.exe"
    if exe_path.exists():
        size_mb = exe_path.stat().st_size / 1024 / 1024
        print(f"\n构建完成：{exe_path}  ({size_mb:.1f} MB)")
    else:
        print("\n构建似乎未产出 exe，请检查上方日志。", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    build()

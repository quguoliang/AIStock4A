"""把种子数据和前端静态资源编码进一个 Python 模块。

目的：PyInstaller onefile 解压目录里的 datas 文件在某些 Windows 安全策略下
不可读（PermissionError）。把这些文件编成 base64 常量放进 PYZ，运行时从字符串
还原写到 exe 旁，完全不读解压目录文件，彻底绕开该问题。

输出：packaging/seed_payload.py  —— 会被作为源码模块打进 PYZ。
  PAYLOAD  : 种子（键为相对路径，desktop.env / raw/* / portfolio/*）
  FRONTEND : 前端静态资源（键为文件名）
"""
from __future__ import annotations

import base64
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SEED = HERE / "seed"
FRONTEND = ROOT / "frontend"
OUT = HERE / "seed_payload.py"


def _b64(p: Path) -> str:
    return base64.b64encode(p.read_bytes()).decode("ascii")


def build() -> None:
    seed: dict[str, str] = {}
    for p in sorted(SEED.rglob("*")):
        if p.is_file():
            seed[p.relative_to(SEED).as_posix()] = _b64(p)

    fe: dict[str, str] = {}
    for name in ("index.html", "auth.js", "echarts.min.js",
                 "workspace.css", "workspace.js", "kline.css", "kline.js", "hithink_ui.js",
                 "autotrade.html", "config.html", "jobs.html", "ops.html"):
        p = FRONTEND / name
        if p.is_file():
            fe[name] = _b64(p)

    body = [
        '"""自动生成的载荷（base64）。由 make_seed_payload.py 生成，勿手改。"""',
        "PAYLOAD = {",
    ]
    for rel in sorted(seed):
        body.append(f"    {rel!r}: {seed[rel]!r},")
    body.append("}")
    body.append("FRONTEND = {")
    for name in sorted(fe):
        body.append(f"    {name!r}: {fe[name]!r},")
    body.append("}")
    # db/schema.sql：scheduler 初始化需要，PYZ 模块 __file__ 失效，运行时落地
    schema = ROOT / "backend" / "db" / "schema.sql"
    body.append(f"SCHEMA_SQL = {_b64(schema)!r}\n" if schema.is_file() else "SCHEMA_SQL = ''\n")
    OUT.write_text("\n".join(body), encoding="utf-8")
    print(f"生成 {OUT}：种子 {len(seed)} + 前端 {len(fe)} 个文件，"
          f"{OUT.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    build()

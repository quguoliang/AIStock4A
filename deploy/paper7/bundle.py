"""构建独立模拟包。只包含显式允许的模块、冻结的模拟记录和指数预热日历。"""
from pathlib import Path
from hashlib import sha256
import io
import json
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[2]
MODULES = {
    "": "data_paths env_loader notify",
    "config": "universe",
    "datasource": "__init__ base fallback hithink market_dump nethttp netproxy",
    "engines": "__init__ stage pivot livermore_key",
    "jobs": "__init__ paper_dual paper_market paper_stream paper_cloud paper_lab strategy_lab",
    "strategy_lab": "__init__ allocation combo combo_signals exit_rules follow history paper portfolio research signals timing",
    "scheduler": "calendar",
}


def bundle(target,seed):
    manifest = {}
    with tarfile.open(target,"x:gz") as archive:
        def add(name,content):
            info = tarfile.TarInfo(str(name))
            info.size = len(content)
            info.mode = 0o644
            archive.addfile(info,io.BytesIO(content))
            manifest[str(name)] = sha256(content).hexdigest()
        for folder,modules in MODULES.items():
            for mod in modules.split():
                path = Path("backend")/folder/(mod+".py")
                add(path,(ROOT/path).read_bytes())
        # 仅导入交易日历。不引入业务调度入口、数据库、持仓和自动交易模块。
        for folder in ("scheduler","config"):
            add("backend/"+folder+"/__init__.py",b"")
        for suffix in ("service","timer"):
            unit = "aistock4a-paper7."+suffix
            add(unit,(ROOT/"deploy/paper7"/unit).read_bytes())
        for name in ("aistock4a-lab.service","aistock4a-lab.timer","aistock4a-lab.path","lab.nginx.conf"):
            add(name,(ROOT/"deploy/paper7"/name).read_bytes())
        if seed:
            data = ROOT/"backend/data"
            paths = sorted((data/"paper7/sessions").glob("????-??-??.json"))
            if not paths:
                raise ValueError("缺少模拟收盘记录")
            for path in paths:
                if json.loads(path.read_text())["input"]["day"]!=path.stem:
                    raise ValueError("模拟收盘记录日期不符")
                add("seed/paper7/sessions/"+path.name,path.read_bytes())
            add("seed/cache/paper7/bench.json",(data/"cache/paper7/bench.json").read_bytes())
        add("SHA256SUMS","".join(f"{digest}  {name}\n" for name,digest in manifest.items()).encode())


if __name__=="__main__":
    bundle(sys.argv[1],"--seed" in sys.argv[2:])

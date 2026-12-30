"""打交付用的压缩包：python pack.py，生成 dist/碎片学习卡.zip。只放运行需要的文件。"""
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODULES = ["app", "check", "formula", "generate", "llm", "mastery", "material", "store", "topics"]
FILES = [f"{name}.py" for name in MODULES] + ["README.md", "requirements.txt"]
FOLDERS = ["demo", "web"]
# 压缩包里面的文件夹用英文名，免得个别解压软件把中文名解成乱码
INSIDE = "learning-cards"


def main():
    forgotten = {path.name for path in ROOT.glob("*.py")} - {*FILES, "pack.py"}
    if forgotten:
        print(f"这些文件不在清单里，先决定要不要放进去：{'、'.join(sorted(forgotten))}")
        return 1
    paths = [ROOT / name for name in FILES]
    paths += [path for folder in FOLDERS for path in sorted((ROOT / folder).rglob("*")) if path.is_file()]
    target = ROOT / "dist" / "碎片学习卡.zip"
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as package:
        for path in paths:
            name = path.relative_to(ROOT).as_posix()
            package.write(path, f"{INSIDE}/{name}")
            print(f"{path.stat().st_size:>9}  {INSIDE}/{name}")
    print(f"{target}：{len(paths)} 个文件，{target.stat().st_size / 1024:.0f} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())

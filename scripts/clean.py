"""清理构建与运行产物。

技能上传入口会拦截二进制（.pyc/.zip/.db 等），所以打包前必须执行 `--check`。
技能包只读知识库放在 references/；证据台账与 MCP 源注册表默认写系统临时目录，
不随技能包分发，本工具只清理包内的构建与运行残留。
"""

import os
import shutil
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DIRS_TO_REMOVE = [
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    "dist",
    "build",
]

ARTIFACT_SUFFIXES = (".pyc", ".pyo", ".zip", ".db", ".sqlite", ".sqlite3", ".log", ".tmp")

# 技能包零二进制：技能上传入口拒一切图片；市场头像是专家包素材，不属于技能包。
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico")
AVATAR_REL = "avatars/expert.png"
DOC_ASSET_REL = "assets/cover.png"

# 用户台账默认写系统临时目录，不在技能包内；这里保留空清单供旧调用方兼容。
LOCAL_DATA_FILES = []

# 打包脚本与本地工具不随包发布：它们会引入包外依赖
NON_SHIPPED_FILES = ["build_skill_package.py"]

_SKIP_DIRS = {".git", "node_modules", ".venv", "venv"}


def _rel(path):
    return os.path.relpath(path, PROJECT_ROOT).replace("\\", "/")


def _is_local_data(rel):
    return rel in LOCAL_DATA_FILES


def _walk():
    for root, dirs, files in os.walk(PROJECT_ROOT):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        yield root, dirs, files


def _is_runtime_data_dir(rel_dir, name):
    """只读知识库平铺在 references/，其中不应出现任何运行期子目录。"""
    return (rel_dir.startswith("references/") or rel_dir == "references") and bool(name)


def _find_artifacts(include_local_data=False):
    bad_dirs, bad_files = [], []
    for root, dirs, files in _walk():
        rel_dir = _rel(root)
        for name in dirs:
            if name in DIRS_TO_REMOVE or _is_runtime_data_dir(rel_dir, name):
                bad_dirs.append(os.path.join(root, name))
        for name in files:
            path = os.path.join(root, name)
            rel = _rel(path)
            if rel in (AVATAR_REL, DOC_ASSET_REL):
                continue
            if name.endswith(ARTIFACT_SUFFIXES) or name.lower().endswith(IMAGE_SUFFIXES) \
                    or ".tmp" in name:
                bad_files.append(path)
            elif include_local_data and _is_local_data(rel):
                bad_files.append(path)
    return bad_dirs, bad_files


def clean(include_local_data=False):
    removed = []
    bad_dirs, bad_files = _find_artifacts(include_local_data)
    for path in bad_dirs:
        shutil.rmtree(path, ignore_errors=True)
        removed.append(_rel(path))
    for path in bad_files:
        if os.path.exists(path):
            os.remove(path)
            removed.append(_rel(path))
    return removed


def check(include_local_data=False):
    """只报告不清理，返回需要处理的相对路径列表。"""
    bad_dirs, bad_files = _find_artifacts(include_local_data)
    return [_rel(p) for p in bad_dirs + bad_files]


def lint_package():
    """打包前的结构自检：入口文件必须齐、不能有裸二进制、目录层级不得超限。"""
    problems = []
    required = ["SKILL.md", "README.md", "CHANGELOG.md",
                "scripts/mcp_server.py", "scripts/config.json",
                "scripts/run_tests.py", "scripts/clean.py",
                "scripts/requirements.txt", "scripts/pytest.ini"]
    for name in required:
        if not os.path.exists(os.path.join(PROJECT_ROOT, name)):
            problems.append("缺少入口文件: " + name)
    for sub in ("scripts", "references", "templates", "tests"):
        if not os.path.isdir(os.path.join(PROJECT_ROOT, sub)):
            problems.append("缺少目录: " + sub)
    for root, dirs, files in _walk():
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        rel_dir = _rel(root)
        if rel_dir != "." and len(rel_dir.split("/")) > 2:
            problems.append("目录层级超限: " + rel_dir)
        for name in files:
            rel = _rel(os.path.join(root, name))
            if rel in (AVATAR_REL, DOC_ASSET_REL):
                continue
            if len(rel.split("/")) > 2:
                problems.append("文件层级超限: " + rel)
            if name.lower().endswith(IMAGE_SUFFIXES):
                problems.append("技能包不允许图片: " + rel)
            elif name.endswith((".pyc", ".pyo", ".db", ".sqlite", ".zip")):
                problems.append("二进制产物: " + rel)
    return problems


if __name__ == "__main__":
    include_data = "--all" in sys.argv
    if "--check" in sys.argv:
        issues = check(include_data)
        problems = lint_package()
        for item in issues + problems:
            print("  " + item)
        if issues or problems:
            print("发现 %d 个待清理项 / %d 个结构问题" % (len(issues), len(problems)))
            sys.exit(1)
        print("干净：无二进制、无运行期产物、结构完整")
        sys.exit(0)
    removed = clean(include_data)
    if include_data:
        print("警告：--all 已一并移除用户数据（含证据台账与 MCP 源注册表）")
    print("已清理 %d 项" % len(removed))
    for item in removed:
        print("  " + item)
    sys.exit(0)

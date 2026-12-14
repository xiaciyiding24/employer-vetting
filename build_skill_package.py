# -*- coding: utf-8 -*-
"""build_skill_package.py — 按 WorkBuddy 技能包规范构建与校验 employer-vetting。

平台解析限制：Skill 包仅支持两级目录（根目录/二级目录/文件），不得再嵌套。
包内结构：
    employer-vetting/
    ├── SKILL.md, mcp_server.py, config.json, README.md, CHANGELOG.md, …
    ├── core/ sources/ analysis/ output/ workflows/ tests/
    └── references/ (knowledge-base.md + 静态知识 JSON)

产物输出到上一级「skill of me」目录，构建后重开 zip 终检。
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile

sys.dont_write_bytecode = True
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

NAME = "employer-vetting"
ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.dirname(ROOT)
ROOT_FILES = ["SKILL.md", "README.md", "CHANGELOG.md"]
SUB_DIRS = ["scripts", "references", "templates", "tests"]
REQUIRED_SCRIPTS = ["mcp_server.py", "config.json", "run_tests.py", "clean.py",
                    "requirements.txt", "pytest.ini", "analysis.py", "output.py",
                    "workflows.py", "pipeline.py", "scope.py", "models.py", "utils.py"]
REQUIRED_TEMPLATES = ["report-template.md", "checklist-template.md"]
DATA_FILES = {"risk_taxonomy.json", "platforms.json", "legal_reference.json",
              "salary_benchmarks.json", "unit_types.json"}
BANNED_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".git", "__MACOSX",
               "node_modules", ".venv", "venv", "dist", "build"}
BANNED_NAMES = {".DS_Store", "Thumbs.db", "nul", "desktop.ini", ".env"}
BANNED_SUFFIX = (".pyc", ".pyo", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
                 ".log", ".tmp", ".db", ".sqlite", ".sqlite3", ".pdf", ".doc", ".docx",
                 ".ppt", ".pptx", ".xls", ".xlsx", ".gz", ".exe", ".dll", ".so", ".dylib", ".zip")
ALLOWED_EXT = {".py", ".md", ".json", ".ini", ".txt", ".cfg", ".yaml", ".yml",
               ".js", ".sh", ".toml", ".example"}
EXTRA_TEXT_FILES = {".env.example"}
FRONTMATTER_FIELDS = ["name", "display_name", "display_name_en", "description",
                      "description_zh", "description_en", "version", "author"]
MAX_ZIP_BYTES = 5 * 1024 * 1024


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def skill_md(root):
    return open(os.path.join(root, "SKILL.md"), encoding="utf-8").read()


def frontmatter(text):
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return match.group(1) if match else ""


def fm_value(text, key):
    match = re.search(r"^%s:\s*(\S.*?)\s*$" % re.escape(key), frontmatter(text), re.M)
    return match.group(1) if match else ""


def version(root=ROOT):
    return fm_value(skill_md(root), "version")


def tool_count(root):
    """从根目录 mcp_server.py 的 TOOLS 字面量数工具，不导入模块。"""
    path = os.path.join(root, "scripts", "mcp_server.py")
    try:
        tree = ast.parse(open(path, encoding="utf-8").read())
    except (OSError, SyntaxError):
        return 0
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "TOOLS" for t in node.targets):
            if isinstance(node.value, ast.List):
                return len(node.value.elts)
    return 0


def list_items(block, key):
    match = re.search(r"^%s:\s*\n((?:[ \t]*-\s+.*\n?)+)" % re.escape(key), block, re.M)
    return [ln.strip()[2:].strip().strip('"') for ln in match.group(1).splitlines()] if match else []


def check_frontmatter(root):
    problems = []
    text = skill_md(root)
    block = frontmatter(text)
    if not block:
        return ["缺少 SKILL.md YAML frontmatter"]
    for field in FRONTMATTER_FIELDS:
        if not re.search(r"^%s:" % re.escape(field), block, re.M):
            problems.append("frontmatter 缺必填字段 " + field)
    if fm_value(text, "name") != NAME:
        problems.append("frontmatter name 必须是 %s" % NAME)
    if not re.match(r"^\d+\.\d+\.\d+$", fm_value(text, "version")):
        problems.append("frontmatter version 须为语义化版本")
    for field in ("examples_zh", "examples_en"):
        items = list_items(block, field)
        if len(items) != 3:
            problems.append("frontmatter %s 须恰好 3 条，当前 %d" % (field, len(items)))
        elif not all(items):
            problems.append("frontmatter %s 含空条目" % field)
    for ref in ("@references/knowledge-base.md", "@references/", "scripts/", "templates/"):
        if ref not in text:
            problems.append("SKILL.md 正文未引用 " + ref)
    return problems


def check_structure(root):
    problems = []
    for name in ROOT_FILES:
        if not os.path.isfile(os.path.join(root, name)):
            problems.append("缺根目录文件 " + name)
    for name in SUB_DIRS:
        if not os.path.isdir(os.path.join(root, name)):
            problems.append("缺二级目录 " + name)
    for name in REQUIRED_SCRIPTS:
        if not os.path.isfile(os.path.join(root, "scripts", name)):
            problems.append("缺 scripts/" + name)
    for name in REQUIRED_TEMPLATES:
        if not os.path.isfile(os.path.join(root, "templates", name)):
            problems.append("缺 templates/" + name)
    for name in (".codebuddy-plugin", "agents", "avatars", "_meta.json"):
        if os.path.exists(os.path.join(root, name)):
            problems.append("技能包不应包含 " + name)
    refs = os.path.join(root, "references")
    if not os.path.isfile(os.path.join(refs, "knowledge-base.md")):
        problems.append("缺 references/knowledge-base.md")
    if os.path.isdir(os.path.join(refs, "data")):
        problems.append("references/data/ 形成三级目录，知识 JSON 必须平铺在 references/")
    for name in REQUIRED_TEMPLATES:
        if not os.path.isfile(os.path.join(root, "templates", name)):
            problems.append("缺 templates/" + name)
    for name in DATA_FILES:
        path = os.path.join(refs, name)
        if not os.path.isfile(path):
            problems.append("缺 references/" + name)
        else:
            try:
                load_json(path)
            except json.JSONDecodeError:
                problems.append("references/%s 不是合法 JSON" % name)
    return problems


def check_depth(root):
    """平台硬性限制：任何文件/目录不得超过『根目录/二级目录』两级。"""
    problems = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in BANNED_DIRS]
        rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
        if rel_dir != "." and len(rel_dir.split("/")) > 2:
            problems.append("目录层级超限: " + rel_dir)
        for name in filenames:
            rel = name if rel_dir == "." else rel_dir + "/" + name
            if len(rel.split("/")) > 2:
                problems.append("文件层级超限: " + rel)
    return problems


def check_version_chain(root):
    ver = version(root)
    problems = []
    for rel in ("scripts/config.json", "references/unit_types.json"):
        path = os.path.join(root, rel)
        if os.path.isfile(path) and str(load_json(path).get("version")) != ver:
            problems.append("%s 版本 != %s" % (rel, ver))
    readme = os.path.join(root, "README.md")
    if os.path.isfile(readme) and ("当前版本：**%s**" % ver) not in open(readme, encoding="utf-8").read():
        problems.append("README.md 未标注当前版本 %s" % ver)
    changelog = os.path.join(root, "CHANGELOG.md")
    if os.path.isfile(changelog):
        match = re.search(r"^##\s*\[([^\]]+)\]", open(changelog, encoding="utf-8").read(), re.M)
        if not match or match.group(1) != ver:
            problems.append("CHANGELOG.md 最新版本 != %s" % ver)
    return problems


def check_docs(root):
    problems = []
    count = tool_count(root)
    if count <= 0:
        return ["mcp_server.py 找不到 TOOLS 列表"]
    meta = re.search(r"^\s*mcp_tools:\s*(\d+)", frontmatter(skill_md(root)), re.M)
    if not meta or int(meta.group(1)) != count:
        problems.append("SKILL.md metadata.mcp_tools != %d" % count)
    readme = os.path.join(root, "README.md")
    if os.path.isfile(readme) and ("MCP 工具（%d 个）" % count) not in open(readme, encoding="utf-8").read():
        problems.append("README.md 未写实际工具数 %d" % count)
    return problems


def is_banned(rel, size):
    normalized = rel.replace("\\", "/")
    name = os.path.basename(normalized).lower()
    ext = os.path.splitext(name)[1]
    if name in BANNED_NAMES:
        return "禁止文件 " + name
    if ext in BANNED_SUFFIX:
        return "二进制扩展名 " + ext
    if ext and ext not in ALLOWED_EXT:
        return "非白名单扩展名 " + ext
    if not ext and name not in EXTRA_TEXT_FILES:
        return "无扩展名文件 " + name
    return ""


def copy_skill(root, staged):
    """只复制规范内文件；构建脚本自身不入包。"""
    problems = []
    for name in ROOT_FILES:
        src = os.path.join(root, name)
        reason = is_banned(name, os.path.getsize(src)) if os.path.isfile(src) else "文件缺失"
        if reason:
            problems.append("%s -> %s" % (name, reason))
            continue
        shutil.copy2(src, os.path.join(staged, name))
    for top in SUB_DIRS:
        src = os.path.join(root, top)
        if not os.path.isdir(src):
            continue
        for dirpath, dirnames, filenames in os.walk(src):
            dirnames[:] = sorted(d for d in dirnames if d not in BANNED_DIRS)
            rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
            for fname in sorted(filenames):
                rel = rel_dir + "/" + fname
                if os.path.basename(rel) in BANNED_NAMES:
                    continue
                abspath = os.path.join(dirpath, fname)
                reason = is_banned(rel, os.path.getsize(abspath))
                if reason:
                    problems.append("%s -> %s" % (rel, reason))
                    continue
                dest = os.path.join(staged, rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copy2(abspath, dest)
    return problems


def check_staged(parent):
    problems = []
    top = os.listdir(parent)
    if len(top) != 1 or top[0] != NAME:
        return ["zip 顶层必须是单一 %s/ 目录，实际 %s" % (NAME, top)]
    root = os.path.join(parent, NAME)
    problems.extend(check_frontmatter(root))
    problems.extend(check_structure(root))
    problems.extend(check_depth(root))
    problems.extend(check_version_chain(root))
    problems.extend(check_docs(root))
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in BANNED_DIRS]
        for fname in filenames:
            abspath = os.path.join(dirpath, fname)
            rel = os.path.relpath(abspath, root).replace("\\", "/")
            reason = is_banned(rel, os.path.getsize(abspath))
            if reason:
                problems.append("包内 %s -> %s" % (rel, reason))
    return problems


def check_source():
    return (check_frontmatter(ROOT) + check_structure(ROOT) + check_depth(ROOT)
            + check_version_chain(ROOT) + check_docs(ROOT))


def build():
    problems = check_source()
    if problems:
        print("规范自检未通过：")
        for item in problems:
            print("  - " + item)
        raise SystemExit(1)

    tmp = tempfile.mkdtemp(prefix="ev-skill-build-")
    staged = os.path.join(tmp, NAME)
    os.makedirs(staged, exist_ok=True)
    try:
        for item in copy_skill(ROOT, staged)[:20]:
            print("已拦截: " + item)
        stage_problems = check_staged(tmp)
        if stage_problems:
            print("暂存包校验未通过：")
            for item in stage_problems:
                print("  - " + item)
            raise SystemExit(1)

        os.makedirs(OUT_DIR, exist_ok=True)
        zip_path = os.path.join(OUT_DIR, "%s-skill-%s.zip" % (NAME, version()))
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for dirpath, dirnames, filenames in os.walk(tmp):
                dirnames[:] = [d for d in dirnames if d not in BANNED_DIRS]
                for fname in sorted(filenames):
                    abspath = os.path.join(dirpath, fname)
                    zf.write(abspath, os.path.relpath(abspath, tmp).replace("\\", "/"))
        size = os.path.getsize(zip_path)
        if size > MAX_ZIP_BYTES:
            raise SystemExit("包体积 %.1fMB 超过 %.0fMB 上限" % (size / 1024 / 1024, MAX_ZIP_BYTES / 1024 / 1024))
        print("包体积 %.1fMB" % (size / 1024 / 1024))
        verify(zip_path, quiet=False)
        return zip_path
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def verify(zip_path, quiet=True):
    extract = tempfile.mkdtemp(prefix="ev-skill-verify-")
    ok = True
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            zf.extractall(extract)
        problems = check_staged(extract)
        if os.path.getsize(zip_path) > MAX_ZIP_BYTES:
            problems.append("包体积超过上限")
        if problems:
            ok = False
            print("包内校验失败：")
            for item in problems:
                print("  - " + item)
        max_depth = max(len(n.rstrip("/").split("/")) - 1 for n in names if n)
        print("包内条目 %d，顶层 %s，最大层级 %d" %
              (len(names), sorted({n.split("/")[0] for n in names if n}), max_depth))
        if not quiet:
            print("结果：" + ("通过" if ok else "不通过"))
        return ok
    finally:
        shutil.rmtree(extract, ignore_errors=True)


if __name__ == "__main__":
    if "--verify" in sys.argv:
        target = os.path.join(OUT_DIR, "%s-skill-%s.zip" % (NAME, version()))
        if not os.path.exists(target):
            raise SystemExit("包不存在，先构建：" + target)
        sys.exit(0 if verify(target, quiet=False) else 1)
    else:
        print("已产出技能包：" + build())

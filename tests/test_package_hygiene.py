"""WorkBuddy 技能包规范守卫（官方 docs/skill）。

官方基础结构：根目录 SKILL.md + references/ + scripts/ + templates/（可选），
平台限制目录层级不超过两级（根目录/二级目录/文件）。
本测试锁死：frontmatter 字段、子资源目录、目录深度、版本链、工具数与零二进制。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = SKILL_ROOT / "scripts"
REFS_ROOT = SKILL_ROOT / "references"
TEMPLATES_ROOT = SKILL_ROOT / "templates"
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico"}
BINARY_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".zip", ".exe", ".dll", ".so", ".dylib"}
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".git", ".venv", "node_modules"}
REQUIRED_DATA = {"risk_taxonomy.json", "platforms.json", "legal_reference.json",
                 "salary_benchmarks.json", "unit_types.json"}
REQUIRED_SCRIPTS = ["mcp_server.py", "config.json", "run_tests.py", "clean.py",
                    "requirements.txt", "pytest.ini", "analysis.py", "output.py",
                    "workflows.py", "pipeline.py", "scope.py", "models.py", "utils.py"]


def _frontmatter(text: str) -> str:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return match.group(1) if match else ""


def _frontmatter_value(text: str, key: str) -> str:
    match = re.search(r"^%s:\s*(\S.*?)\s*$" % re.escape(key), _frontmatter(text), re.M)
    return match.group(1) if match else ""


def _list_items(block: str, key: str) -> list:
    match = re.search(r"^%s:\s*\n((?:[ \t]*-\s+.*\n?)+)" % re.escape(key), block, re.M)
    if not match:
        return []
    return [line.strip()[2:].strip().strip('"') for line in match.group(1).splitlines()]


def test_official_structure():
    """官方基础结构：根 SKILL.md + references/ + scripts/ + templates/。"""
    assert (SKILL_ROOT / "SKILL.md").is_file()
    assert (SKILL_ROOT / "README.md").is_file()
    assert (SKILL_ROOT / "CHANGELOG.md").is_file()
    for name in REQUIRED_SCRIPTS:
        assert (SCRIPTS_ROOT / name).is_file(), name
    assert (REFS_ROOT / "knowledge-base.md").is_file()
    assert (TEMPLATES_ROOT / "report-template.md").is_file()
    assert (TEMPLATES_ROOT / "checklist-template.md").is_file()
    for name in (".codebuddy-plugin", "agents", "avatars", "_meta.json"):
        assert not (SKILL_ROOT / name).exists(), name


def test_directory_depth_is_at_most_two():
    """平台解析限制：根目录/二级目录/文件，禁止三级及以上嵌套。"""
    too_deep = []
    for path in SKILL_ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(SKILL_ROOT)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]):
            continue
        if len(rel.parts) > 2:
            too_deep.append(str(rel))
    assert not too_deep, too_deep


def test_source_folder_binary_free():
    """技能上传入口拒一切图片与二进制，源目录必须零二进制。"""
    offenders = []
    for path in SKILL_ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(SKILL_ROOT)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]):
            continue
        if rel.as_posix() == "assets/cover.png":
            continue
        if path.suffix.lower() in IMAGE_SUFFIXES or path.suffix.lower() in BINARY_SUFFIXES:
            offenders.append(str(rel))
    assert not offenders, offenders


def test_skill_frontmatter_follows_official_schema():
    """官方必填字段齐全，examples_zh/en 各 3 条，name 与包名一致。"""
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    block = _frontmatter(text)
    assert block, "缺少 YAML frontmatter"
    for key in ("name", "display_name", "display_name_en", "description",
                "description_zh", "description_en", "version", "author"):
        assert re.search(r"^%s:" % re.escape(key), block, re.M), key
    assert _frontmatter_value(text, "name") == "employer-vetting"
    assert re.match(r"^\d+\.\d+\.\d+$", _frontmatter_value(text, "version"))
    assert len(_list_items(block, "examples_zh")) == 3
    assert len(_list_items(block, "examples_en")) == 3


def test_display_name_is_unique_in_workspace():
    """平台要求同类型资产展示名唯一：不得与其他技能包重名。

    专家包 `employer-vetting` 已占用「雇主背调 · 求职避雷调查官」，
    技能包必须用不同展示名，否则上传解析失败。
    """
    display = _frontmatter_value((SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8"),
                                 "display_name").strip().strip('"')
    assert display, "display_name 不能为空"
    assert display != "雇主背调 · 求职避雷调查官", "展示名与专家包重名，会导致解析失败"

    workspace = SKILL_ROOT.parent
    conflicts = []
    for other in sorted(workspace.glob("*/SKILL.md")):
        if other.parent == SKILL_ROOT:
            continue
        block = _frontmatter(other.read_text(encoding="utf-8"))
        name = re.search(r"^display_name:\s*(.+?)\s*$", block, re.M)
        if name and name.group(1).strip().strip('"') == display:
            conflicts.append(str(other.parent.name))
    assert not conflicts, f"展示名与其他技能包重复: {conflicts}"


def test_sub_resources_are_referenced():
    """SKILL.md 必须按官方方式引用三类子资源。"""
    text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    for field in ("@references/knowledge-base.md", "@references/", "scripts/", "templates/"):
        assert field in text, field


def test_references_are_readable():
    """参考知识库齐全且为合法 JSON。"""
    for name in REQUIRED_DATA:
        path = REFS_ROOT / name
        assert path.is_file(), path
        json.loads(path.read_text(encoding="utf-8"))


def test_version_chain_matches_changelog():
    """SKILL.md / config / unit_types / README / CHANGELOG 版本一致。"""
    skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    ver = _frontmatter_value(skill, "version")
    assert ver
    config = json.loads((SCRIPTS_ROOT / "config.json").read_text(encoding="utf-8"))
    units = json.loads((REFS_ROOT / "unit_types.json").read_text(encoding="utf-8"))
    assert config.get("version") == ver
    assert units.get("version") == ver
    assert "当前版本：**%s**" % ver in (SKILL_ROOT / "README.md").read_text(encoding="utf-8")
    changelog = (SKILL_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    first = re.search(r"^##\s*\[([^\]]+)\]", changelog, re.M)
    assert first and first.group(1) == ver, first.group(1) if first else "缺 CHANGELOG 标题"


def test_tool_count_is_documented():
    """mcp_server 的 TOOLS 数量必须与 SKILL 元数据、README 一致。"""
    import mcp_server

    count = len(mcp_server.TOOLS)
    assert count == 25, count
    skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    meta = re.search(r"^\s*mcp_tools:\s*(\d+)", _frontmatter(skill), re.M)
    assert meta and int(meta.group(1)) == count
    assert f"MCP 工具（{count} 个）" in (SKILL_ROOT / "README.md").read_text(encoding="utf-8")


def test_routing_docs_match_ambiguous_bucket():
    """SKILL.md 不能再说“分不出来只归第一家”——歧义短名不归任何一家。"""
    skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "只归第一家" not in skill
    assert "歧义桶" in skill and "不归任何一家" in skill


def test_clean_tool_flags_images(tmp_path, monkeypatch):
    """技能包零二进制：clean.py 必须把误入的图片报为问题。"""
    import clean

    monkeypatch.setattr(clean, "PROJECT_ROOT", tmp_path)
    (tmp_path / "stray.png").write_bytes(b"fake-png")
    (tmp_path / "SKILL.md").write_text("# 入口", encoding="utf-8")

    artifacts = clean.check()
    problems = clean.lint_package()
    assert any(p.endswith("stray.png") for p in artifacts + problems)

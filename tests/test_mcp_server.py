"""MCP Server 的端到端子进程测试。

★ 一定要起真子进程走管道：在进程内直接调 handle_request() 只能验逻辑，
  验不出"协议帧到底有没有发到 stdout"这类致命 bug——
  比如导入期把 stdout 改道、或者响应被库里某句 print 混进去，
  进程内测试全绿，宿主却一个字节都收不到。
这里同时断言：stdout 每一行都是合法 JSON-RPC，且没有任何非协议内容。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "scripts" / "mcp_server.py"
PASTE = ("测试公司A 面试要我按他们的思路做完整投放方案，交了就说没通过；"
         "常态 22 点才下班，加班费一分钱没有")


class _Pipe:
    """最小行分隔 JSON-RPC 客户端：写一行、读一行，带超时。"""

    def __init__(self, proc):
        self.proc = proc
        self.seq = 0

    def send(self, method, params=None, notification=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if notification:
            self._write(msg)
            return None
        self.seq += 1
        msg["id"] = self.seq
        self._write(msg)
        line = self.proc.stdout.readline()
        if not line:
            raise AssertionError(f"{method} 没有收到任何响应（stderr 见进程输出）")
        return json.loads(line)

    def _write(self, msg):
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()


@pytest.fixture()
def server(tmp_path):
    env = dict(os.environ,
               PYTHONDONTWRITEBYTECODE="1",
               EMPLOYER_VETTING_DATA_DIR=str(tmp_path / "data"),
               EMPLOYER_VETTING_EXPORT_DIR=str(tmp_path / "export"))
    proc = subprocess.Popen([sys.executable, str(SERVER)], cwd=str(ROOT), env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", bufsize=1)
    yield _Pipe(proc)
    try:
        proc.stdin.close()
    except (OSError, ValueError):
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def test_initialize_handshake(server):
    resp = server.send("initialize", {"protocolVersion": "2024-11-05",
                                      "capabilities": {},
                                      "clientInfo": {"name": "pytest", "version": "0"}})
    assert resp["result"]["serverInfo"]["name"] == "employer-vetting"
    assert resp["result"]["capabilities"]["tools"]
    server.send("notifications/initialized", {}, notification=True)
    assert server.send("ping")["result"] == {}


def test_tools_list_shape(server):
    server.send("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "pytest"}})
    tools = server.send("tools/list")["result"]["tools"]
    assert len(tools) >= 20
    names = {t["name"] for t in tools}
    # 三层架构的每个环节都要有对应工具，缺一个就意味着宿主调不到那一层
    assert {"run_vetting", "collect_evidence", "build_checklist", "mcp_sources",
            "analyze_overtime", "analyze_salary", "analyze_recruitment",
            "analyze_reviews", "compare_evidence", "timeline_evidence",
            "unit_types", "unit_playbook", "identify_unit_type"} <= names
    for tool in tools:
        assert tool["description"], tool["name"]
        assert tool["inputSchema"]["type"] == "object", tool["name"]


def test_run_vetting_over_stdio_returns_real_findings(server):
    server.send("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "pytest"}})
    resp = server.send("tools/call", {"name": "run_vetting", "arguments": {
        "request": "背调测试公司A", "layers": ["manual"], "pasted_texts": [PASTE],
        "formats": ["dialog"]}})
    assert resp["result"]["isError"] is False
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert payload["ok"] is True
    assert "雇主背调" in payload["dialog"]
    hits = {d["code"] for d in payload["report"]["dimensions"] if d["score"] > 0}
    assert {"overtime_996", "hr_scheme_theft"} <= hits, hits


def test_unknown_tool_is_error_not_crash(server):
    server.send("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "pytest"}})
    resp = server.send("tools/call", {"name": "no_such_tool", "arguments": {}})
    assert resp["result"]["isError"] is True
    # 协议循环必须还活着
    assert server.send("ping")["result"] == {}


def test_unknown_method_returns_jsonrpc_error(server):
    server.send("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "pytest"}})
    resp = server.send("bogus/method")
    assert resp["error"]["code"] == -32601


def test_stdout_carries_only_protocol_frames(tmp_path):
    """喂一行垃圾 JSON 再正常握手：stdout 必须仍然逐行可解析。

    任何混进 stdout 的日志都会让宿主把整个会话判死，所以这条是硬检查。
    """
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
               EMPLOYER_VETTING_DATA_DIR=str(tmp_path / "data"),
               EMPLOYER_VETTING_EXPORT_DIR=str(tmp_path / "export"))
    proc = subprocess.Popen([sys.executable, str(SERVER)], cwd=str(ROOT), env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", bufsize=1)
    frames = [
        {"jsonrpc": "2.0", "method": "initialize", "id": 1,
         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "pytest"}}},
        "this is not json at all",
        {"jsonrpc": "2.0", "method": "tools/list", "id": 2},
        {"jsonrpc": "2.0", "method": "tools/call", "id": 3,
         "params": {"name": "health_check", "arguments": {}}},
    ]
    for frame in frames:
        line = frame if isinstance(frame, str) else json.dumps(frame, ensure_ascii=False)
        proc.stdin.write(line + "\n")
    proc.stdin.flush()
    proc.stdin.close()

    lines, err = [], b""
    deadline = time.time() + 30
    while len(lines) < len(frames):
        if time.time() > deadline:
            break
        line = proc.stdout.readline()
        if not line:
            break
        lines.append(line)
    proc.wait(timeout=10)
    err = proc.stderr.read().encode("utf-8", "replace") if proc.stderr else b""

    assert len(lines) == len(frames), (len(lines), lines, err[:400])
    parsed = [json.loads(l) for l in lines]
    assert parsed[0]["id"] == 1
    assert parsed[1]["error"]["code"] == -32700        # 坏行有回应，不吞掉后面的帧
    assert parsed[2]["id"] == 2 and parsed[2]["result"]["tools"]
    assert parsed[3]["id"] == 3
    assert not any(not l.strip().startswith("{") for l in lines)
    assert "Traceback" not in err.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# 单位类型工具（catalog / playbook / identify）
# ---------------------------------------------------------------------------

def _init(server):
    server.send("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "pytest"}})


def _call(server, name, arguments):
    """走真子进程调一次工具，返回解析后的 JSON。isError 时必须是 ok=False 的合法 JSON。"""
    resp = server.send("tools/call", {"name": name, "arguments": arguments})
    payload = json.loads(resp["result"]["content"][0]["text"])
    if resp["result"].get("isError"):
        assert payload.get("ok") is False, payload
    return payload


def test_unit_types_catalog_over_stdio(server):
    _init(server)
    payload = _call(server, "unit_types", {})
    assert payload["ok"] is True and payload["count"] >= 17
    codes = {row["code"] for row in payload["types"]}
    # 用户点名的各类主体都要在目录里，缺一个就是一类单位没有口径
    assert {"central_soe", "local_soe", "public_institution", "gov_agency", "hospital",
            "school", "factory", "construction", "platform_gig", "startup_studio",
            "private_company", "micro_business", "foreign_enterprise", "joint_venture",
            "financial_institution", "ngo_association"} <= codes, codes


def test_unit_playbook_and_identify_over_stdio(server):
    _init(server)
    book = _call(server, "unit_playbook", {"unit_type": "hospital"})
    assert book["ok"] is True and book["must_ask"] and book["entity_layers"]
    gone = _call(server, "unit_playbook", {"unit_type": "no_such_type"})
    assert gone["ok"] is False and (gone.get("note") or gone.get("error"))

    profile = _call(server, "identify_unit_type", {
        "company": "中石化销售有限公司浙江分公司", "question": "编外合同制待遇"})
    assert profile["ok"] is True
    p = profile["profile"]
    assert p["code"] == "central_soe"
    assert p["is_branch"] is True and p["branch_form"]
    assert [t["term"] for t in p["identity_terms"]] == ["编外"]


def test_identify_unit_type_rejects_empty_name(server):
    _init(server)
    assert _call(server, "identify_unit_type", {})["ok"] is False


def test_run_vetting_accepts_explicit_unit_type(server):
    _init(server)
    payload = _call(server, "run_vetting", {
        "request": "杭州跨境电商公司普遍加班情况", "mode": "region_industry",
        "layers": ["manual"], "formats": ["dialog"], "unit_type": "factory"})
    # 整类扫描在没有点名单位时是"线索层"，ok 可以是 False，但类型必须落到 scope 上
    assert payload["scope"]["unit_type"] == "factory"
    assert payload["scope"]["is_category_scan"] is True
    if payload["report"]:
        assert payload["report"]["meta"]["unit_profile"]["code"] == "factory"


def test_render_report_honors_output_dir(server, tmp_path):
    _init(server)
    run = _call(server, "run_vetting", {
        "request": "背调测试公司A", "layers": ["manual"], "pasted_texts": [PASTE],
        "formats": ["dialog"]})
    assert run["report"]
    target = tmp_path / "custom-export"
    payload = _call(server, "render_report", {
        "report": run["report"], "formats": ["markdown"], "output_dir": str(target)})
    assert payload["ok"] is True
    path = Path(payload["outputs"]["files"]["markdown"])
    assert path.exists() and path.parent == target


def test_health_check_reports_packaging(server):
    _init(server)
    payload = _call(server, "health_check", {})
    # ok 取决于当前工作区是否残留 __pycache__，这里只校验新增的打包字段
    assert payload["packaging"]["tools"] == 25
    assert payload["packaging"]["version"]
    assert "avatar_ready" in payload["packaging"]

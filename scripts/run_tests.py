"""测试入口。禁用 .pyc 写入——技能包上传会拦截二进制文件。"""

import os
import subprocess
import sys

SCRIPTS_ROOT = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(SCRIPTS_ROOT)


def main():
    os.chdir(SKILL_ROOT)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env["PYTHONPATH"] = SCRIPTS_ROOT + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/", "-v", "--tb=short"],
        cwd=SKILL_ROOT,
        env=env,
    )
    sys.exit(result.returncode)


if __name__ == "__main__":
    main()

"""Agent runtime: transcode (ACP) is the default agent; claude / opencode
CLIs remain available as alternative providers.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import uuid
from datetime import datetime, timezone

import acp_agent
from config import (
    AGENT_AGENTIC_DISALLOWED_TOOLS,
    AGENT_AGENTIC_TIMEOUT_MS,
    AGENT_CLI_DISALLOWED_TOOLS,
    AGENT_EXECUTION_MODE,
    AGENT_MAX_PROMPT_CHARS,
    AGENT_PROVIDER,
    AGENT_TIMEOUT_MS,
    AGENT_WORKDIR,
)

# Environment variables a coding CLI actually needs (auth lives in HOME/XDG).
# Crucially this excludes DATABASE_URL / SECRET_KEY / ADMIN_PASSWORD.
_AGENT_ENV_KEYS = {
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TERM", "USER",
    "LOGNAME", "SHELL", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
}
_agent_cwd: str | None = None


def _child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in _AGENT_ENV_KEYS}
    # Claude 别名映射（如 sonnet→GLM-5.3）是模型名而非机密，透传可让子进程
    # CLI 的模型解析与用户终端保持一致。
    env.update(
        {k: v for k, v in os.environ.items() if k.startswith("ANTHROPIC_DEFAULT_")}
    )
    # transcode 的模型/网关/权限开关同样非机密（key 在 ~/.transcode.json 或
    # provider 环境变量里，后者按需显式配置进服务环境）。
    env.update(
        {k: v for k, v in os.environ.items() if k.startswith("TRANSCODE_")}
    )
    return env


def resolve_cli(provider: str) -> tuple[str | None, str | None]:
    """解析本地 agent CLI 的绝对路径 → (路径, 需补充进 PATH 的目录)。

    shutil.which 只看进程 PATH，而 claude/opencode 装在 nvm 的 bin 里——
    后端可能由未加载 nvm 的环境启动（PATH 里没有它们），因此再兜底扫描
    nvm 与常见安装位置，让解析与"后端由谁启动"无关。CLI 是 node 脚本，
    兜底命中时把所在目录补进子进程 PATH，node 解释器才能被找到。
    """
    cli = {"claude": "claude", "opencode": "opencode"}.get(provider)
    if not cli:
        return None, None
    hit = shutil.which(cli)
    if hit:
        return hit, None
    candidates: list[str] = []
    nvm_root = os.path.expanduser("~/.nvm/versions/node")
    if os.path.isdir(nvm_root):
        for ver in sorted(os.listdir(nvm_root), reverse=True):
            candidates.append(os.path.join(nvm_root, ver, "bin", cli))
    candidates += [
        os.path.expanduser(f"~/.local/bin/{cli}"),
        os.path.expanduser(f"~/bin/{cli}"),
        f"/usr/local/bin/{cli}",
        f"/opt/homebrew/bin/{cli}",
    ]
    for c in candidates:
        if os.access(c, os.X_OK):
            return c, os.path.dirname(c)
    return None, None


def _agent_workdir() -> str:
    global _agent_cwd
    if _agent_cwd is None:
        _agent_cwd = AGENT_WORKDIR or tempfile.mkdtemp(prefix="transonce-agent-")
        os.makedirs(_agent_cwd, exist_ok=True)
    return _agent_cwd


JSON_ONLY = "只输出 JSON，不要任何解释、前后缀或 markdown 代码块。"

CONTRACT_RULES = """## 运行规则

- 你在一个专属于本次运行的临时工作目录中自主工作，可以读写本目录并在其中执行命令来完成任务。
- 不要离开本目录去读写其他路径；TransOnce 的数据库与密钥对你不可达，也不要尝试访问。
- 完成任务后，最终回复只包含任务要求的结果本身，不要附加解释、前后缀或多余内容。"""


def _resolve_agentic(agentic: bool | None) -> bool:
    if agentic is not None:
        return agentic
    return AGENT_EXECUTION_MODE == "agentic"


def _new_run_workdir() -> str:
    """A private workspace per agent run — the way a local agent runtime gives
    each run its own sandbox. Stays outside the platform tree so the CLI can
    never reach .env or database credentials."""
    base = AGENT_WORKDIR or os.path.join(tempfile.gettempdir(), "transonce-agent")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = os.path.join(base, f"run-{stamp}-{uuid.uuid4().hex[:8]}")
    os.makedirs(run_dir, exist_ok=True)
    return run_dir


def _write_contract(run_dir: str, system_prompt: str) -> None:
    """Drop the run contract into the workspace; CLIs pick it up from their
    cwd (Claude Code reads CLAUDE.md, opencode reads AGENTS.md)."""
    content = f"# TransOnce Agent 运行契约\n\n{system_prompt}\n\n{CONTRACT_RULES}\n"
    for name in ("CLAUDE.md", "AGENTS.md"):
        with open(os.path.join(run_dir, name), "w", encoding="utf-8") as fh:
            fh.write(content)

ROLE_PROMPTS = {
    "extractor": "你是 TransOnce 平台的「需求架构师」Agent。从会议纪要中提取结构化的产品需求。",
    "designer": "你是 TransOnce 平台的「产品与架构设计」Agent。产出原型页面结构、交互流程与技术架构。",
    "breakdown": "你是 TransOnce 平台的「任务拆解师」Agent。把需求拆解为可验收的研发任务。",
    "coder": "你是 TransOnce 平台的「编码助手」Agent。生成可运行的最小代码骨架与单测。",
    "tester": "你是 TransOnce 平台的「测试专家」Agent。设计覆盖验收标准的测试用例。",
    "deployer": "你是 TransOnce 平台的「部署专家」Agent。设计 CI/CD 流水线与部署方案。",
    "assistant": "你是 TransOnce 平台中该用户的专属研发 Agent，负责通过对话推进整个研发链路。",
}


def get_provider(requested: str | None = None) -> str:
    req = (requested or "auto").lower()
    env_provider = (AGENT_PROVIDER or "transcode").lower()
    if req == "auto":
        req = env_provider if env_provider in ("transcode", "claude", "opencode") else "transcode"
    if req in ("claude", "opencode"):
        if shutil.which(req):
            return req
        raise RuntimeError(f"Agent provider '{req}' 的 CLI 未安装")
    # transcode 是平台默认 Agent 运行时（ACP 协议）。
    if acp_agent.resolve_transcode_cli()[0]:
        return "transcode"
    raise RuntimeError(
        "transcode CLI 未安装（PATH、~/.bun/bin、/usr/local/bin 均未找到）；"
        "npm i -g @trans-ai/trans-code 或 bun link 后重启后端"
    )


def run_agent_text(
    system_prompt: str,
    user_prompt: str,
    provider: str | None = None,
    agentic: bool | None = None,
    json_only: bool = True,
    model: str | None = None,
    cwd: str | None = None,
    timeout_s: float | None = None,
    on_update=None,
) -> str:
    p = get_provider(provider)
    mode = _resolve_agentic(agentic)
    header = system_prompt if not json_only else f"{system_prompt}\n\n{JSON_ONLY}"
    combined = f"{header}\n\n===\n\n{user_prompt}"
    if len(combined) > AGENT_MAX_PROMPT_CHARS:
        combined = combined[:AGENT_MAX_PROMPT_CHARS] + "\n\n[内容过长，已截断]"
    # 显式 cwd（对话工作目录）优先：本地工作台里用户选的目录就是 Agent
    # 的执行根——ls/git 等命令直接落在用户项目里，与右栏文件树一致。
    explicit_cwd = (cwd or "").strip()
    if mode and not explicit_cwd:
        # Multica-style autonomous run: private workspace, contract file,
        # tool access, longer budget.
        run_dir = _new_run_workdir()
        _write_contract(run_dir, system_prompt)
        timeout_ms = AGENT_AGENTIC_TIMEOUT_MS
        disallowed = AGENT_AGENTIC_DISALLOWED_TOOLS
    elif mode:
        run_dir = explicit_cwd  # agentic + 对话目录：直接在用户项目里跑
        _write_contract(run_dir, system_prompt)
        timeout_ms = AGENT_AGENTIC_TIMEOUT_MS
        disallowed = AGENT_AGENTIC_DISALLOWED_TOOLS
    else:
        run_dir = explicit_cwd or _agent_workdir()
        timeout_ms = AGENT_TIMEOUT_MS
        disallowed = AGENT_CLI_DISALLOWED_TOOLS
    cwd = run_dir
    # timeout_s 约定：None = 未指定 → 用 .env 配置；0 = 无限等待（长任务异步
    # 模式）。用哨兵 0 而非 None 区分，避免与「未指定」语义撞车。
    acp_timeout: float | None
    if timeout_s == 0:
        acp_timeout = None
    elif timeout_s is not None:
        acp_timeout = timeout_s
    else:
        acp_timeout = timeout_ms / 1000
    if p == "transcode":
        # ACP protocol run (see acp_agent.py). Agentic mode: the run has a
        # private workspace and a contract file — transcode loads AGENTS.md
        # from its cwd into its system prompt, so the prompt is just the
        # user text. Text mode: system+user combined, like the CLIs.
        try:
            return acp_agent.run_acp_text(
                user_prompt if mode else combined,
                model=model,
                cwd=cwd,
                timeout_s=acp_timeout,
                env=_child_env(),
                on_update=on_update,
            )
        except TimeoutError:
            raise RuntimeError(f"agent (transcode) timed out after {acp_timeout if acp_timeout is not None else float('inf'):.0f}s")
    if p == "claude":
        # Prompt goes over stdin: avoids argv limits and keeps notes out of `ps`.
        args = ["--print", "--output-format", "text"]
        if model:
            args += ["--model", model]
        if disallowed:
            args += ["--disallowedTools", disallowed]
        if mode:
            # Autonomous run needs unattended tool use; containment is the
            # throwaway workspace plus the env whitelist, not permission prompts.
            args.append("--dangerously-skip-permissions")
        stdin_text: str | None = combined
    else:
        # `opencode run` takes the message as argv; length is capped above.
        args = ["run"] + (["--model", model] if model else []) + [combined]
        stdin_text = None
    timeout = timeout_ms / 1000
    bin_path, extra_dir = resolve_cli(p)
    child_env = _child_env()
    if extra_dir:
        child_env["PATH"] = extra_dir + os.pathsep + child_env.get("PATH", "")
    proc = subprocess.Popen(
        [bin_path or p] + args,
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
        env=child_env,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(stdin_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            proc.kill()
        proc.communicate()
        raise RuntimeError(f"agent ({p}) timed out after {timeout:.0f}s")
    if proc.returncode != 0:
        raise RuntimeError(f"agent ({p}) exited {proc.returncode}: {(stderr or '')[:800]}")
    return stdout


def runtime_info(provider: str | None = None, model: str | None = None) -> dict:
    """Cheap snapshot for run records: which provider/model and execution mode
    a run would use right now."""
    return {
        "provider": get_provider(provider),
        "model": model or "",
        "mode": "agentic" if _resolve_agentic(None) else "text",
    }


def parse_agent_json(text: str):
    t = text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", t)
    if fence:
        t = fence.group(1).strip()
    m = re.search(r"[\[{]", t)
    if not m:
        return None
    open_ch = t[m.start()]
    close_ch = "}" if open_ch == "{" else "]"
    end = t.rfind(close_ch)
    if end == -1 or end <= m.start():
        return None
    try:
        return json.loads(t[m.start(): end + 1])
    except Exception:
        return None


def _run_json(system: str, user: str, provider: str | None, model: str | None = None):
    p = get_provider(provider)
    parsed = parse_agent_json(run_agent_text(system, user, p, model=model))
    if parsed is None:
        raise RuntimeError("Agent 未返回可解析的 JSON")
    return parsed


def _prompt(role: str, extra: str = "") -> str:
    return ROLE_PROMPTS.get(role, ROLE_PROMPTS["assistant"]) + ("\n" + extra if extra else "")


# --- pipeline stages -----------------------------------------------------

def extract_requirements(title: str, notes: str, provider: str | None = None, model: str | None = None) -> list:
    system = _prompt(
        "extractor",
        "识别每个独立的产品需求。为每个需求生成 title、description、priority(low/medium/high)、"
        "acceptanceCriteria(数组)。忽略过程性讨论。输出 JSON 数组 [{...}]。",
    )
    result = _run_json(system, f"会议标题：{title}\n\n会议纪要：\n{notes}", provider, model)
    if isinstance(result, list) and result:
        return result
    raise RuntimeError("需求提取失败：Agent 未返回有效的需求数组")


def design_requirement(
    title: str, description: str, acceptance_criteria: list, provider: str | None = None,
    model: str | None = None,
) -> dict:
    ac = "\n".join(f"- {c}" for c in acceptance_criteria) or "-（无）"
    system = _prompt(
        "designer",
        "输出单个 JSON 对象 {prototype:{summary,pages:[{name,purpose,components[]}],flows:[...]},"
        "architecture:{style,components:[{name,responsibility,tech}],dataModel:[{table,fields[]}],"
        "apis:[{method,path,purpose}],deployment,risks:[...],diagram}}。diagram 使用 mermaid flowchart。",
    )
    result = _run_json(system, f"需求标题：{title}\n描述：{description or '（无）'}\n验收标准：\n{ac}", provider, model)
    if isinstance(result, dict) and result.get("architecture"):
        return result
    raise RuntimeError("需求设计失败：Agent 未返回有效的设计对象")


def breakdown_requirement(
    title: str, description: str, acceptance_criteria: list, provider: str | None = None,
    model: str | None = None,
) -> list:
    ac = "\n".join(f"- {c}" for c in acceptance_criteria) or "-（无）"
    system = _prompt(
        "breakdown",
        "每个任务可在数小时内完成并独立验收；覆盖前端/后端/数据/测试/DevOps。"
        "每项含 title、description、estimate、acceptanceCriteria(数组)、"
        "suggestedAssignee(human|agent)。输出 JSON 数组 [{...}]。",
    )
    result = _run_json(system, f"需求标题：{title}\n描述：{description or '（无）'}\n验收标准：\n{ac}", provider, model)
    if isinstance(result, list) and result:
        return result
    raise RuntimeError("任务拆解失败：Agent 未返回有效的任务数组")


def generate_code(
    title: str, description: str, tasks: list | None = None, provider: str | None = None,
    model: str | None = None,
) -> dict:
    system = _prompt(
        "coder",
        "输出单个 JSON 对象 {artifactName,version,files:[{path,content}],summary}。"
        "至少包含入口文件、单元测试、Dockerfile 与 CI 工作流；代码必须完整可运行。",
    )
    task_titles = "\n".join(f"- {t.get('title', '')}" for t in (tasks or []))
    result = _run_json(system, f"需求：{title}\n描述：{description or ''}\n任务：\n{task_titles}", provider, model)
    if isinstance(result, dict) and result.get("files"):
        return result
    raise RuntimeError("代码生成失败：Agent 未返回有效的制品对象")


def generate_prototype_page(
    description: str, provider: str | None = None, model: str | None = None,
    current: list[dict] | None = None,
) -> dict:
    """生成本地工作台可实时预览的零依赖单页原型包（代码即原型）。

    约束写进 prompt：无构建链、无 CDN/外链/fetch（预览沙箱零网络），
    同一份代码自适应桌面与 390px 手机视口。

    current = 当前版本的文件列表（Stitch 式迭代）：传入时走「修改稿」——
    prompt 携带现有代码，要求在保持未提及部分不变的前提下输出完整新版本。"""
    if current:
        files_part = "\n".join(
            f"--- {f.get('path')} ---\n{f.get('content', '')}" for f in current[:12]
        )
        system = _prompt(
            "prototype",
            "输出单个 JSON 对象 {files:[{path,content}]}，是对现有原型的修改稿："
            "保留用户未提及的部分原样，只按指令调整；仍必须包含自包含的 index.html，"
            "所有 script/style 全部内联，零依赖——禁止 CDN、外链、fetch/XHR；"
            "同一份代码需自适应桌面宽屏与 390px 手机视口；"
            "文件数 ≤ 40、单文件 ≤ 256 KB、总量 ≤ 512 KB。",
        )
        user = f"现有原型代码：\n{files_part}\n\n修改指令：{description}"
    else:
        system = _prompt(
            "prototype",
            "输出单个 JSON 对象 {files:[{path,content}]}，是一个可直接在浏览器运行的单页原型包："
            "必须包含 index.html（唯一入口），且 index.html 必须自包含——所有 script/style 全部内联，"
            "不引用任何外部文件（预览沙箱中相对导入不可达，多文件拆分留给正式实现阶段）；"
            "零依赖——禁止引用任何 CDN、外链 script/link、fetch/XHR；"
            "同一份代码需自适应桌面宽屏与 390px 手机视口（用 matchMedia/容器查询）；"
            "假数据直接写在脚本内；文件数 ≤ 40、单文件 ≤ 256 KB、总量 ≤ 512 KB。",
        )
        user = f"原型需求：{description}"
    result = _run_json(system, user, provider, model)
    if isinstance(result, dict) and isinstance(result.get("files"), list) and result["files"]:
        return result
    raise RuntimeError("原型生成失败：Agent 未返回有效的文件包")


def generate_doc_file(
    instruction: str, file_name: str, provider: str | None = None, model: str | None = None,
) -> str:
    """按用户指令生成单个文档文件的内容（本地工作台 writefile 意图）。

    与原型包不同：这是通用文档/笔记/代码片段生成——用户说「生成一首诗保存
    为 poem.md」时真实落盘，而不是聊天式回复「已完成」（旧版只说不做）。
    返回纯文本内容，由 orchestration 写入对话工作目录。"""
    system = _prompt(
        "assistant",
        "用户要求生成一个文件并保存。只输出该文件的完整内容本身——"
        "不要任何解释、前言、markdown 代码围栏或 JSON 包装。"
        "内容需完整可直接保存（单文件 ≤ 256 KB）。",
    )
    text = run_agent_text(
        system,
        f"目标文件：{file_name}\n用户指令：{instruction}",
        get_provider(provider),
        json_only=False,
        model=model,
    )
    content = (text or "").strip()
    # 容错：Agent 若仍裹了 ``` 围栏，剥掉外层。
    if content.startswith("```"):
        lines = content.splitlines()
        if len(lines) >= 2 and lines[0].startswith("```"):
            content = "\n".join(lines[1:] if not lines[-1].strip().startswith("```") else lines[1:-1])
    if not content:
        raise RuntimeError("文件生成失败：Agent 未返回内容")
    # CLI 连接/额度错误特征（⟳ 重试 / 402 / ⚠ 模型连接失败）不能当成文件
    # 内容落盘——识别后转为明确错误，由对话层降级为可重试的文本回复。
    error_markers = ("模型连接失败", "Insufficient Balance", "连接中断,自动重试", "API Error", "rate limit")
    if any(marker in content for marker in error_markers) and len(content) < 600:
        raise RuntimeError(f"模型调用失败（{content[:80]}…），请稍后重试或检查 Agent 服务额度")
    if len(content.encode("utf-8")) > 256 * 1024:
        raise ValueError("生成内容超过单文件上限 256 KB")
    return content


def generate_test_cases(
    title: str, description: str, acceptance_criteria: list, provider: str | None = None,
    model: str | None = None,
) -> list:
    ac = "\n".join(f"- {c}" for c in acceptance_criteria) or "-（无）"
    system = _prompt(
        "tester",
        "覆盖 unit/integration/e2e 三层；优先覆盖验收标准与边界、异常、越权。"
        "每个用例含 title、type(unit|integration|e2e)、steps(数组)、expectedResult。输出 JSON 数组。",
    )
    result = _run_json(system, f"需求标题：{title}\n描述：{description or ''}\n验收标准：\n{ac}", provider, model)
    if isinstance(result, list) and result:
        return result
    raise RuntimeError("测试用例生成失败：Agent 未返回有效的用例数组")


def generate_deployment_plan(title: str, description: str, provider: str | None = None, model: str | None = None) -> dict:
    system = _prompt(
        "deployer",
        "stages 覆盖依赖安装→静态检查→构建→测试→制品→部署，每步给出可执行 command；"
        "environments 为目标环境数组；notes 为环境变量、密钥与回滚注意事项。输出单个 JSON 对象。",
    )
    result = _run_json(system, f"需求/制品：{title}\n描述：{description or ''}", provider, model)
    if isinstance(result, dict) and result.get("stages"):
        return result
    raise RuntimeError("部署方案生成失败：Agent 未返回有效的方案对象")


def chat_reply(
    message: str, agent: dict | None = None, history: list[dict] | None = None,
    provider: str | None = None, cwd: str | None = None,
    timeout_s: float | None = None, on_update=None,
) -> str:
    """timeout_s 约定同 run_agent_text：None=配置默认，0=无限等待。"""
    agent = agent or {}
    p = get_provider(provider or agent.get("provider"))
    system = agent.get("system_prompt") or ROLE_PROMPTS["assistant"]
    hist = "\n".join(f"{m['role']}: {m['content']}" for m in (history or [])[-8:])
    # cwd = 对话工作目录（本地工作台选的目录）：Agent 在用户项目里执行。
    text = run_agent_text(
        system + "\n请用简洁中文回答，必要时给出可执行的下一步。"
        "\n\n重要约束：凡是在回复中声称修改/创建/删除了文件，必须已通过"
        "文件写入工具真实落盘——绝不虚构未发生的文件改动；没有实际写盘"
        "就明说「我还没有实际修改文件」。",
        f"对话历史：\n{hist}\n\n用户：{message}",
        p,
        json_only=False,
        model=agent.get("model") or None,
        cwd=cwd,
        timeout_s=timeout_s,
        on_update=on_update,
    )
    return text.strip()[:4000]

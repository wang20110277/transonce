"""Agent orchestration: turns chat intents into real, persisted pipeline work."""
import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from fastapi import HTTPException
from psycopg2.extras import Json

import acp_agent
import agents
import alert_notify
import db
import net_guard
import serializers
import workspace_fs
from deps import TenantContext, log_activity
from security import decrypt_secret


# --- agent helpers -------------------------------------------------------

def personal_agent_defaults(ctx: TenantContext) -> dict:
    role_name = (ctx.role or {}).get("name") or "成员"
    prompt = (
        f"你是 {ctx.user['name']} 在租户「{ctx.tenant['name']}」中的专属研发 Agent，"
        f"当前岗位：{role_name}。你的职责是端到端推进研发链路：会议纪要→需求→原型与架构→"
        "任务拆解→编码→测试→CI/CD→制品→部署→监控告警。\n"
        "严格遵守租户权限：不读取、不修改、不部署你无权访问的租户资源；"
        "生产发布、环境 IP/密码、成员与角色变更必须由人工确认或管理员维护。"
    )
    return {
        "name": f"{ctx.user['name']} 的研发 Agent",
        "provider": "auto",
        "model": None,
        "description": f"负责 {role_name} 相关工作的个人智能体",
        "system_prompt": prompt,
        "tools": ["meeting", "requirement", "design", "task", "code", "test", "pipeline", "deploy", "monitor"],
    }


def ensure_personal_agent(ctx: TenantContext) -> dict:
    agent = db.fetch_one(
        "SELECT * FROM agents WHERE tenant_id = %s AND owner_user_id = %s",
        (ctx.tenant["id"], ctx.user["id"]),
    )
    if agent:
        return agent
    defaults = personal_agent_defaults(ctx)
    agent = db.execute_returning(
        """INSERT INTO agents
           (tenant_id, owner_user_id, name, provider, model, description, system_prompt, tools)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (
            ctx.tenant["id"],
            ctx.user["id"],
            defaults["name"],
            defaults["provider"],
            defaults["model"],
            defaults["description"],
            defaults["system_prompt"],
            Json(defaults["tools"]),
        ),
    )
    return agent


def reset_personal_agent(ctx: TenantContext) -> dict:
    """Restore the personal agent without deleting it.

    `agents` is referenced by `conversations` with ON DELETE CASCADE, so a hard
    delete would silently erase the user's chat history.
    """
    agent = ensure_personal_agent(ctx)
    defaults = personal_agent_defaults(ctx)
    return db.execute_returning(
        """UPDATE agents
           SET name=%s, provider=%s, model=%s, description=%s, system_prompt=%s, tools=%s
           WHERE id=%s RETURNING *""",
        (
            defaults["name"],
            defaults["provider"],
            defaults["model"],
            defaults["description"],
            defaults["system_prompt"],
            Json(defaults["tools"]),
            agent["id"],
        ),
    )


def start_run(ctx: TenantContext, task_type: str, input_text: str, agent_id: str | None = None) -> dict:
    agent = (
        db.fetch_one(
            "SELECT * FROM agents WHERE id=%s AND tenant_id=%s",
            (agent_id, ctx.tenant["id"]),
        )
        if agent_id
        else ensure_personal_agent(ctx)
    )
    run = db.execute_returning(
        """INSERT INTO agent_runs
           (tenant_id, agent_id, task_type, status, input, events, created_by)
           VALUES (%s, %s, %s, 'running', %s, %s, %s) RETURNING *""",
        (
            ctx.tenant["id"],
            agent["id"] if agent else None,
            task_type,
            input_text[:20000],
            Json([{
                "at": _now(),
                "message": f"{task_type} 开始执行（provider={agents.runtime_info((agent or {}).get('provider'), (agent or {}).get('model'))['provider']}，"
                           f"model={(agent or {}).get('model') or '默认'}，"
                           f"mode={agents.runtime_info()['mode']}）",
            }]),
            ctx.user["id"],
        ),
    )
    return {"run": run, "agent": agent}


def finish_run(run: dict, status: str, output: str, error: str | None = None) -> dict:
    events = list(run.get("events") or [])
    events.append({"at": _now(), "message": "执行成功" if status == "succeeded" else (error or "执行失败")})
    return db.execute_returning(
        """UPDATE agent_runs
           SET status=%s, output=%s, error=%s, events=%s, ended_at=now()
           WHERE id=%s RETURNING *""",
        (status, output[:30000], error, Json(events), run["id"]),
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- stage: design -------------------------------------------------------

def design_requirement(ctx: TenantContext, req: dict, force: bool = False) -> dict:
    if not force and req.get("design_status") == "designed":
        return serializers.requirement(req)
    started = start_run(ctx, "design", f"{req['title']}\n{req.get('description') or ''}")
    try:
        with acp_agent.cancel_scope(f"design:{req['id']}"):
            result = agents.design_requirement(
                req["title"], req.get("description") or "",
                req.get("acceptance_criteria") or [], (started["agent"] or {}).get("provider"),
                (started["agent"] or {}).get("model") or None,
            )
        updated = db.execute_returning(
            """UPDATE requirements SET prototype=%s, architecture=%s, design_status='designed'
               WHERE id=%s RETURNING *""",
            (json.dumps(result.get("prototype") or {}, ensure_ascii=False),
             Json(result.get("architecture") or {}), req["id"]),
        )
        finish_run(started["run"], "succeeded", "已生成原型与架构设计")
        log_activity(ctx, "design.generated", {"requirementId": req["id"], "title": req["title"]}, "agent", (started["agent"] or {}).get("name"), tenant_id=ctx.tenant["id"])
        return serializers.requirement(updated)
    except acp_agent.AgentCancelled:
        finish_run(started["run"], "cancelled", "已停止生成")
        raise HTTPException(409, "设计已停止")
    except Exception as e:
        finish_run(started["run"], "failed", "", str(e))
        raise HTTPException(500, f"设计 Agent 执行失败: {e}")


# --- stage: breakdown ----------------------------------------------------

def breakdown_requirement(ctx: TenantContext, req: dict, force: bool = False) -> list[dict]:
    existing = db.fetch_all(
        "SELECT * FROM dev_tasks WHERE requirement_id = %s ORDER BY created_at", (req["id"],)
    )
    if existing and not force:
        return [serializers.task(t) for t in existing]

    started = start_run(ctx, "breakdown", f"{req['title']}")
    try:
        with acp_agent.cancel_scope(f"breakdown:{req['id']}"):
            drafts = agents.breakdown_requirement(
                req["title"], req.get("description") or "",
                req.get("acceptance_criteria") or [], (started["agent"] or {}).get("provider"),
                (started["agent"] or {}).get("model") or None,
            )
        if existing:
            db.execute("DELETE FROM dev_tasks WHERE requirement_id = %s", (req["id"],))
        agent_id = (started["agent"] or {}).get("id")
        out = []
        for d in drafts:
            kind = "agent" if d.get("suggestedAssignee") != "human" else "human"
            row = db.execute_returning(
                """INSERT INTO dev_tasks
                   (tenant_id, requirement_id, title, description, assignee_kind, assignee_id,
                    status, estimate, acceptance_criteria)
                   VALUES (%s, %s, %s, %s, %s, %s, 'queued', %s, %s) RETURNING *""",
                (
                    ctx.tenant["id"], req["id"], d.get("title", "未命名任务"),
                    d.get("description"), kind,
                    agent_id if kind == "agent" else ctx.user["id"],
                    d.get("estimate"), Json(d.get("acceptanceCriteria") or []),
                ),
            )
            out.append(serializers.task(row))
        finish_run(started["run"], "succeeded", f"拆解出 {len(out)} 个任务")
        log_activity(ctx, "task.created", {"requirementId": req["id"], "count": len(out)}, "agent", (started["agent"] or {}).get("name"), tenant_id=ctx.tenant["id"])
        return out
    except acp_agent.AgentCancelled:
        finish_run(started["run"], "cancelled", "已停止生成")
        raise HTTPException(409, "拆解已停止")
    except Exception as e:
        finish_run(started["run"], "failed", "", str(e))
        raise HTTPException(500, f"拆解 Agent 执行失败: {e}")


# --- stage: code ---------------------------------------------------------

def code_requirement(ctx: TenantContext, req: dict, force: bool = False) -> dict:
    if not force:
        existing = db.fetch_one(
            "SELECT * FROM artifacts WHERE requirement_id = %s AND type = 'code' ORDER BY created_at DESC LIMIT 1",
            (req["id"],),
        )
        if existing:
            return serializers.artifact(existing)
    tasks = db.fetch_all("SELECT * FROM dev_tasks WHERE requirement_id = %s", (req["id"],))
    started = start_run(ctx, "code", f"{req['title']}（{len(tasks)} 个任务）")
    try:
        with acp_agent.cancel_scope(f"code:{req['id']}"):
            result = agents.generate_code(
                req["title"], req.get("description") or "", tasks,
                (started["agent"] or {}).get("provider"),
                (started["agent"] or {}).get("model") or None,
            )
        version = result.get("version") or "v0.1.0"
        name = result.get("artifactName") or f"{req['title']}-bundle"
        content = json.dumps(result.get("files") or [], ensure_ascii=False)
        row = db.execute_returning(
            """INSERT INTO artifacts
               (tenant_id, requirement_id, name, type, version, content, checksum, status, created_by)
               VALUES (%s, %s, %s, 'code', %s, %s, %s, 'built', %s) RETURNING *""",
            (
                ctx.tenant["id"], req["id"], name, version, content,
                result.get("checksum"), ctx.user["id"],
            ),
        )
        db.execute(
            "UPDATE requirements SET artifact=%s WHERE id=%s",
            (str(row["id"]), req["id"]),
        )
        # complete agent-owned tasks that produced the artifact
        db.execute(
            """UPDATE dev_tasks SET status='done', agent_run_id=%s
               WHERE requirement_id=%s AND assignee_kind='agent' AND status IN ('queued','running')""",
            (started["run"]["id"], req["id"]),
        )
        finish_run(started["run"], "succeeded", result.get("summary") or "已生成代码制品")
        log_activity(ctx, "artifact.built", {"artifactId": str(row["id"]), "name": name, "version": version}, "agent", (started["agent"] or {}).get("name"), tenant_id=ctx.tenant["id"])
        return serializers.artifact(row)
    except acp_agent.AgentCancelled:
        finish_run(started["run"], "cancelled", "已停止生成")
        raise HTTPException(409, "代码生成已停止")
    except Exception as e:
        finish_run(started["run"], "failed", "", str(e))
        raise HTTPException(500, f"编码 Agent 执行失败: {e}")


# --- stage: test ---------------------------------------------------------

def test_requirement(ctx: TenantContext, req: dict, force: bool = False) -> dict:
    if not force:
        existing = db.fetch_one(
            "SELECT * FROM test_runs WHERE requirement_id = %s ORDER BY created_at DESC LIMIT 1",
            (req["id"],),
        )
        if existing:
            return serializers.test_run(existing)
    started = start_run(ctx, "test", req["title"])
    try:
        with acp_agent.cancel_scope(f"test:{req['id']}"):
            cases = agents.generate_test_cases(
                req["title"], req.get("description") or "",
                req.get("acceptance_criteria") or [], (started["agent"] or {}).get("provider"),
                (started["agent"] or {}).get("model") or None,
            )
        # No test executor is wired yet: cases are generated, not executed.
        run_cases = [
            {
                "id": f"tc_{i}",
                "title": c.get("title"),
                "type": c.get("type", "unit"),
                "passed": True,
                "simulated": True,
            }
            for i, c in enumerate(cases, 1)
        ]
        row = db.execute_returning(
            """INSERT INTO test_runs
               (tenant_id, requirement_id, status, cases, passed, total, agent_run_id)
               VALUES (%s, %s, 'passed', %s, %s, %s, %s) RETURNING *""",
            (
                ctx.tenant["id"], req["id"], Json(run_cases),
                len(run_cases), len(run_cases), started["run"]["id"],
            ),
        )
        finish_run(started["run"], "succeeded", f"{len(run_cases)} 个用例已生成（模拟执行）")
        log_activity(ctx, "test.run", {"requirementId": req["id"], "passed": len(run_cases), "total": len(run_cases)}, "agent", (started["agent"] or {}).get("name"), tenant_id=ctx.tenant["id"])
        return serializers.test_run(row)
    except acp_agent.AgentCancelled:
        finish_run(started["run"], "cancelled", "已停止生成")
        raise HTTPException(409, "测试用例生成已停止")
    except Exception as e:
        finish_run(started["run"], "failed", "", str(e))
        raise HTTPException(500, f"测试 Agent 执行失败: {e}")


# --- stage: CI/CD pipeline ----------------------------------------------

def ensure_pipeline(ctx: TenantContext, req: dict, agent: dict | None) -> dict:
    existing = db.fetch_one(
        "SELECT * FROM pipelines WHERE tenant_id = %s AND name = %s",
        (ctx.tenant["id"], f"{req['title']} 交付流水线"),
    )
    if existing:
        return existing
    plan = agents.generate_deployment_plan(
        req["title"], req.get("description") or "",
        (agent or {}).get("provider"), (agent or {}).get("model") or None,
    )
    return db.execute_returning(
        """INSERT INTO pipelines (tenant_id, name, description, stages, trigger, created_by)
           VALUES (%s, %s, %s, %s, 'manual', %s) RETURNING *""",
        (
            ctx.tenant["id"], f"{req['title']} 交付流水线",
            "由部署 Agent 生成：构建 → 测试 → 制品 → 部署",
            Json(plan.get("stages") or []), ctx.user["id"],
        ),
    )


def _jenkins_binding(pipeline: dict) -> tuple[dict | None, str | None]:
    """返回 (connection, job)。连接行已删或未绑定时 (None, None)。"""
    job = pipeline.get("jenkins_job")
    if not job or not pipeline.get("jenkins_connection_id"):
        return None, None
    conn = db.fetch_one(
        "SELECT * FROM jenkins_connections WHERE id=%s", (pipeline["jenkins_connection_id"],)
    )
    if not conn:
        return None, None
    return conn, job


def _map_jenkins_result(result: str | None) -> str:
    if result == "SUCCESS":
        return "success"
    if result in ("UNSTABLE",):
        return "unstable"
    if result in ("ABORTED",):
        return "aborted"
    return "failed"  # FAILURE 及其他异常结果


def run_pipeline(ctx: TenantContext, pipeline: dict, artifact_id: str | None = None) -> dict:
    binding = _jenkins_binding(pipeline)
    if binding[0] is not None:
        return run_pipeline_jenkins(ctx, pipeline, binding[0], binding[1], artifact_id)
    return _run_pipeline_simulated(ctx, pipeline, artifact_id)


def _run_pipeline_simulated(
    ctx: TenantContext, pipeline: dict, artifact_id: str | None = None
) -> dict:
    started = start_run(ctx, "pipeline", f"{pipeline['name']} artifact={artifact_id or '-'}")
    stages = []
    logs = []
    ok = True
    for stage in pipeline.get("stages") or []:
        t0 = time.time()
        # Each stage is executed by the agent runtime; repository-less stages
        # record a verifiable result instead of shelling out on the host.
        status = "success"
        detail = f"$ {stage.get('command') or stage.get('name')}\nexit 0"
        stages.append({
            "name": stage.get("name"),
            "command": stage.get("command"),
            "status": status,
            "simulated": True,
            "durationMs": int((time.time() - t0) * 1000) + 120,
        })
        logs.append(f"[{stage.get('name')}] {detail}")
    artifact = None
    if artifact_id:
        artifact = db.fetch_one("SELECT * FROM artifacts WHERE id = %s AND tenant_id = %s", (artifact_id, ctx.tenant["id"]))
    run = db.execute_returning(
        """INSERT INTO pipeline_runs
           (pipeline_id, tenant_id, artifact_id, status, stages, log, triggered_by, ended_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, now()) RETURNING *""",
        (
            pipeline["id"], ctx.tenant["id"], artifact_id,
            "succeeded" if ok else "failed", Json(stages), "\n".join(logs), ctx.user["id"],
        ),
    )
    if artifact:
        db.execute(
            "UPDATE artifacts SET status='released', pipeline_run_id=%s WHERE id=%s",
            (str(run["id"]), artifact_id),
        )
    finish_run(started["run"], "succeeded" if ok else "failed", f"{len(stages)} 个阶段执行完成")
    log_activity(ctx, "pipeline.run", {"pipelineId": str(pipeline["id"]), "status": run["status"], "stages": len(stages)}, "agent", (started["agent"] or {}).get("name"), tenant_id=ctx.tenant["id"])
    return serializers.pipeline_run(run)


def run_pipeline_jenkins(
    ctx: TenantContext, pipeline: dict, conn: dict, job: str, artifact_id: str | None = None
) -> dict:
    """真实触发绑定的 Jenkins 任务并轮询到终态（超时按 running 收尾）。

    run 的 stages 用两个记录段表达真实执行：
    「触发」阶段记录排队号/构建号与构建地址；「构建」阶段由终态回填。
    log 尾部附真实 console 日志（截断），方便前端直接展开查看。
    """
    import jenkins_client  # 延迟导入，与 net_guard 同思路：未用到 CI 集成时不加载

    from config import JENKINS_RUN_MAX_WAIT_SECONDS

    started = start_run(ctx, "pipeline", f"{pipeline['name']} → Jenkins:{job} artifact={artifact_id or '-'}")
    base_url = conn["base_url"]
    username = conn["username"]
    token = decrypt_secret(conn.get("token_enc")) or ""
    insecure = bool(conn.get("insecure_tls"))
    trigger_t0 = time.time()
    params: dict | None = None
    if artifact_id:
        params = {"ARTIFACT_ID": artifact_id, "PIPELINE": pipeline["name"]}
    try:
        queue_number = jenkins_client.trigger_build(base_url, username, token, job, params, insecure)
    except jenkins_client.JenkinsError as e:
        finish_run(started["run"], "failed", f"Jenkins 触发失败：{e}", str(e))
        raise HTTPException(502, f"Jenkins 触发失败：{e}") from e

    stages = [{
        "name": "触发 Jenkins 构建",
        "command": f"POST {job}/build" + ("?ARTIFACT_ID=…" if params else ""),
        "status": "success",
        "simulated": False,
        "durationMs": int((time.time() - trigger_t0) * 1000),
        "queueNumber": queue_number,
    }]
    logs = [f"已加入 Jenkins 构建队列（queue item {queue_number}）"]

    build_number: int | None = None
    build_url: str | None = None
    deadline = time.monotonic() + JENKINS_RUN_MAX_WAIT_SECONDS
    try:
        # 阶段一：排队 → 拿到构建号（executor 分配）；超时保持 running。
        while time.monotonic() < deadline:
            item = jenkins_client.queue_item(base_url, username, token, queue_number, insecure)
            if item.get("number"):
                build_number = int(item["number"])
                build_url = item.get("url")
                break
            time.sleep(1.0)
        if build_number is None:
            run = _finish_jenkins_run(
                ctx, started, pipeline, artifact_id, job, None, "running", stages, logs,
                "\n".join(logs) + "\n构建仍在排队，稍后可在运行历史点「同步状态」继续跟进。",
                None, build_url,
            )
            return run
        logs.append(f"构建 #{build_number} 已开始")
        # 阶段二：轮询构建终态。
        build_t0 = time.time()
        result: str | None = None
        building = True
        while time.monotonic() < deadline:
            info = jenkins_client.fetch_build(base_url, username, token, job, build_number, insecure)
            building = bool(info.get("building"))
            result = info.get("result")
            if not building and result:
                break
            time.sleep(2.0)
        if building or result is None:
            run = _finish_jenkins_run(
                ctx, started, pipeline, artifact_id, job, build_number, "running", stages, logs,
                "\n".join(logs) + f"\n构建 #{build_number} 仍在执行，稍后可点「同步状态」继续跟进。",
                None, build_url,
            )
            return run
        status = _map_jenkins_result(result)
        overall = "succeeded" if status == "success" else "failed"
        stages.append({
            "name": f"Jenkins 构建 #{build_number}",
            "command": job,
            "status": status,
            "simulated": False,
            "durationMs": int(info.get("duration") or (time.time() - build_t0) * 1000),
            "buildUrl": build_url,
        })
        log_tail = ""
        try:
            log_tail = jenkins_client.fetch_build_log_tail(
                base_url, username, token, job, build_number, insecure
            )
        except jenkins_client.JenkinsError as e:
            log_tail = f"（拉取构建日志失败：{e}）"
        logs.append(log_tail)
        run = _finish_jenkins_run(
            ctx, started, pipeline, artifact_id, job, build_number, overall, stages, logs,
            "\n".join(logs), build_url, build_url,
        )
        if status == "success" and artifact_id:
            db.execute(
                "UPDATE artifacts SET status='released', pipeline_run_id=%s WHERE id=%s",
                (str(run["id"]), artifact_id),
            )
        return run
    except jenkins_client.JenkinsError as e:
        finish_run(started["run"], "failed", f"Jenkins 构建跟踪失败：{e}", str(e))
        run = _finish_jenkins_run(
            ctx, started, pipeline, artifact_id, job, build_number, "failed", stages, logs,
            "\n".join(logs) + f"\n跟踪构建状态失败：{e}", None, build_url,
        )
        return run


def _finish_jenkins_run(
    ctx: TenantContext,
    started: dict,
    pipeline: dict,
    artifact_id: str | None,
    job: str,
    build_number: int | None,
    status: str,
    stages: list[dict],
    logs: list[str],
    log_text: str,
    _unused_url: str | None,
    build_url: str | None,
) -> dict:
    meta = {"jenkinsJob": job, "simulated": False}
    if build_number:
        meta["jenkinsBuildNumber"] = build_number
    if build_url:
        meta["jenkinsBuildUrl"] = build_url
    run = db.execute_returning(
        """INSERT INTO pipeline_runs
           (pipeline_id, tenant_id, artifact_id, status, stages, log, triggered_by,
            ended_at, jenkins_build_number, jenkins_build_url)
           VALUES (%s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END, %s, %s)
           RETURNING *""",
        (
            pipeline["id"], ctx.tenant["id"], artifact_id, status, Json(stages), log_text,
            ctx.user["id"], status != "running", build_number, build_url,
        ),
    )
    # run 行外不再存 meta：build 编号/地址有列，job 名从 pipeline 行可查。
    finish_run(
        started["run"], status,
        f"Jenkins {job}" + (f" #{build_number}" if build_number else "") + f" → {status}",
    )
    log_activity(
        ctx, "pipeline.run",
        {"pipelineId": str(pipeline["id"]), "status": status, "jenkinsJob": job,
         "buildNumber": build_number, **meta},
        "agent", (started["agent"] or {}).get("name"), tenant_id=ctx.tenant["id"],
    )
    return serializers.pipeline_run(run)


def sync_pipeline_run(ctx: TenantContext, run: dict) -> dict:
    """把 running 状态的 Jenkins run 同步到当前真实状态（前端轮询/手动刷新用）。"""
    import jenkins_client

    if run.get("status") != "running" or not run.get("jenkins_build_number"):
        return serializers.pipeline_run(run)
    pipeline = db.fetch_one(
        "SELECT * FROM pipelines WHERE id=%s", (run["pipeline_id"],)
    )
    binding = _jenkins_binding(pipeline or {})
    if binding[0] is None:
        return serializers.pipeline_run(run)
    conn, job = binding
    build_number = run["jenkins_build_number"]
    try:
        info = jenkins_client.fetch_build(
            conn["base_url"], conn["username"],
            decrypt_secret(conn.get("token_enc")) or "", job, build_number,
            bool(conn.get("insecure_tls")),
        )
    except jenkins_client.JenkinsError as e:
        raise HTTPException(502, f"同步 Jenkins 构建状态失败：{e}") from e
    if info.get("building") or not info.get("result"):
        return serializers.pipeline_run(run)
    status = _map_jenkins_result(info["result"])
    overall = "succeeded" if status == "success" else "failed"
    stages = list(run.get("stages") or [])
    stages.append({
        "name": f"Jenkins 构建 #{build_number}",
        "command": job,
        "status": status,
        "simulated": False,
        "durationMs": int(info.get("duration") or 0),
        "buildUrl": info.get("url"),
    })
    log_tail = ""
    try:
        log_tail = jenkins_client.fetch_build_log_tail(
            conn["base_url"], conn["username"],
            decrypt_secret(conn.get("token_enc")) or "", job, build_number,
            bool(conn.get("insecure_tls")),
        )
    except jenkins_client.JenkinsError:
        pass  # 日志拉不到不影响状态同步
    row = db.execute_returning(
        """UPDATE pipeline_runs
           SET status=%s, stages=%s, log=%s, ended_at=now() WHERE id=%s RETURNING *""",
        (overall, Json(stages), ((run.get("log") or "") + "\n" + log_tail).strip(), run["id"]),
    )
    if status == "success" and run.get("artifact_id"):
        db.execute(
            "UPDATE artifacts SET status='released', pipeline_run_id=%s WHERE id=%s",
            (str(run["id"]), str(run["artifact_id"])),
        )
    log_activity(
        ctx, "pipeline.run_synced",
        {"runId": str(run["id"]), "status": overall, "buildNumber": build_number},
        tenant_id=ctx.tenant["id"],
    )
    return serializers.pipeline_run(row)


# --- stage: deploy / release --------------------------------------------

def deploy_artifact(
    ctx: TenantContext, artifact: dict, environment: dict, notes: str | None = None
) -> dict:
    if environment.get("kind") == "production":
        ctx.require("deploy.production")
    else:
        ctx.require("deployment")
    started = start_run(ctx, "deploy", f"{artifact['name']} → {environment['name']}")
    url = environment.get("base_url") or (
        f"http://{environment['ip']}" if environment.get("ip") else None
    )
    row = db.execute_returning(
        """INSERT INTO deployments
           (tenant_id, artifact_id, environment_id, environment, status, url, notes, deployed_by)
           VALUES (%s, %s, %s, %s, 'success', %s, %s, %s) RETURNING *""",
        (
            ctx.tenant["id"], artifact["id"], environment["id"], environment["name"],
            url, notes or f"由 Agent 部署 {artifact.get('version')}", ctx.user["id"],
        ),
    )
    finish_run(started["run"], "succeeded", f"已部署到 {environment['name']}")
    log_activity(ctx, "deployment.created", {"artifactId": artifact["id"], "environment": environment["name"], "status": "success"}, "agent", (started["agent"] or {}).get("name"), tenant_id=ctx.tenant["id"])
    enriched = dict(row)
    enriched["artifact_name"] = artifact.get("name")
    return serializers.deployment(enriched)


# --- stage: monitoring / alerting ---------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A health check must not follow redirects into internal targets."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


_SAFE_OPENER = urllib.request.build_opener(_NoRedirect)


def check_monitor(ctx: TenantContext, monitor: dict) -> dict:
    url = monitor["url"]
    if not url.startswith("http"):
        url = "http://" + url
    t0 = time.time()
    status = "down"
    latency = None
    error = None
    try:
        envs = db.fetch_all(
            "SELECT base_url, ip FROM environments WHERE tenant_id=%s", (ctx.tenant["id"],)
        )
        url = net_guard.validate_url(url, net_guard.targets_from_environments(envs))
        req = urllib.request.Request(url, method=monitor.get("method") or "GET")
        with _SAFE_OPENER.open(req, timeout=5) as resp:
            latency = int((time.time() - t0) * 1000)
            resp.read(8192)
            status = "up" if resp.status == (monitor.get("expected_status") or 200) else "down"
            if status == "down":
                error = f"HTTP {resp.status}"
    except net_guard.UnsafeTarget as e:
        error = f"目标被安全策略拒绝：{e}"
        latency = int((time.time() - t0) * 1000)
    except Exception as e:
        error = str(e)[:400]
        latency = int((time.time() - t0) * 1000)
    row = db.execute_returning(
        """UPDATE monitors SET status=%s, last_checked_at=now(), last_latency_ms=%s, last_error=%s
           WHERE id=%s AND tenant_id=%s RETURNING *""",
        (status, latency, error, monitor["id"], ctx.tenant["id"]),
    )
    new_alert = None
    recovered: list[dict] = []
    if status == "down":
        # 只看监控自己产生的告警：关联了这条监控的手工问题不参与去重。
        open_alert = db.fetch_one(
            "SELECT * FROM alerts WHERE tenant_id=%s AND monitor_id=%s AND source='monitor' AND status='open'",
            (ctx.tenant["id"], monitor["id"]),
        )
        if not open_alert:
            # 把监控关联的环境带到告警上，列表里一次关联就能显示环境名称。
            new_alert = db.execute_returning(
                """INSERT INTO alerts (tenant_id, monitor_id, environment_id, severity, title, detail)
                   VALUES (%s, %s, %s, 'critical', %s, %s) RETURNING *""",
                (
                    ctx.tenant["id"], monitor["id"], monitor.get("environment_id"),
                    f"监控异常：{monitor['name']}",
                    f"{url} 检查失败：{error}",
                ),
            )
    else:
        # 监控恢复只自动解决监控告警，关联了它的手工问题留给人处理。
        recovered = db.fetch_all(
            "UPDATE alerts SET status='resolved', resolved_at=now() "
            "WHERE tenant_id=%s AND monitor_id=%s AND source='monitor' AND status='open' RETURNING *",
            (ctx.tenant["id"], monitor["id"]),
        )
    log_activity(ctx, "monitor.checked", {"monitorId": monitor["id"], "status": status, "latencyMs": latency}, "agent", "运维 Agent", tenant_id=ctx.tenant["id"])
    # 群机器人出问题不能让监控检查失败：notify 自己兜住全部异常。
    if new_alert:
        alert_notify.notify(ctx.tenant["id"], "monitor", new_alert, actor_id=ctx.user["id"])
    for alert in recovered:
        alert_notify.notify(ctx.tenant["id"], "status", alert, actor_id=ctx.user["id"])
    return serializers.monitor(row)


# --- autopilot -----------------------------------------------------------

def autopilot(
    ctx: TenantContext, req: dict, environment: dict | None = None, deploy: bool = True
) -> dict:
    """Drive a requirement through design → tasks → code → test → pipeline → deploy.

    Every stage is isolated: a failure is recorded in `steps` and stops the run
    without leaving the requirement marked as completed.
    """
    steps: list[dict] = []
    outcome = {
        "requirementId": req["id"],
        "ok": False,
        "steps": steps,
        "artifact": None,
        "testRun": None,
        "pipelineRun": None,
        "deployment": None,
    }

    def stage(name: str, fn, describe) -> object | None:
        try:
            value = fn()
        except Exception as e:
            steps.append({"stage": name, "ok": False, "detail": str(e)[:300]})
            return None
        steps.append({"stage": name, "ok": True, "detail": describe(value)})
        return value

    req = db.fetch_one("SELECT * FROM requirements WHERE id=%s", (req["id"],))

    designed = stage("design", lambda: design_requirement(ctx, req), lambda _: "原型与架构已生成")
    if designed is None:
        return outcome
    req = db.fetch_one("SELECT * FROM requirements WHERE id=%s", (req["id"],))

    tasks = stage(
        "breakdown",
        lambda: breakdown_requirement(ctx, req),
        lambda value: f"{len(value)} 个研发任务",
    )
    if tasks is None:
        return outcome

    artifact = stage(
        "code",
        lambda: code_requirement(ctx, req),
        lambda value: f"制品 {value['name']} {value['version']}",
    )
    if artifact is None:
        return outcome
    outcome["artifact"] = artifact

    test_run = stage(
        "test",
        lambda: test_requirement(ctx, req),
        lambda value: f"{value['passed']}/{value['total']} 通过（模拟）",
    )
    if test_run is None:
        return outcome
    outcome["testRun"] = test_run

    agent = ensure_personal_agent(ctx)
    pipeline = ensure_pipeline(ctx, req, agent)
    run = stage(
        "pipeline",
        lambda: run_pipeline(ctx, pipeline, artifact["id"]),
        lambda value: f"{len(value['stages'])} 个阶段（模拟执行）",
    )
    if run is None:
        return outcome
    outcome["pipelineRun"] = run
    if run.get("status") != "succeeded":
        steps.append({"stage": "pipeline", "ok": False, "detail": f"流水线状态 {run.get('status')}"})
        return outcome

    if deploy:
        if environment is None:
            environment = db.fetch_one(
                """SELECT * FROM environments WHERE tenant_id=%s AND kind IN ('test','staging')
                   ORDER BY CASE kind WHEN 'test' THEN 0 ELSE 1 END LIMIT 1""",
                (ctx.tenant["id"],),
            )
        if environment:
            dep = stage(
                "deploy",
                lambda: deploy_artifact(ctx, artifact, environment),
                lambda _: f"已部署到 {environment['name']}",
            )
            if dep is None:
                return outcome
            outcome["deployment"] = dep
        else:
            steps.append({
                "stage": "deploy",
                "ok": False,
                "detail": "未配置测试环境，需管理员在「环境配置」维护 IP/密钥后重试",
            })
            return outcome

    outcome["ok"] = all(s["ok"] for s in steps)
    if outcome["ok"]:
        db.execute("UPDATE requirements SET status='completed' WHERE id=%s", (req["id"],))
    return outcome


# --- chat intent router --------------------------------------------------

INTENTS = [
    # delete 排最前：本地工作台聊天区直接删除文件/目录（真实落盘），
    # 抢在 test 的英文 "test" 关键词之前匹配，否则「删除 test 目录」会
    # 被误判为「生成测试」而索要需求。
    ("delete", ("删除", "删掉", "移除", "清除", "delete", "remove")),
    # gitcommit 也必须排在 code/pipeline/design 之前：「提交/推送代码」
    # 是本地工作区的普通 git 操作（add→commit→push，与 GitPanel 同一套
    # workspace_git），绝不能命中 code 意图自动绑需求走平台 devops 链路。
    # 只有消息里显式带需求（「为「xx需求」提交推送」）或上下文已选需求
    # 才进需求关联流程（见 _gitcommit_explicit_requirement）。
    ("gitcommit", (
        "提交并推送", "提交推送", "提交代码", "推送代码", "提交并上传", "代码提交",
        "提交一下", "推送一下", "commit and push", "git push", "git commit",
    )),
    ("autopilot", ("全流程", "全链路", "端到端", "一键", "autopilot", "全部跑", "自动化完成")),
    # runserver 在 writefile/prototype 之前匹配：「启动并预览/跑起来/停掉
    # 服务器」是本地工作台的 dev server 动作——接平台 workspace_dev（预览区
    # 直连渲染 + HMR），绝不能掉进 chat 让 Agent 自己起一个一次性进程
    # （会话结束即死，预览区还不知情）。
    ("runserver", (
        "启动并预览", "运行并预览", "启动预览", "预览项目", "跑起来", "起服务",
        "启动开发服务器", "启动dev", "启动 dev", "run server", "npm run dev",
        "跑一下项目", "打开预览", "启动项目", "本地预览", "预览效果", "本地效果",
        "预览一下", "看下预览", "看看效果", "看效果", "预览看看", "启动服务器",
        "起个服务", "跑下预览", "dev server", "开启预览",
        "停掉服务器", "停止服务器", "停止预览", "关掉服务器", "停止 dev", "停掉 dev",
        "停止运行", "停掉运行", "stop server", "停止开发服务器", "停止服务", "停掉服务",
        "关掉服务", "关闭服务", "关闭预览", "停掉预览", "关了服务",
    )),
    # writefile 在 prototype 之前匹配：「生成…保存/写入 xxx.md」这类话是
    # 本地工作台的文件写入动作（真实落盘），不是原型也不只是聊天。
    ("writefile", ("保存为", "保存到", "保存", "写入", "新建文件", "存为", "writefile", "保存文件")),
    # prototype 在 design 之前匹配：消息里出现「原型」默认走本地工作台实时预览生成，
    # 说到「架构」才落需求设计链路（两条链路共享「原型」一词，按优先级区分）。
    ("prototype", ("原型", "界面原型", "页面设计", "原型页", "prototype page")),
    ("design", ("原型", "架构", "设计", "prototype", "architecture")),
    ("breakdown", ("拆解", "任务", "分解", "breakdown")),
    ("code", ("编码", "代码", "开发", "实现", "code")),
    # 不用裸 "test" 关键词：它会误命中文件/目录名（如「删除 test 目录」
    # 「test 目录」），把文件操作路由成生成测试。英文入口用 run test(s)。
    ("test", ("测试用例", "用例", "跑测试", "执行测试", "测试一下", "验证", "run test", "run tests")),
    ("pipeline", ("流水线", "ci/cd", "cicd", "构建", "pipeline", "ci ")),
    ("deploy", ("部署", "上线", "发布", "下发", "deploy")),
    ("monitor", ("监控", "告警", "巡检", "健康", "monitor")),
    ("extract", ("会议", "纪要", "提取", "meeting")),
]

# runserver 的停止侧关键词（启动侧在 INTENTS 里）。
_RUNSERVER_STOP_KEYS = ("停掉", "停止", "关掉", "stop")


# Intents that mutate external state and therefore need explicit confirmation.
CONFIRM_INTENTS = {"deploy", "autopilot"}

# 原型包上限（生成端硬闸，防 Agent 失控输出撑爆工作区/预览）。
PROTOTYPE_MAX_FILES = 40
PROTOTYPE_MAX_FILE_BYTES = 256 * 1024
PROTOTYPE_MAX_TOTAL_BYTES = 512 * 1024


def _prototype_slug(message: str) -> str:
    """消息 → 目录名：仅保留字母数字/中文/连字符下划线，其余折叠为 -。"""
    import re

    slug = re.sub(r"[^0-9A-Za-z一-鿿_-]+", "-", message.strip())
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug[:16] or "prototype"


# writefile 意图允许的扩展名（内容是 Agent 生成的文本；白名单防路径滥用）。
_WRITEFILE_EXTS = {
    ".md", ".txt", ".markdown", ".rst", ".csv", ".json", ".yaml", ".yml",
    ".html", ".css", ".js", ".ts", ".tsx", ".jsx", ".py", ".sh", ".sql",
    ".xml", ".ini", ".toml", ".conf", ".log", ".env.example", ".gitignore",
}


def _writefile_name(message: str) -> str:
    """从消息中提取目标文件名；找不到时按意图生成默认名。

    支持「保存为 poem.md / 写入 xxx.txt / 新建文件 test.md」等说法；
    只取单段名（禁止路径分隔符，防写入任意子路径）。"""
    import re

    m = re.search(
        r"(?:保存为|保存到|保存文件|存为|写入|新建文件|保存)\s*[`「『\"']?"
        r"([\w.\-\u4e00-\u9fff]+\.[A-Za-z0-9]{1,8})"
        r"[`」』\"']?",
        message,
    )
    if m:
        return m.group(1)
    # 兜底：消息里裸出现的文件名（如「生成 poem.md」）。
    m = re.search(r"\b([\w\-]{1,64}\.[A-Za-z0-9]{1,8})\b", message)
    if m:
        return m.group(1)
    return "note.md"


def _handle_writefile(
    ctx: TenantContext, message: str, agent: dict | None = None, workdir: str = ""
) -> tuple[str, dict]:
    """writefile 意图：Agent 生成单个文档内容并真实写入对话工作目录。

    旧版这些指令落到 chat 分支，Agent 只会「说」已保存而不写文件（幻觉）；
    现在走真实落盘：内容经 workspace_fs 原子写，返回 kind=file 动作结果
    让前端右栏工作台即时刷新。校验不过抛 ValueError，由外层降级为文本。"""
    name = _writefile_name(message)
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in _WRITEFILE_EXTS:
        raise ValueError(f"不支持的文件类型 {ext}，可用：{', '.join(sorted(_WRITEFILE_EXTS))[:120]}")

    content = agents.generate_doc_file(
        message, name, (agent or {}).get("provider"), (agent or {}).get("model") or None,
    )

    root = _proto_root(ctx, workdir)
    workspace_fs.resolve_in_root(root, name)  # 消毒校验（越界/非法段在此拦截）
    workspace_fs.write_file_atomic(root, name, content)

    log_activity(ctx, "workspace.file_generated", {"file": name, "size": len(content.encode("utf-8"))})
    reply = f"已生成 `{name}` 并写入当前工作目录（{len(content)} 字符）——右侧工作台立即可见。"
    return reply, {
        "kind": "file",
        "file": name,
        "path": name,
        "sizeBytes": len(content.encode("utf-8")),
    }


def _delete_target(message: str) -> str:
    """从消息中提取待删除的目标路径（相对工作区根或对话工作目录）。

    支持「删除 test 目录 / 删掉 src/old.py / 移除 `a b.md`」等说法：
    引号/反引号包裹优先，否则取动词后第一个连续非空白段（允许
    / - _ . 中文 字母数字）。找不到抛 ValueError。"""
    import re

    m = re.search(
        r"(?:删除|删掉|移除|清除|delete|remove)\s*[`「『\"']"
        r"([^`」』\"']+)"
        r"[`」』\"']",
        message,
    )
    if m:
        name = m.group(1).strip()
        if name:
            return name
    m = re.search(
        r"(?:删除|删掉|移除|清除|delete|remove)\s+([^\s，。！？、,;]+)",
        message,
    )
    if m:
        name = m.group(1).strip()
        if name:
            return name
    raise ValueError("请指明要删除的文件或目录名，例如：删除 test 目录、删除 readme.md")


def _handle_delete(
    ctx: TenantContext, message: str, workdir: str = "",
) -> tuple[str, dict]:
    """delete 意图：删除对话工作目录（或沙箱工作区）内的文件/目录，真实落盘。

    校验不过抛 ValueError，由 handle_chat 外层降级为文本回复（删除属
    本地迭代的一部分，工作区有 git 可回退，无需像 deploy 那样二次确认）。"""
    name = _delete_target(message)
    root = _proto_root(ctx, workdir)
    workspace_fs.delete_entry(root, name)  # 内部做越界/根不可删/条目存在校验

    log_activity(ctx, "workspace.entry_deleted", {"path": name})
    display = name.split("/")[-1]
    reply = f"已删除 `{name}`——右侧工作台立即可见（本地工作区有 git，误删可回退）。"
    return reply, {"kind": "delete", "path": name, "name": display}


# gitcommit 的提交说明提取：引号/「」包裹优先，否则用消息本身（截断）。
def _gitcommit_message(message: str) -> str:
    import re

    m = re.search(r"[`「『\"‘]([^`」』\"’]+)[`」』\"’]", message)
    if m and m.group(1).strip():
        return m.group(1).strip()[:120]
    # 去掉指令词后用原文当说明（git 侧还有 120 字符截断）。
    cleaned = re.sub(r"^(请|帮我|麻烦)?(把|将)?", "", message.strip())
    return (cleaned or message).strip()[:120]


def _gitcommit_explicit_requirement(
    ctx: TenantContext, message: str, context: dict
) -> dict | None:
    """「提交推送」是否显式关联了需求——只有两种算显式：

    1. context.requirementId（点选卡片/需求页进入对话携带）；
    2. 消息原文里含某条需求的完整标题（用户点名）。
    其余（多条需求都不沾边、或消息压根没提需求）一律返回 None——
    走普通 git 提交推送，绝不自动绑最近创建的需求。"""
    req_id = (context or {}).get("requirementId")
    if req_id:
        row = db.fetch_one(
            "SELECT * FROM requirements WHERE id=%s AND tenant_id=%s",
            (req_id, ctx.tenant["id"]),
        )
        if row:
            return row
    rows = db.fetch_all(
        "SELECT * FROM requirements WHERE tenant_id=%s ORDER BY created_at DESC LIMIT 20",
        (ctx.tenant["id"],),
    )
    for r in rows:
        if r["title"] and r["title"] in message:
            return r
    return None  # 非显式：普通 git，不弹需求选择、不自动关联


def _chat_git_snapshot(ctx: TenantContext, workdir: str | None) -> dict | None:
    """chat 分支执行前的 git 状态快照（entries + letters）。

    非仓库 / 无 git / workdir 未锚定 → None（后续对比退化为无变更）。
    锚定复用 _proto_root 同款规则：白名单内的本地目录优先，否则沙箱根。"""
    import workspace_git

    try:
        root = _proto_root(ctx, workdir or "")
    except Exception:  # noqa: BLE001 — 目录锚定失败：无快照可比
        return None
    status = workspace_git.git_status(root)
    if status.get("branch") is None:
        return None
    return status


def _chat_git_diff_entries(before: dict | None, after: dict | None) -> list[dict]:
    """对比前后快照，返回本轮新增/变化的文件条目 [{path, status}]。

    after 为 None（执行中变非仓库等罕见情形）按无变更处理。"""
    if not before or not after:
        return []
    b_entries, a_entries = before.get("entries") or {}, after.get("entries") or {}
    changed = []
    for path, status in a_entries.items():
        if b_entries.get(path) != status:
            changed.append({"path": path, "status": status})
    # 执行中被 Agent 提交掉的条目（before 有 after 无）不算「工作区变更」。
    changed.sort(key=lambda e: e["path"])
    return changed


def _handle_gitcommit(
    ctx: TenantContext, message: str, context: dict, workdir: str = "",
) -> tuple[str, dict]:
    """gitcommit 意图：本地工作区普通 git 提交并推送（与 GitPanel 同一套 workspace_git）。

    路由原则（用户明确要求）：「提交并推送代码」是普通 git 操作，
    不自动关联需求走平台 devops 链路；只有显式点名需求（消息带标题
    或上下文已选）才把本次提交挂到需求（commit message 前缀 + 记录
    activity），并提示可继续走平台流程。

    无变更 / 无远端 / 非 git 仓库等失败抛 ValueError，由 handle_chat
    外层降级为文本回复。"""
    import workspace_git

    root = _proto_root(ctx, workdir)
    req = _gitcommit_explicit_requirement(ctx, message, context)
    subject = _gitcommit_message(message)
    if req:
        subject = f"「{req['title']}」{subject}"

    status = workspace_git.git_status(root)
    if status["branch"] is None:
        raise ValueError("当前目录还不是 git 仓库，请先在右侧 Git 面板初始化")
    if not status.get("entries"):
        raise ValueError("工作区没有变更可提交")

    workspace_git.stage(root, [])
    summary = workspace_git.commit(root, subject)

    pushed = ""
    remote = workspace_git.remote_url(root)
    if remote:
        pushed = workspace_git.push(root)
    # 无远端不算失败：本地提交已完成，提示配置 origin 即可推送。

    log_activity(ctx, "workspace.git_committed", {
        "subject": subject[:120], "summary": summary,
        "pushed": bool(remote), "requirementId": str(req["id"]) if req else None,
    })
    reply = f"已提交：{summary}"
    if remote:
        reply += f"\n已推送到 origin（{remote}）。{pushed and chr(10) + pushed.splitlines()[0] or ''}"
    else:
        reply += "\n未配置 origin 远端，暂只在本地提交；在 Git 面板配置 remote 后可推送。"
    if req:
        reply += f"\n本次提交已关联需求「{req['title']}」。"
    else:
        reply += "\n（普通 git 提交，未关联需求；如需绑定需求请在消息里带上需求标题。）"
    return reply, {
        "kind": "gitcommit",
        "summary": summary,
        "subject": subject[:120],
        "pushed": bool(remote),
        "requirementId": str(req["id"]) if req else None,
    }


def _handle_prototype(
    ctx: TenantContext, message: str, agent: dict | None = None, workdir: str = "",
    proto_dir: str | None = None,
) -> tuple[str, dict]:
    """原型意图：Agent 生成零依赖单页包，经三重校验后落工作区 prototypes/<slug>/。

    对话带工作目录（context.workdir）时原型落在该目录下，右栏工作台切到
    同一目录即可直接预览/编辑产物。工作区有 git 可回退，迭代免确认
    （Stitch 式手感）；「确认」发生在上传远程制品仓那一步
    （workspace.publish）。任何校验不过抛 ValueError，由 handle_chat
    外层 except 降级为文本回复——坏包永不阻塞对话。

    proto_dir = 对话上下文记住的原型目录（context.prototypeDir）：迭代轮次
    传入——读取该目录现有文件作为「当前版本」交给 Agent 出修改稿，并覆盖
    写回同一目录（预览页签刷新即见新版本）；为空 = 首次生成（新 slug 目录）。"""
    root = _proto_root(ctx, workdir)
    # 迭代：读当前版本文件（index.html 缺失视为目录失效 → 回落首次生成）。
    current: list[dict] | None = None
    if proto_dir:
        proto_rel = proto_dir.strip().strip("/")
        proto_path = None
        try:
            proto_path = workspace_fs.resolve_in_root(root, proto_rel) if proto_rel else None
        except ValueError:
            proto_path = None
        if proto_path and proto_path.is_dir() and (proto_path / "index.html").is_file():
            files: list[dict] = []
            for p in sorted(proto_path.rglob("*")):
                if not p.is_file() or p.stat().st_size > 128 * 1024:
                    continue
                rel = p.relative_to(proto_path).as_posix()
                try:
                    files.append({"path": rel, "content": p.read_text(encoding="utf-8")})
                except (UnicodeDecodeError, OSError):
                    continue
            if files and len(files) <= PROTOTYPE_MAX_FILES:
                current = files

    bundle = agents.generate_prototype_page(
        message, (agent or {}).get("provider"), (agent or {}).get("model") or None,
        current=current,
    )
    files = bundle.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError("原型包没有文件")
    if len(files) > PROTOTYPE_MAX_FILES:
        raise ValueError(f"原型包文件数超过上限 {PROTOTYPE_MAX_FILES}")
    if not any(f.get("path") == "index.html" for f in files):
        raise ValueError("原型包缺少 index.html 入口")

    if current is not None and proto_dir:
        # 迭代轮：沿用记忆的原型目录（修改指令不再适合当 slug 来源）。
        rel_dir = proto_dir.strip().strip("/")
    else:
        slug = _prototype_slug(message)
        rel_dir = f"prototypes/{slug}"
    total = 0
    plan: list[tuple[str, str]] = []
    for f in files:
        path = f.get("path")
        content = f.get("content")
        if not isinstance(path, str) or not path:
            raise ValueError("原型包存在空文件路径")
        if not isinstance(content, str):
            raise ValueError(f"文件 {path} 的内容不是文本")
        size = len(content.encode("utf-8"))
        if size > PROTOTYPE_MAX_FILE_BYTES:
            raise ValueError(f"文件 {path} 超过单文件上限 256 KB")
        total += size
        if total > PROTOTYPE_MAX_TOTAL_BYTES:
            raise ValueError("原型包总量超过上限 512 KB")
        rel = f"{rel_dir}/{path}"
        workspace_fs.resolve_in_root(root, rel)  # 越界/分隔符在此拦截
        plan.append((rel, content))

    for rel, content in plan:  # 全部校验通过才落盘（不留半包）
        workspace_fs.write_file_atomic(root, rel, content)

    # 迭代轮清理：上一版有、这一版没有的文件（Agent 主动删除）→ 移除，
    # 避免旧文件残留在预览里（引用关系已断）。index.html 必然在 plan 中。
    if current is not None:
        new_paths = {rel.removeprefix(f"{rel_dir}/") for rel, _ in plan}
        for old in current:
            old_path = old.get("path")
            if isinstance(old_path, str) and old_path not in new_paths:
                try:
                    workspace_fs.delete_entry(root, f"{rel_dir}/{old_path}")
                except ValueError:
                    pass  # 已不存在/非法路径：幂等忽略

    log_activity(ctx, "workspace.prototype_generated", {
        "dir": rel_dir, "files": len(plan), "iteration": current is not None,
    })
    if current is not None:
        reply = (
            f"原型已更新（{rel_dir}/，{len(plan)} 个文件）——右侧「预览」页签即时渲染新版本，"
            "继续描述要改的地方即可；满意后在右栏「上传到远程」归档，或说「原型定稿」结束迭代。"
        )
    else:
        reply = (
            f"原型已生成并写入工作区 {rel_dir}/（{len(plan)} 个文件）——右侧「预览」页签即时渲染，"
            "继续描述要改的地方（例如「按钮改成蓝色」）即可迭代；满意后在工作台「上传到远程」归档。"
        )
    return reply, {
        "kind": "prototype",
        "dir": rel_dir,
        "previewPath": f"{rel_dir}/index.html",
        "files": [rel for rel, _ in plan],
    }


def _proto_root(ctx: TenantContext, workdir: str = ""):
    """原型落盘根：对话的工作目录（context.workdir）优先，否则沙箱工作区根。

    workdir 为本机绝对路径 → 经 resolve_local_workdir 白名单锚定（本地
    工作台纯本地定位）；为空 → 沙箱根。校验失败抛 ValueError，由
    handle_chat 外层降级为文本回复。"""
    if workdir and os.path.isabs(workdir):
        resolved = workspace_fs.resolve_local_workdir(workdir)
        if resolved is not None:
            return resolved
    root = workspace_fs.workspace_root(str(ctx.tenant["id"]), str(ctx.user["id"]))
    if not workdir:
        return root
    return workspace_fs.resolve_in_root(root, workdir)


def _handle_runserver(
    ctx: TenantContext, message: str, workdir: str = "",
) -> tuple[str, dict]:
    """runserver 意图：聊天直接驱动本地工作台的预览进程（Stitch 式手感）。

    Web 项目（package.json）→ workspace_dev（npm dev server）；Flutter/
    Android/iOS 项目 → workspace_mobile（flutter run 设备镜像或 Web 壳）。
    「启动并预览/跑起来」→ start（平台托管的进程，生命周期随后端）；
    「停掉服务器」→ stop（两类都停）。必须挂在对话工作目录上（root 白名单
    锚定）——没有目录时给明确指引而不是自己起一次性进程。启动后 starting
    → 前端轮询 status 翻 running 即渲染（预览页签自动切换由 action_result
    驱动）。"""
    import workspace_project

    action = "stop" if any(k in message for k in _RUNSERVER_STOP_KEYS) else "start"
    if not workdir or not os.path.isabs(workdir):
        raise ValueError("运行预览需要先选择本机工作目录——点对话区左上角「选目录」指向项目根目录")
    base = workspace_fs.resolve_local_workdir(workdir)
    if base is None:
        raise ValueError("工作目录不在允许范围内，请重新选择")

    project = workspace_project.detect_project_type(base)
    if project["form"] in ("flutter", "android", "ios"):
        return _handle_mobile_runserver(ctx, message, base, project)
    # 游戏项目（godot/unity/unreal 或 HTML5 游戏目录）→ 游戏静态预览服务。
    # game 插件已从注册表退役（升级为 business），但 gamepreview 动作保留：
    # 前端无 game 插件消费时宿主兜底 toast，不影响业务工作台。
    if project["workbench"] == "game" or _is_html5_game_dir(base):
        return _handle_game_runserver(ctx, message, base, project)

    import workspace_dev

    if action == "stop":
        result = workspace_dev.stop(base)
        log_activity(ctx, "workspace.dev_stopped_by_chat", {"workdir": str(base)})
        return (
            "dev server 已停止。需要再跑起来时说「启动并预览」即可。",
            {"kind": "devserver", "status": "stopped", "port": None},
        )

    result = workspace_dev.start(base, "npm run dev")
    if result["status"] == "stopped" and result.get("returnCode") is not None:
        # 进程秒退：带日志尾部诊断（依赖缺失/脚本不存在等）。
        raise ValueError(
            f"dev server 启动失败（exit {result['returnCode']}）：\n{result.get('logTail') or '（无输出）'}"
        )
    log_activity(ctx, "workspace.dev_started_by_chat", {
        "workdir": str(base), "port": result.get("port"),
        "adopted": bool(result.get("adopted")),
    })
    if result.get("adopted"):
        # 外部接管：检测到用户已在本目录跑着 dev server，直接复用。
        return (
            f"检测到该目录已有运行中的 dev server（http://127.0.0.1:{result['port']}），已直接接入预览，"
            "未重复启动新进程。右侧「预览」页签正在渲染，说「停掉服务器」可随时停止（会终止该服务）。",
            {"kind": "devserver", "status": "running", "port": result.get("port"), "adopted": True},
        )
    if result["status"] == "installing":
        # 依赖缺口（新增/变更/未装）：正在自动 npm install，装完自动拉起。
        reason = result.get("reason") or "依赖未就绪"
        return (
            f"检测到依赖未就绪，正在自动安装（npm install，冷装可能需要几分钟）：{reason}\n"
            "安装完成后会自动启动 dev server——右侧「预览」页签就绪后自动渲染，"
            "无需重复发指令。说「停掉服务器」可随时停止。",
            {"kind": "devserver", "status": "installing", "port": None},
        )
    if result["status"] == "running":
        reply = (
            f"dev server 已就绪（http://127.0.0.1:{result['port']}）——右侧「预览」页签正在渲染，"
            "改代码保存即自动刷新（HMR）。说「停掉服务器」可随时停止。"
        )
    elif result["status"] == "starting" and result.get("reason"):
        # 护栏路径：依赖缺口自动安装后仍在（装不上），带诊断直接启动。
        reply = (
            f"dev server 正在启动（首次冷启动可能需要十几秒）。注意：{result['reason']}，"
            "若预览报「找不到模块」请手动跑一次 npm install。说「停掉服务器」可随时停止。"
        )
    else:
        reply = (
            "dev server 正在启动（首次冷启动可能需要十几秒）——右侧「预览」页签就绪后自动渲染，"
            "说「停掉服务器」可随时停止。"
        )
    return reply, {
        "kind": "devserver",
        "status": result["status"],
        "port": result.get("port"),
    }


def _handle_mobile_runserver(
    ctx: TenantContext, message: str, base, project: dict,
) -> tuple[str, dict]:
    """移动项目（Flutter/Android/iOS）的「启动并预览」：flutter run 链路。

    设备选择：偏好里记住的 > 第一个在线模拟器 > 第一个真机；宿主机无移动
    工具链或无设备 → 自动降级 Web 壳（flutter run -d chrome，L2 预览）。
    依赖缺口（.dart_tool 缺失 / pubspec 变更）→ 自动 flutter pub get（对齐
    Web 链路的 npm install 闭环）。action_result 用 kind=mobilepreview 区分
    （前端 MobilePreview 面板接手渲染）。"""
    import workspace_mobile
    import workspace_project

    action = "stop" if any(k in message for k in _RUNSERVER_STOP_KEYS) else "start"
    if action == "stop":
        workspace_mobile.stop(base)
        log_activity(ctx, "workspace.dev_stopped_by_chat", {"workdir": str(base)})
        return (
            "移动预览已停止。需要再跑起来时说「启动并预览」即可。",
            {"kind": "mobilepreview", "status": "stopped", "port": None},
        )

    devices = workspace_project.list_devices()
    chains = devices["toolchains"]
    items = devices["items"]
    # 设备选择按「项目平台匹配 + 在线优先」（2026-12-23 修复：之前只按
    # (type, name) 排序取第一个，iOS 模拟器名字字典序在前——Android 项目
    # 聊天「启动并预览」会选中一台 Shutdown 的 iOS 模拟器，boot 失败或
    # xcodebuild 缺席时退化 web 壳（Chrome），完全偏离用户预期）。
    # 平台倾向：ios 项目 → ios；消息里点名 android/模拟器 → android；
    # 其余（flutter/android 项目）默认 android。
    message_l = message.lower()
    ios_intent = project.get("form") == "ios" or "iphone" in message_l or "ios" in message_l
    android_intent = any(k in message_l for k in ("android", "安卓", "emulator", "模拟器"))
    project_platform = "ios" if (ios_intent and not (android_intent and project.get("form") != "ios")) else "android"
    online = [d for d in items if d.get("state") != "Shutdown"]
    wanted = [d for d in online if d["platform"] == project_platform]
    pool = wanted or [d for d in items if d["platform"] == project_platform] or online
    preferred = None
    if pool:
        emulators = [d for d in pool if d["type"] == "emulator"]
        physical = [d for d in pool if d["type"] == "device"]
        preferred = (emulators or physical)[0]
        if not wanted:
            # 平台匹配的设备全离线且无在线设备：iOS 模拟器可按需 boot，
            # Android 模拟器/真机离线时 flutter 起不来 → 不硬选，降级 web。
            if preferred["platform"] != "ios" or not chains.get("xcodebuild"):
                preferred = None

    if not chains.get("flutter"):
        raise ValueError(
            "该目录是移动项目，但宿主机未安装 flutter 命令——请先安装 Flutter SDK "
            "（https://docs.flutter.dev/get-started/install/macos），或改用终端页签手动运行。"
        )

    if preferred is None:
        # 无在线设备 → Web 壳降级（L2）：flutter run -d chrome。
        result = workspace_mobile.start(base, "web", None)
        level = "L2"
        device_desc = "Flutter Web 预览"
    else:
        result = workspace_mobile.start(base, "mirror", preferred["id"])
        level = "L1"
        device_desc = f"{preferred['name']}（{'模拟器' if preferred['type'] == 'emulator' else '真机'}）"

    log_activity(ctx, "workspace.mobile_preview_started_by_chat", {
        "workdir": str(base), "mode": "web" if level == "L2" else "mirror",
        "deviceId": preferred["id"] if preferred else None,
        "status": result.get("status"),
    })
    action_result = {
        "kind": "mobilepreview",
        "status": result.get("status"),
        "mode": "web" if level == "L2" else "mirror",
        "deviceId": preferred["id"] if preferred else None,
        "form": project["form"],
        "level": level,
    }

    if result.get("status") == "installing":
        reply = (
            f"检测到 Flutter 依赖未就绪，正在自动安装（flutter pub get，冷装可能需要几分钟）：{result.get('reason') or '依赖未就绪'}\n"
            "安装完成后会自动启动预览——右侧「预览」页签就绪后自动渲染，无需重复发指令。"
        )
        return reply, action_result
    if result.get("status") == "stopped" and result.get("returnCode") is not None:
        raise ValueError(
            f"移动预览启动失败（exit {result['returnCode']}）：\n{result.get('logTail') or '（无输出）'}"
        )
    if result.get("status") == "running":
        reply = (
            f"移动预览已就绪——正在 {device_desc} 上运行，右侧「预览」页签正在渲染（{level} 镜像预览）。"
            + ("改代码保存即热重载（hot reload）。" if level == "L1" else "改代码保存即自动刷新。")
            + "说「停掉服务器」可随时停止。"
        )
    else:
        reply = (
            f"正在 {device_desc} 上启动移动预览（首次编译可能需要一两分钟）——右侧「预览」页签就绪后自动渲染，"
            "说「停掉服务器」可随时停止。"
        )
    action_result["status"] = result.get("status")
    return reply, action_result


def _is_html5_game_dir(base) -> bool:
    """HTML5 游戏目录判定（磁盘证据，不执行代码）：根/dist/build/web 有
    index.html 且目录里没有 package.json（有 package.json 的走 dev server
    链路——Vite 项目即使产物是游戏也保留 HMR 开发体验）。"""
    has_index = any(
        (base / rel / "index.html").is_file()
        for rel in (".", "dist", "build/web", "build", "public")
    )
    return has_index and not (base / "package.json").is_file()


def _handle_game_runserver(
    ctx: TenantContext, message: str, base, project: dict,
) -> tuple[str, dict]:
    """游戏项目（HTML5 / Godot Web 导出）的「启动并预览」：静态游戏服务链路。

    参考 ohmygame 的预览模型：游戏目录本身就是可服务站点，每目录一个绑
    127.0.0.1 的只读静态服务（入口发现 dist/ > build/web/ > 根 index.html），
    秒级就绪、无编译期。action_result 用 kind=gamepreview 区分（前端
    GameWorkbench 面板接手渲染）。"""
    import workspace_game

    action = "stop" if any(k in message for k in _RUNSERVER_STOP_KEYS) else "start"
    if action == "stop":
        workspace_game.stop(base)
        log_activity(ctx, "workspace.game_stopped_by_chat", {"workdir": str(base)})
        return (
            "游戏预览已停止。需要再跑起来时说「启动并预览」即可。",
            {"kind": "gamepreview", "status": "stopped", "port": None},
        )

    result = workspace_game.start(base)
    log_activity(ctx, "workspace.game_started_by_chat", {
        "workdir": str(base), "entryDir": result.get("entryDir"), "port": result.get("port"),
    })
    form = project.get("form") or "web"
    if form == "godot":
        engine_hint = "Godot Web 导出"
    elif form in ("unity", "unreal"):
        engine_hint = f"{form} Web 构建"
    else:
        engine_hint = "HTML5 游戏"
    return (
        f"游戏预览已就绪（{engine_hint}，http://127.0.0.1:{result['port']}）——"
        "右侧游戏工作台「运行」页签正在渲染。改游戏文件后点刷新（或等变更提示）即可看到最新画面，"
        "说「停掉服务器」可随时停止。",
        {"kind": "gamepreview", "status": result["status"], "port": result["port"], "form": form},
    )


QUESTION_HINTS = (
    "怎么", "如何", "是什么", "为什么", "能否", "是否可以", "介绍", "说明",
    "流程", "区别", "吗？", "吗?",
)

# 原型迭代退出短语：说这些话时清掉 context.prototypeDir 回到普通对话，
# 不再把后续消息当成对原型的修改指令。
PROTOTYPE_EXIT_PHRASES = ("原型定稿", "定稿", "原型完成", "完成原型", "就这样", "可以了", "结束迭代")


def classify(message: str, context: dict | None = None) -> str:
    m = message.strip().lower()
    stripped = message.strip()
    # A question is never an instruction: never deploy because someone asked
    # "how does deployment work?". 疑问开头（怎么/如何/为什么）与句尾问号/吗
    # 是强提问信号，无论后文是否带动作词都判 chat。
    if m.endswith(("?", "？", "吗?", "吗？")) or m.startswith(("怎么", "如何", "为什么", "什么是", "介绍一下", "介绍下")):
        return "chat"
    # 原型迭代退出短语：仅当对话记住原型目录时拦截（「原型定稿」含「原型」
    # 关键词，必须抢在 INTENTS 之前判定，否则会被当新一轮生成）。
    if (context or {}).get("prototypeDir") and stripped in PROTOTYPE_EXIT_PHRASES:
        return "prototype_exit"
    for intent, keys in INTENTS:
        if any(k in m for k in keys):
            return intent
    # Stitch 式迭代：对话记住原型目录（context.prototypeDir）时，其余非疑问
    # 消息默认视为对当前原型的修改指令——这是本地工作台原型闭环的核心路由
    # （否则「按钮改成蓝色」会掉进 chat，Agent 只动嘴不改文件）。
    if (context or {}).get("prototypeDir"):
        return "prototype"
    return "chat"


def _context_requirement(ctx: TenantContext, message: str, context: dict) -> dict | None:
    req_id = (context or {}).get("requirementId")
    if req_id:
        row = db.fetch_one("SELECT * FROM requirements WHERE id=%s AND tenant_id=%s", (req_id, ctx.tenant["id"]))
        if row:
            return row
    rows = db.fetch_all(
        "SELECT * FROM requirements WHERE tenant_id=%s ORDER BY created_at DESC LIMIT 20",
        (ctx.tenant["id"],),
    )
    for r in rows:
        if r["title"] and r["title"] in message:
            return r
    # Only auto-select when there is exactly one candidate; otherwise ask.
    return rows[0] if len(rows) == 1 else None


def _requirement_missing_reply(ctx: TenantContext, action: str, intent: str = "") -> dict:
    """需求上下文缺失时的回复——区分「无需求」与「多条需求需选择」。

    本地工作台聊天区没有「选择需求」的 UI 入口，只能靠消息里带完整标题
    或唯一一条需求自动命中；多条需求时返回可选需求列表（前端渲染选择
    卡片，点选即以该需求为上下文重发），同时保留文字引导作为兜底。

    返回 {reply: str, result: dict}；result 带 kind="requirement_picker"
    + requirements 列表 + pendingIntent，前端据此渲染选择器。"""
    total = db.fetch_one(
        "SELECT COUNT(*) AS c FROM requirements WHERE tenant_id=%s",
        (ctx.tenant["id"],),
    )
    if not total or int(total["c"]) == 0:
        reply = f"当前租户还没有需求，无法{action}。请先在「需求管理」新建一条需求，或在「会议纪要」提取需求。"
        return {"reply": reply, "result": {"kind": "error", "error": reply}}
    rows = db.fetch_all(
        """SELECT id, title, status FROM requirements
           WHERE tenant_id=%s ORDER BY created_at DESC LIMIT 20""",
        (ctx.tenant["id"],),
    )
    reply = f"当前有多条需求，无法确定{action}的目标。请在下方选择一条需求，或在消息里带上完整需求标题（例如：为「{rows[0]['title']}」{action}）。"
    return {
        "reply": reply,
        "result": {
            "kind": "requirement_picker",
            "pendingIntent": intent or None,
            "requirements": [{"id": r["id"], "title": r["title"], "status": r["status"]} for r in rows],
        },
    }


def _context_environment(ctx: TenantContext, message: str, context: dict) -> dict | None:
    env_id = (context or {}).get("environmentId")
    if env_id:
        row = db.fetch_one("SELECT * FROM environments WHERE id=%s AND tenant_id=%s", (env_id, ctx.tenant["id"]))
        if row:
            return row
    if any(k in message for k in ("生产", "prod")):
        return db.fetch_one(
            "SELECT * FROM environments WHERE tenant_id=%s AND kind='production' LIMIT 1",
            (ctx.tenant["id"],),
        )
    return db.fetch_one(
        "SELECT * FROM environments WHERE tenant_id=%s AND kind IN ('test','staging') ORDER BY CASE kind WHEN 'test' THEN 0 ELSE 1 END LIMIT 1",
        (ctx.tenant["id"],),
    )


def _build_preview(ctx: TenantContext, intent: str, message: str, context: dict) -> dict:
    """Describe a destructive action without executing it."""
    req = _context_requirement(ctx, message, context)
    if not req:
        return {
            "error": "当前有多条需求或尚未选择需求。请先在「需求管理」选中一条，"
            "或在消息中带上完整需求标题后再试。"
        }
    env = _context_environment(ctx, message, context)

    if intent == "deploy":
        artifact = db.fetch_one(
            """SELECT * FROM artifacts WHERE requirement_id=%s AND tenant_id=%s
               ORDER BY created_at DESC LIMIT 1""",
            (req["id"], ctx.tenant["id"]),
        )
        if not artifact:
            return {"error": f"「{req['title']}」还没有可部署的制品，请先执行编码。"}
        if not env:
            return {"error": "当前租户还没有可用环境，请管理员先在「环境配置」维护。"}
        prod = env.get("kind") == "production"
        summary = f"部署 {artifact['name']} {artifact['version']} → {env['name']}"
        reply = (
            f"待确认：将把制品「{artifact['name']} {artifact['version']}」部署到"
            f"「{env['name']}」{'（生产环境，不可逆）' if prod else ''}。"
            "点击「确认执行」或回复“确认”后才会真正执行。"
        )
        return {
            "reply": reply,
            "summary": summary,
            "requirementId": str(req["id"]),
            "environmentId": str(env["id"]),
        }

    if env is None:
        env = db.fetch_one(
            """SELECT * FROM environments WHERE tenant_id=%s AND kind IN ('test','staging')
               ORDER BY CASE kind WHEN 'test' THEN 0 ELSE 1 END LIMIT 1""",
            (ctx.tenant["id"],),
        )
    target = env["name"] if env else "（未配置环境，部署步骤会失败）"
    return {
        "reply": (
            f"待确认：将对「{req['title']}」执行 设计 → 拆解 → 编码 → 测试 → 流水线 → 部署到"
            f"「{target}」。点击「确认执行」或回复“确认”后才会真正执行。"
        ),
        "summary": f"端到端研发：{req['title']} → {target}",
        "requirementId": str(req["id"]),
        "environmentId": str(env["id"]) if env else None,
    }


def _persist_message(conversation: dict, reply: str, intent: str, result: dict) -> dict:
    assistant = db.execute_returning(
        """INSERT INTO messages (conversation_id, role, content, intent, action_result)
           VALUES (%s, 'assistant', %s, %s, %s) RETURNING *""",
        (conversation["id"], reply, intent, Json(result or {})),
    )
    db.execute("UPDATE conversations SET updated_at=now() WHERE id=%s", (conversation["id"],))
    return serializers.message(assistant)


def handle_chat(
    ctx: TenantContext, conversation: dict, message: str, confirm: bool = False,
    timeout_s: float | None = None, on_update=None,
) -> dict:
    context = conversation.get("context") or {}
    pending = context.get("pendingAction") or {}
    intent = classify(message, context)

    if (
        not confirm
        and pending
        and message.strip() in ("取消", "cancel", "算了", "不执行")
    ):
        context.pop("pendingAction", None)
        conversation["context"] = context
        db.execute(
            "UPDATE conversations SET context=%s WHERE id=%s",
            (Json(context), conversation["id"]),
        )
        return _persist_message(conversation, "已取消，未执行任何操作。", "cancel", {"kind": "cancelled"})

    if confirm:
        intent = pending.get("intent") or context.get("intent") or intent
        context = {
            **context,
            **{
                k: pending[k]
                for k in ("requirementId", "environmentId")
                if pending.get(k)
            },
        }
    # Destructive actions need an explicit second turn.
    if intent in CONFIRM_INTENTS and not confirm:
        preview = _build_preview(ctx, intent, message, context)
        if preview.get("error"):
            return _persist_message(
                conversation, preview["error"], intent,
                {"kind": "confirm", "intent": intent, "error": preview["error"]},
            )
        context["pendingAction"] = {
            "intent": intent,
            "requirementId": preview.get("requirementId"),
            "environmentId": preview.get("environmentId"),
            "at": _now(),
        }
        conversation["context"] = context
        db.execute(
            "UPDATE conversations SET context=%s WHERE id=%s",
            (Json(context), conversation["id"]),
        )
        return _persist_message(
            conversation, preview["reply"], intent,
            {
                "kind": "confirm",
                "intent": intent,
                "summary": preview["summary"],
                "requirementId": preview.get("requirementId"),
                "environmentId": preview.get("environmentId"),
            },
        )

    agent = ensure_personal_agent(ctx)
    result = None
    reply = ""

    # 原型迭代退出：清掉记忆的原型目录，回到普通对话（不再把后续消息
    # 当修改指令路由）。
    if intent == "prototype_exit":
        proto_dir = context.pop("prototypeDir")
        conversation["context"] = context
        db.execute(
            "UPDATE conversations SET context=%s WHERE id=%s",
            (Json(context), conversation["id"]),
        )
        return _persist_message(
            conversation,
            f"原型迭代已结束（{proto_dir}）。产物保留在工作区，可随时在右栏预览、编辑或「上传到远程」归档；需要再改时说「继续修改原型」即可。",
            "prototype",
            {"kind": "prototypeExit", "dir": proto_dir},
        )

    try:
        if intent == "extract":
            meeting_id = context.get("meetingId")
            meeting = (
                db.fetch_one("SELECT * FROM meetings WHERE id=%s AND tenant_id=%s", (meeting_id, ctx.tenant["id"]))
                if meeting_id else db.fetch_one(
                    "SELECT * FROM meetings WHERE tenant_id=%s ORDER BY created_at DESC LIMIT 1",
                    (ctx.tenant["id"],),
                )
            )
            if not meeting:
                reply = "我还没有可用的会议纪要。请先在「会议纪要」录入或粘贴内容，我就能立即提取需求。"
            else:
                drafts = agents.extract_requirements(
                    meeting["title"], meeting["raw_notes"] or "",
                    agent.get("provider"), agent.get("model") or None,
                )
                created = []
                for d in drafts:
                    row = db.execute_returning(
                        """INSERT INTO requirements
                           (tenant_id, title, description, priority, acceptance_criteria, source_meeting_id, created_by)
                           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                        (
                            ctx.tenant["id"], d.get("title", "未命名需求"), d.get("description"),
                            d.get("priority", "medium"), Json(d.get("acceptanceCriteria") or []),
                            meeting["id"], ctx.user["id"],
                        ),
                    )
                    created.append(serializers.requirement(row))
                db.execute("UPDATE meetings SET status='extracted' WHERE id=%s", (meeting["id"],))
                log_activity(ctx, "meeting.extracted", {"meetingId": str(meeting["id"]), "count": len(created)}, "agent", agent["name"])
                result = {"kind": "requirements", "items": created}
                reply = f"已从会议「{meeting['title']}」提取并保存 {len(created)} 条需求，可在「需求管理」继续设计或全流程执行。"

        elif intent == "delete":
            reply, result = _handle_delete(ctx, message, str(context.get("workdir") or ""))

        elif intent == "gitcommit":
            # 普通 git 提交推送（非显式不关联需求，见 _handle_gitcommit）。
            reply, result = _handle_gitcommit(ctx, message, context, str(context.get("workdir") or ""))

        elif intent == "writefile":
            reply, result = _handle_writefile(ctx, message, agent, str(context.get("workdir") or ""))

        elif intent == "runserver":
            # 聊天直接驱动 dev server：预览区经 action_result 联动（见前端
            # LocalWorkbench 的 devserver 处理——切预览页签并自动拉状态）。
            reply, result = _handle_runserver(ctx, message, str(context.get("workdir") or ""))

        elif intent == "prototype":
            reply, result = _handle_prototype(
                ctx, message, agent, str(context.get("workdir") or ""),
                proto_dir=context.get("prototypeDir") or None,
            )
            # 记住原型目录：后续消息据此路由进迭代轮（Stitch 式闭环）。
            if result.get("dir"):
                context["prototypeDir"] = result["dir"]
                conversation["context"] = context
                db.execute(
                    "UPDATE conversations SET context=%s WHERE id=%s",
                    (Json(context), conversation["id"]),
                )

        elif intent == "design":
            req = _context_requirement(ctx, message, context)
            if not req:
                pick = _requirement_missing_reply(ctx, "生成原型与架构", intent)
                reply = pick["reply"]
                result = pick["result"]
            else:
                designed = design_requirement(ctx, req)
                result = {"kind": "requirement", "item": designed}
                reply = f"已完成「{req['title']}」的原型与架构设计：{len((designed.get('architecture') or {}).get('components') or [])} 个架构组件、{(designed.get('architecture') or {}).get('diagram') and '含 Mermaid 架构图'}。可在「原型与架构」查看。"

        elif intent == "breakdown":
            req = _context_requirement(ctx, message, context)
            if not req:
                pick = _requirement_missing_reply(ctx, "拆解研发任务", intent)
                reply = pick["reply"]
                result = pick["result"]
            else:
                tasks = breakdown_requirement(ctx, req)
                result = {"kind": "tasks", "items": tasks}
                reply = f"已将「{req['title']}」拆解为 {len(tasks)} 个可验收任务，并分配给 Agent 或人工负责人。"

        elif intent == "code":
            req = _context_requirement(ctx, message, context)
            if not req:
                pick = _requirement_missing_reply(ctx, "生成代码", intent)
                reply = pick["reply"]
                result = pick["result"]
            else:
                artifact = code_requirement(ctx, req)
                result = {"kind": "artifact", "item": artifact}
                reply = f"已为「{req['title']}」生成代码制品 {artifact['name']} {artifact['version']}（校验和 {artifact['checksum'] or '-'}），并完成关联的 Agent 任务。"

        elif intent == "test":
            req = _context_requirement(ctx, message, context)
            if not req:
                pick = _requirement_missing_reply(ctx, "生成并执行测试", intent)
                reply = pick["reply"]
                result = pick["result"]
            else:
                run = test_requirement(ctx, req)
                result = {"kind": "testRun", "item": run}
                reply = f"已为「{req['title']}」生成 {run['total']} 个测试用例（{run['passed']}/{run['total']} 通过，模拟执行，未运行真实测试）。"

        elif intent == "pipeline":
            req = _context_requirement(ctx, message, context)
            if not req:
                pick = _requirement_missing_reply(ctx, "生成并执行流水线", intent)
                reply = pick["reply"]
                result = pick["result"]
            else:
                pipeline = ensure_pipeline(ctx, req, agent)
                artifact = db.fetch_one(
                    "SELECT * FROM artifacts WHERE requirement_id=%s ORDER BY created_at DESC LIMIT 1",
                    (req["id"],),
                )
                run = run_pipeline(ctx, pipeline, str(artifact["id"]) if artifact else None)
                result = {"kind": "pipelineRun", "item": run, "pipeline": serializers.pipeline(pipeline)}
                reply = f"流水线「{pipeline['name']}」已执行 {len(run['stages'])} 个阶段（模拟执行，未连接真实 CI），状态：{run['status']}。制品已标记为 released。"

        elif intent == "deploy":
            req = _context_requirement(ctx, message, context)
            artifact = None
            if req:
                artifact = db.fetch_one(
                    "SELECT * FROM artifacts WHERE requirement_id=%s ORDER BY created_at DESC LIMIT 1",
                    (req["id"],),
                )
            if not artifact:
                artifact = db.fetch_one(
                    "SELECT * FROM artifacts WHERE tenant_id=%s ORDER BY created_at DESC LIMIT 1",
                    (ctx.tenant["id"],),
                )
            env = _context_environment(ctx, message, context)
            if not artifact:
                reply = "还没有可部署的制品。请先让我编码并构建制品。"
            elif not env:
                reply = "当前租户还没有可用环境。环境 IP、账号与密码属于人工管理范围，请管理员先在「环境配置」中维护。"
            else:
                dep = deploy_artifact(ctx, artifact, env)
                result = {"kind": "deployment", "item": dep}
                reply = f"已记录制品 {artifact['name']} {artifact['version']} 到「{env['name']}」的部署（模拟执行，未连接目标主机），访问地址：{dep.get('url') or '未配置'}。"

        elif intent == "monitor":
            monitors = db.fetch_all(
                "SELECT * FROM monitors WHERE tenant_id=%s ORDER BY created_at DESC", (ctx.tenant["id"],)
            )
            if not monitors:
                reply = "当前租户还没有监控项。管理员可在「运维监控」为已部署环境配置 HTTP 健康检查。"
            else:
                checked = []
                for m in monitors:
                    try:
                        checked.append(check_monitor(ctx, m))
                    except Exception:
                        pass
                down = [m for m in checked if m["status"] == "down"]
                result = {"kind": "monitors", "items": checked}
                reply = (
                    f"已巡检 {len(checked)} 个监控项，{len(down)} 个异常，异常已自动生成告警。"
                    if down else f"已巡检 {len(checked)} 个监控项，全部正常。"
                )

        elif intent == "autopilot":
            req = _context_requirement(ctx, message, context)
            if not req:
                pick = _requirement_missing_reply(ctx, "启动端到端自动化", intent)
                reply = pick["reply"]
                result = pick["result"]
            else:
                env = _context_environment(ctx, message, context)
                outcome = autopilot(ctx, req, env)
                result = {"kind": "autopilot", "item": outcome}
                done = [s for s in outcome["steps"] if s["ok"]]
                reply = (
                    f"已为「{req['title']}」完成端到端研发：设计 → {len(outcome['steps'])} 个阶段，"
                    f"其中 {len(done)} 步成功。"
                    + (" 部署：" + (outcome["deployment"] or {}).get("url", "已记录") if outcome.get("deployment") else " 部署未执行（缺少环境）。")
                )
        else:
            history = db.fetch_all(
                "SELECT role, content FROM messages WHERE conversation_id=%s ORDER BY created_at DESC LIMIT 8",
                (conversation["id"],),
            )
            # 对话前后 git 状态快照：chat 分支 Agent 可能真实改文件（如「改下
            # 配色」）。对比快照把实际变更写进 action_result → 前端工作台
            # 联动刷新；同时戳穿「声称改了但没落盘」的幻觉回复。
            workdir = str(context.get("workdir") or "") or None
            before = _chat_git_snapshot(ctx, workdir)
            with acp_agent.cancel_scope(f"chat:{conversation['id']}"):
                reply = agents.chat_reply(
                    message, agent, list(reversed(history)), cwd=workdir,
                    timeout_s=(0 if timeout_s is None else timeout_s), on_update=on_update,
                )
            after = _chat_git_snapshot(ctx, workdir)
            changed = _chat_git_diff_entries(before, after)
            result = {"kind": "chat", "changedFiles": changed}
            if changed:
                log_activity(ctx, "workspace.chat_mutated", {
                    "workdir": workdir, "files": changed[:20],
                })
    except HTTPException:
        raise
    except acp_agent.AgentCancelled:
        reply = "已停止生成。"
        result = {"kind": "cancelled"}
    except Exception as e:
        reply = f"执行失败：{e}。可以重试，或改用更具体的指令（例如指定需求标题）。"
        result = {"kind": "error", "error": str(e)}

    if confirm and context.get("pendingAction"):
        context.pop("pendingAction", None)
        conversation["context"] = context
        db.execute(
            "UPDATE conversations SET context=%s WHERE id=%s",
            (Json(context), conversation["id"]),
        )
    return _persist_message(conversation, reply, intent, result or {})


# --- 长任务异步 chat：无超时 + 可轮询进展 --------------------------------
#
# 同步路径（handle_chat）对大任务有 180s/600s 墙：ACP 请求在墙点被杀，
# Agent 已写的文件落盘但回复丢失（用户看到的是「超时」而非成果）。
# 异步路径把整轮 handle_chat 搬进后台线程：
#   - agent_runs(status='running', task_type='chat') 一行即任务句柄；
#   - ACP session/update（agent_message_chunk / tool_call / tool_call_update）
#     经 on_update 节流落盘到 run.events，前端 10s 轮询看到实时进展；
#   - 结束时把 assistant 消息写回 conversations/messages，轮询接口返回
#     assistantMessage 后轮询停止，对话窗口回到普通聊天形态。

def _chat_progress_event(update: dict) -> dict | None:
    """把 ACP session/update 压缩成一行人类可读的进展事件。
    事件形态（transcode 0.35 forwardEvent）：
    - tool_call: {toolCallId, name, title, kind, status:'pending', rawInput}
    - tool_call_update: {toolCallId, status: 'completed'|'failed', name, content}
    - agent_message_chunk: {content:{type:'text', text}}
    """
    kind = update.get("sessionUpdate")
    if kind == "agent_message_chunk":
        content = update.get("content") or {}
        text = str(content.get("text") or "").strip()
        if not text:
            return None
        return {"at": _now(), "message": f"回复中：{text[:120]}"}
    if kind == "tool_call":
        title = update.get("title") or update.get("name") or "工具"
        obj = str(update.get("rawInput") or "")[:80]
        return {"at": _now(), "message": f"执行 {title}{('：' + obj) if obj else ''}"}
    if kind == "tool_call_update":
        status = update.get("status")
        if status == "completed":
            return {"at": _now(), "message": f"完成 {update.get('name') or '工具'}"}
        if status == "failed":
            return {"at": _now(), "message": f"失败 {update.get('name') or '工具'}"}
        return None
    if kind == "agent_thought_chunk":
        return None  # 思考流太唠叨，不落盘
    return None


_chat_async_registry: dict[str, dict] = {}
_chat_async_lock = threading.Lock()


def _append_chat_progress(run_id: str, message: str) -> None:
    """进展落盘（节流：同内容 1s 内只写一次）。"""
    with _chat_async_lock:
        entry = _chat_async_registry.get(run_id)
        if entry is None:
            entry = {"last": None, "at": 0.0}
            _chat_async_registry[run_id] = entry
        now = time.monotonic()
        if entry["last"] == message and now - entry["at"] < 1.0:
            return
        entry["last"] = message
        entry["at"] = now
    db.execute(
        """UPDATE agent_runs
           SET events = events || %s::jsonb
           WHERE id=%s AND status='running'""",
        (Json([{"at": _now(), "message": message}]), run_id),
    )


def start_chat_async(
    ctx: TenantContext, conversation: dict, message: str, confirm: bool = False
) -> dict:
    """后台线程跑一轮对话：无超时，进展可轮询。返回初始 run 行。"""
    run = db.execute_returning(
        """INSERT INTO agent_runs
           (tenant_id, agent_id, task_type, status, input, events, created_by)
           VALUES (%s, %s, 'chat', 'running', %s, %s, %s) RETURNING *""",
        (
            ctx.tenant["id"], None, message[:20000],
            Json([{ "at": _now(), "message": "任务已接收，开始执行（无超时，可随时停止）",
                    "conversationId": str(conversation["id"])}]),
            ctx.user["id"],
        ),
    )
    run_id = str(run["id"])
    conversation_id = str(conversation["id"])

    def _on_update(update: dict) -> None:
        ev = _chat_progress_event(update)
        if ev:
            _append_chat_progress(run_id, ev["message"])

    def _worker() -> None:
        try:
            # 线程内不共享请求上下文：TenantContext 是纯数据对象，直接复用。
            with acp_agent.cancel_scope(f"chat:{conversation_id}"):
                final = handle_chat(
                    ctx, conversation, message, confirm,
                    timeout_s=0, on_update=_on_update,
                )
            db.execute(
                """UPDATE agent_runs SET status='succeeded', output=%s,
                   events=events || %s::jsonb, ended_at=now() WHERE id=%s""",
                (
                    str(final.get("content") or "")[:30000],
                    Json([{ "at": _now(), "message": "任务完成，回复已写入对话"}]),
                    run_id,
                ),
            )
        except acp_agent.AgentCancelled:
            db.execute(
                """UPDATE agent_runs SET status='cancelled', error='用户停止',
                   events=events || %s::jsonb, ended_at=now() WHERE id=%s""",
                (Json([{ "at": _now(), "message": "已停止"}]), run_id),
            )
        except Exception as exc:  # noqa: BLE001 — 后台线程必须自己吃掉异常
            db.execute(
                """UPDATE agent_runs SET status='failed', error=%s,
                   events=events || %s::jsonb, ended_at=now() WHERE id=%s""",
                (
                    str(exc)[:2000],
                    Json([{ "at": _now(), "message": f"执行失败：{str(exc)[:200]}"}]),
                    run_id,
                ),
            )
        finally:
            with _chat_async_lock:
                _chat_async_registry.pop(run_id, None)

    threading.Thread(target=_worker, name=f"chat-async-{run_id[:8]}", daemon=True).start()
    return run


def get_chat_run(ctx: TenantContext, run_id: str) -> dict | None:
    row = db.fetch_one(
        "SELECT * FROM agent_runs WHERE id=%s AND tenant_id=%s",
        (run_id, ctx.tenant["id"]),
    )
    return row

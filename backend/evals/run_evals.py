"""评测运行器。

设计要点：
- 隔离：整个评测跑在临时目录的独立 SQLite 上，不碰真实数据；演示资料只用内置的几份，
  不去扫真实的「学习资料」目录。
- 可对比：同一套用例在改动前后各跑一次，结果落盘成 JSON（--label 区分）。
- 计调用：统计每一轮真实消耗了多少次模型调用，用来发现“多余的那一次”。
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import os
import sys
import tempfile
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
RESULTS_DIR = BACKEND_DIR / "evals" / "results"
CALLS: list[float] = []          # 每次真实模型调用的时间戳


class _CountingBound:
    """包一层计数：每次真正调用模型（ainvoke / astream）记一次。"""

    def __init__(self, inner):
        self._inner = inner

    async def ainvoke(self, *a, **k):
        CALLS.append(time.time())
        return await self._inner.ainvoke(*a, **k)

    async def astream(self, *a, **k):
        CALLS.append(time.time())
        async for chunk in self._inner.astream(*a, **k):
            yield chunk


class CountingModel(_CountingBound):
    def bind_tools(self, tools):
        return _CountingBound(self._inner.bind_tools(tools))


# ───────────────────────── 脚手架 ─────────────────────────

class _Base:
    def __init__(self, db, user):
        self.db, self.user = db, user
        self._base_ddl = {d.id for d in self.all_ddls()}
        self._base_exam = {e.id for e in self.all_exams()}

    def all_ddls(self):
        from app.models import DDL
        return self.db.query(DDL).filter_by(user_id=self.user.id).order_by(DDL.id).all()

    def all_exams(self):
        from app.models import Exam
        return self.db.query(Exam).filter_by(user_id=self.user.id).order_by(Exam.id).all()

    def new_ddls(self):
        return [d for d in self.all_ddls() if d.id not in self._base_ddl]

    def new_exams(self):
        return [e for e in self.all_exams() if e.id not in self._base_exam]

    def find_ddl(self, sub: str):
        return next((d for d in self.new_ddls() if sub in d.title), None)

    def file_course(self, sub: str):
        from app.models import DocumentFile
        f = (self.db.query(DocumentFile).filter_by(user_id=self.user.id)
             .filter(DocumentFile.filename.contains(sub)).first())
        return (f.course.name if f.course else "未分类") if f else None

    def cleanup(self):
        for e in self.new_exams():
            self.db.delete(e)          # 级联删除每日复习任务
        for d in self.new_ddls():
            self.db.delete(d)
        self.db.commit()


async def _invoke(run_agent, db, user, message, history, session_id, events):
    """按 run_agent 实际支持的参数调用，让同一套评测能跑在新旧版本上。"""
    params = inspect.signature(run_agent).parameters
    kwargs = {}
    if "session_id" in params and session_id is not None:
        kwargs["session_id"] = session_id
    if "emit" in params:
        kwargs["emit"] = events.append
    return await run_agent(db, user, message, list(history or []), **kwargs)


class MechHarness(_Base):
    """机制测试脚手架：每个测试一个全新用户，用假模型驱动真实 agent 图。"""

    def __init__(self, db, user, graph_mod, run_agent, build_tools):
        super().__init__(db, user)
        self.graph_mod, self.run_agent_fn, self.build_tools_fn = graph_mod, run_agent, build_tools
        self.runtime = {"user_text": ""}
        self._tools = None

    async def run(self, message, script=None, session_id=None, model=None, history=None):
        from .mechanics import ScriptedModel
        scripted = model or ScriptedModel(script or [])
        events: list = []
        orig = self.graph_mod.get_chat_model
        self.graph_mod.get_chat_model = lambda *a, **k: scripted
        try:
            out = await _invoke(self.graph_mod.run_agent, self.db, self.user, message, history, session_id, events)
        finally:
            self.graph_mod.get_chat_model = orig
        return out, scripted, events

    async def run_rule(self, message, history=None, session_id=None):
        """规则模式：临时清掉系统 Key，让图走「没配模型」的那条路（零模型调用）。"""
        from app.config import settings
        saved = settings.llm_api_key
        settings.llm_api_key = ""
        events: list = []
        try:
            out = await _invoke(self.graph_mod.run_agent, self.db, self.user, message, history, session_id, events)
        finally:
            settings.llm_api_key = saved
        return out, None, events

    def tools(self):
        if self._tools is None:
            if "runtime" in inspect.signature(self.build_tools_fn).parameters:
                self._tools = self.build_tools_fn(self.db, self.user, runtime=self.runtime)
            else:
                self._tools = self.build_tools_fn(self.db, self.user)
        return self._tools

    def tool(self, name):
        return next((t for t in self.tools() if t.name == name), None)

    def seed_ddl(self, title, days):
        from datetime import datetime, timedelta
        from app.models import DDL
        due = (datetime.now() + timedelta(days=days)).replace(hour=23, minute=59, second=0, microsecond=0)
        self.db.add(DDL(user_id=self.user.id, title=title, detail="评测预置", due_at=due,
                        priority="medium", source="manual"))
        self.db.commit()

    def seed_course(self, name):
        from app.models import Course
        if not self.db.query(Course).filter_by(user_id=self.user.id, name=name).first():
            self.db.add(Course(user_id=self.user.id, name=name))
            self.db.commit()

    def file_count(self):
        from app.models import DocumentFile
        return self.db.query(DocumentFile).filter_by(user_id=self.user.id).count()

    @property
    def data_dir(self):
        from app.config import settings
        return settings.data_dir


class EvalContext(_Base):
    """行为评测上下文：检查器通过它读取数据库状态。"""

    def __init__(self, db, user, mode):
        super().__init__(db, user)
        self.mode = mode


# ───────────────────────── 机制测试 ─────────────────────────

async def run_mechanics(db, settings, flt):
    import app.agent.graph as graph_mod
    from app.agent.tool_defs import build_tools
    from app.security import hash_password
    from app.services.llm import llm
    from app.models import User
    from . import mechanics as M

    async def _none(*a, **k):
        return None

    saved = (settings.llm_api_key, graph_mod.get_chat_model)
    # 让图走 LLM 分支，但真实调用全部拦掉：模型由脚本提供，handler 里的补充调用返回 None
    settings.llm_api_key = "sk-eval-scripted"
    llm.chat, llm.chat_json = _none, _none
    results = []
    try:
        for i, (tid, name, fn) in enumerate(M.TESTS):
            if flt and flt not in tid:
                continue
            user = User(username=f"evalm_{int(time.time() * 1000)}_{i}", password_hash=hash_password("evalpass123"),
                        nickname="机制评测")
            db.add(user)
            db.commit()
            H = MechHarness(db, user, graph_mod, graph_mod.run_agent, build_tools)
            calls0, t0 = len(CALLS), time.time()
            try:
                reason = await fn(H)
            except Exception as exc:  # noqa: BLE001
                reason = f"异常 {type(exc).__name__}: {str(exc)[:200]}"
            leaked = len(CALLS) - calls0
            if leaked:
                reason = (reason + "；" if reason else "") + f"发生了 {leaked} 次真实 API 调用"
            results.append(dict(id=tid, name=name, mode="mechanics", ok=reason is None,
                                secs=round(time.time() - t0, 2), calls=leaked, reason=reason or ""))
    finally:
        settings.llm_api_key, graph_mod.get_chat_model = saved
        del llm.chat
        del llm.chat_json
    return results


# ───────────────────────── 行为评测 ─────────────────────────

async def run_behavior(db, settings, mode, real_key, flt, pause, verbose=False):
    import app.agent.graph as graph_mod
    run_agent = graph_mod.run_agent
    from app.models import User
    from . import cases

    if mode == "llm" and not real_key:
        print("  （未配置 LLM_API_KEY，跳过 LLM 模式）")
        return []
    settings.llm_api_key = real_key if mode == "llm" else ""
    user = db.query(User).filter_by(username="demo1").first()
    db.rollback()
    results = []
    orig_get = graph_mod.get_chat_model
    if mode == "llm":
        graph_mod.get_chat_model = lambda *a, **k: CountingModel(orig_get(*a, **k))
    try:
        results = await _behavior_loop(graph_mod, cases, db, user, mode, flt, pause, verbose)
    finally:
        settings.llm_api_key = ""
        graph_mod.get_chat_model = orig_get
    return results


async def _behavior_loop(graph_mod, cases, db, user, mode, flt, pause, verbose):
    run_agent = graph_mod.run_agent
    results = []
    from app.models import User
    for n, case in enumerate(cases.build_cases()):
        if mode not in case.modes:
            continue
        if flt and flt not in case.id:
            continue
        actor = user if case.user == "demo1" else db.query(User).filter_by(username=case.user).first()
        if actor is None:
            results.append(dict(id=case.id, name=case.name, kind=case.kind, mode=mode, ok=False, turns=0,
                                secs=0, calls=0, reason=f"账号 {case.user} 不存在"))
            continue
        if case.setup:
            case.setup(db, actor)
        ctx = EvalContext(db, actor, mode)          # 先预置数据、再记基线：预置的任务不算「新建」
        history, sid = [], 900000 + n
        reasons, turns, tot_calls, tot_secs = [], 0, 0, 0.0
        for turn in case.turns:
            calls0, t0, events = len(CALLS), time.time(), []
            out = {}
            try:
                out = await _invoke(run_agent, db, actor, turn.say, history, sid, events)
                turns += 1
            except Exception as exc:  # noqa: BLE001
                reasons.append(f"「{turn.say[:16]}」异常 {type(exc).__name__}: {str(exc)[:160]}")
                break
            out = dict(out)
            out["calls"] = len(CALLS) - calls0
            out["secs"] = round(time.time() - t0, 2)
            tot_calls += out["calls"]
            tot_secs += out["secs"]
            history += [{"role": "user", "content": turn.say}, {"role": "assistant", "content": out["reply"]}]
            if verbose:
                print(f"    「{turn.say}」[{out.get('intent', '')}] {out['secs']:.1f}s {out['calls']} 次 → "
                      f"{out['reply'][:90].replace(chr(10), ' ')!r}")
            for chk in turn.checks:
                try:
                    why = chk(out, ctx)
                except Exception as exc:  # noqa: BLE001
                    why = f"检查器异常 {type(exc).__name__}: {exc}"
                if why:
                    reasons.append(f"「{turn.say[:16]}」{why}")
        ctx.cleanup()
        if case.teardown:
            try:
                case.teardown(db, actor)
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                reasons.append(f"清理预置数据失败 {type(exc).__name__}: {exc}")
        results.append(dict(id=case.id, name=case.name, kind=case.kind, user=case.user, mode=mode, ok=not reasons,
                            turns=turns, secs=round(tot_secs, 2), calls=tot_calls, reason="；".join(reasons)))
        if mode == "llm":
            await asyncio.sleep(pause)
    db.rollback()
    return results


# ───────────────────────── 入口 ─────────────────────────

def _print(results):
    for r in results:
        mark = "✓" if r["ok"] else "✗"
        extra = f"  {r['secs']:.1f}s" if r.get("secs") else ""
        calls = f"  {r['calls']} 次调用" if r.get("mode") == "llm" else ""
        print(f"  {mark} {r['id']:<44s} {r['name']}{extra}{calls}")
        if not r["ok"]:
            print(f"      └ {r['reason']}")


async def _run(args, tmp):
    import logging

    import httpx
    from app.config import settings
    from app.database import SessionLocal, init_db
    from app.services.seed import seed_if_empty
    import app.services.seed as seed_mod

    for name in ("zhinan", "httpx", "httpx2", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)   # 被测代码故意制造的故障会打日志，评测里不需要

    orig_send = httpx.AsyncClient.send

    async def counting_send(self, request, *a, **kw):
        if "chat/completions" in str(request.url):
            CALLS.append(time.time())
        return await orig_send(self, request, *a, **kw)

    httpx.AsyncClient.send = counting_send

    settings.ensure_dirs()
    init_db()
    seed_mod._find_materials_dir = lambda: None      # 评测不扫真实课程资料
    real_key = settings.llm_api_key
    settings.llm_api_key = ""                         # 种子数据用规则打标签，既快又不耗额度
    db = SessionLocal()
    await seed_if_empty(db, settings.data_dir)

    want = args.mode
    results = []
    try:
        if want in ("all", "mechanics"):
            print("\n════ 机制测试（确定性，零 API）════")
            res = await run_mechanics(db, settings, args.filter)
            _print(res)
            print(f"  通过 {sum(r['ok'] for r in res)}/{len(res)}")
            results += res
        for mode in ("rule", "llm"):
            if want not in ("all", mode):
                continue
            print(f"\n════ 行为评测 · {'规则降级模式' if mode == 'rule' else 'LLM 模式'} ════")
            res = await run_behavior(db, settings, mode, real_key, args.filter, args.pause, args.verbose)
            if not res:
                continue
            _print(res)
            ok = sum(r["ok"] for r in res)
            turns = sum(r["turns"] for r in res) or 1
            calls = sum(r["calls"] for r in res)
            secs = sum(r["secs"] for r in res)
            tail = f"   平均 {calls / turns:.1f} 次调用/轮，{secs / turns:.1f} 秒/轮" if mode == "llm" else ""
            kinds = "，".join(f"{label} {sum(r['ok'] for r in res if r.get('kind') == k)}/{sum(1 for r in res if r.get('kind') == k)}"
                              for k, label in (("normal", "正常"), ("abnormal", "异常"), ("boundary", "边界")))
            print(f"  通过 {ok}/{len(res)}（{kinds}）{tail}")
            results += res
    finally:
        settings.llm_api_key = real_key
        db.close()
        try:
            from app.agent.checkpoint import close_checkpointer
        except ImportError:
            pass                          # 被测版本没有 checkpoint 模块
        else:
            await close_checkpointer()    # 不关的话后台线程会让评测进程无法退出

    total = len(results)
    passed = sum(r["ok"] for r in results)
    print(f"\n合计：{passed}/{total} 通过" + ("" if passed == total else f"，{total - passed} 项未通过"))

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    tag = args.label or time.strftime("%Y%m%d-%H%M%S")
    out = RESULTS_DIR / f"{tag}.json"
    out.write_text(json.dumps({
        "label": tag, "mode": args.mode, "model": os.environ.get("EVAL_MODEL_LABEL", ""),
        "passed": passed, "total": total, "results": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果已写入 evals/results/{tag}.json")
    return passed == total


def main():
    ap = argparse.ArgumentParser(description="知南·Echo 智能体评测")
    ap.add_argument("--mode", default="all", choices=["all", "mechanics", "rule", "llm"])
    ap.add_argument("--filter", default="", help="只跑 id 含该子串的用例")
    ap.add_argument("--label", default="", help="结果文件名标签，例如 baseline / after")
    ap.add_argument("--pause", type=float, default=0.5, help="LLM 用例之间的间隔秒数")
    ap.add_argument("--verbose", action="store_true", help="打印每轮的回复片段，便于定位问题")
    args = ap.parse_args()

    tmp = tempfile.mkdtemp(prefix="echo-eval-")
    os.environ["DATABASE_URL"] = f"sqlite:///{tmp}/eval.db"
    os.environ["DATA_DIR"] = tmp
    os.environ["ZHINAN_MATERIALS_DIR"] = str(Path(tmp) / "no_materials")
    sys.path.insert(0, str(BACKEND_DIR))
    os.chdir(BACKEND_DIR)                            # Settings 从 backend/.env 读取配置
    ok = asyncio.run(_run(args, Path(tmp)))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

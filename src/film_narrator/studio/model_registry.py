# -*- coding: utf-8 -*-
"""模型登记层：[[models]] 清单与各能力块生效模型的唯一读写通道。

只有一份存储
    ~/.film-narrator/config.toml —— 可选模型清单是全局的 [[models]]（一处添加，
    角色表／解说稿／画面匹配都能选），每个能力块只留一个 model 表示本环节当前
    生效的模型，密钥在 [providers.*]。不另存 <task>.json 档案再往回镜像：同一件
    事有两个可写的地方，改一处另一处必然滞后，早晚对不上。旧档案与旧写法首次
    读取时迁移进 config（_migrate）。

读取只有一个解析器
    target(task) -> (model, base, key)
    pool()/active()/listing() 都是它的派生视图。界面与生成执行必须走同一个入口，
    否则会出现"界面显示一个模型、实际调用另一个"。

写入只有两个入口，且都在同一把把锁内串行
    select(task, model)      切换某环节的生效模型；不在清单里则先按厂商登记
    declare(provider, names) 设置页提交某厂商的模型清单（含删除）
"""

import functools
import os
import threading

from film_narrator.core import config as _cfg

TEXT_TASKS = _cfg.TEXT_TASKS
MAX_MODELS = 60          # 清单上限：设置页按厂商添加，正常用不到这个量级

# 创作台是多线程 HTTP 服务，config 是「读-改-写」，不串行化会丢更新。
_LOCK = threading.RLock()

# 用户把能力块删干净过、又没建清单时的兜底种子：只挑当前拿得到密钥的厂商。
DEFAULT_POOL = [
    ("dashscope", "qwen-plus"), ("dashscope", "qwen3.7-flash"),
    ("dashscope", "kimi-k3.1-pro"), ("dashscope", "deepseek-v4.1-flash"),
    ("dashscope", "qwen3.8-max"), ("dashscope", "qwen4-max"),
    ("ark", "doubao-seed-2.1-pro"), ("ark", "doubao-seed-2.1-lite"),
]
DEFAULT_ACTIVE = {"cast": "qwen-plus", "narration": "kimi-k3.1-pro", "match": "qwen-plus"}


def _locked(fn):
    """公开入口统一串行化：config 读-改-写，并发下会互相覆盖。"""
    @functools.wraps(fn)
    def inner(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)
    return inner


def _pid(model, base):
    """档案 id：模型名 + 端点唯一确定，与设置页/前端沿用同一算法。"""
    import hashlib
    return hashlib.sha1(f"{model}\n{base}".encode()).hexdigest()[:8]


def _key_for_base(base):
    """按端点取密钥，统一走 core.secrets：先环境变量，再 config [providers]。"""
    try:
        from film_narrator.core import secrets as _sec
        return _sec.key_for_base(base)
    except Exception:
        return ""


def provider_of_base(base):
    """按端点反查已登记的厂商名。"""
    want = (base or "").strip().rstrip("/")
    if not want:
        return ""
    for name, p in _cfg.providers().items():
        if (p.get("base_url") or "").rstrip("/") == want:
            return name
    return ""


def _provider_base(name):
    return (_cfg.providers().get(name) or {}).get("base_url") or ""


def _inline_keys() -> dict:
    """{(model, base): 行内 api_key}——自定义端点的密钥只写在清单行里。

    整段重写清单时要把它带过去，否则用户保存一次就把密钥洗掉了。
    """
    out = {}
    for spec in (_cfg.load().get("models") or []):
        if not isinstance(spec, dict):
            continue
        model = str(spec.get("model") or "").strip()
        key = str(spec.get("api_key") or "")
        base = str(spec.get("base_url") or "").strip().rstrip("/")
        if model and key and base:
            out[(model, base)] = key
    return out


# ── 读 ────────────────────────────────────────────────────────────────
@_locked
def pool():
    """可选模型清单 [{id, label, model, base, key, provider, ready}]。

    清单为空且用户从没配过时，按内置种子生成并落盘，让"初始默认选中"成为配置里
    看得见、也改得掉的事实；用户显式清空过就不再回填。
    """
    _migrate()
    rows = _rows()
    # 没有 config.toml（首次运行/CLI 单独探测）时不写盘也不报错：读侧一律"未配置"
    if not rows and _cfg.exists() and not _ever_configured():
        if _seed_defaults():
            rows = _rows()
    return rows


def _rows():
    """config 里的清单条目 + 端点/密钥解析。同名只认第一条（生效项按模型名定位）。"""
    inline = _inline_keys()
    specs = list(_cfg.model_pool()) + [
        row for task in TEXT_TASKS for row in _cfg._legacy_rows(task)]
    out, seen = [], set()
    for spec in specs:
        model = str(spec.get("model") or "")
        base = (spec.get("base") or "").rstrip("/")
        if not model or not base or model in seen:
            continue                      # 生效项按模型名定位，同名多条会互相遮蔽
        seen.add(model)
        key = spec.get("key") or inline.get((model, base), "") or _key_for_base(base)
        out.append({"id": _pid(model, base), "label": spec.get("label") or model,
                    "model": model, "base": base, "key": key,
                    "provider": spec.get("provider") or provider_of_base(base),
                    "ready": bool(key)})
    return out


def _ever_configured():
    """用户是否碰过模型配置（写过清单或写过任一能力块）。"""
    if _cfg.load().get("models"):
        return True
    return any(_cfg.stated(task) is not False for task in TEXT_TASKS)


@_locked
def listing(task=""):
    """可选模型名；传 task 时只列该环节真能跑的（拿到密钥的）。"""
    rows = pool()
    return [r["model"] for r in rows if r["ready"]] if task else [r["model"] for r in rows]


def options(task=""):
    """给界面用的清单（不含密钥）。"""
    return [{"id": r["id"], "label": r["label"], "model": r["model"], "base": r["base"],
             "provider": r["provider"], "ready": r["ready"]} for r in pool()]


def find(model):
    """按档案 id / 模型名 / 显示名定位清单条目。"""
    name = (model or "").strip()
    return next((r for r in pool() if name in (r["id"], r["model"], r["label"])), None)


@_locked
def target(task, prefer=""):
    """某环节实际会调用的 (model, base, key)——界面与生成共用的唯一解析入口。

    严格按块里写的 model 解析：写了个清单里没有的名字就返回空端点，由调用方报错，
    绝不悄悄换成清单首项——那会让界面显示的模型和真正调用的模型不是一回事。
    prefer 用于项目级覆盖（剪辑台的 matching_model.json）：命中清单用它，命中不到
    原样返回模型名、端点留空，同样由调用方报错，不按名字猜端点。
    """
    if task not in TEXT_TASKS:
        raise ValueError("未知任务: %s" % task)
    rows = pool()
    want = (prefer or "").strip()
    if want:
        hit = find(want)
        if hit is None:
            return want, "", ""
    else:
        name = _cfg.block_model(task)
        hit = next((r for r in rows if r["model"] == name), None) if name else None
    if hit is None:
        return "", "", ""
    return hit["model"], hit["base"], hit["key"]


@_locked
def active(task):
    """某环节当前生效的模型名（target 的派生视图）。"""
    return target(task)[0]


def current_id(task):
    """某环节生效模型的档案 id；未选择返回空串。"""
    name = active(task)
    return next((r["id"] for r in pool() if r["model"] == name), "")


def corrupt():
    """配置文件存在但解析不了——诊断时要能和"没配置"区分开。"""
    return bool(_cfg.error())


# ── 写 ────────────────────────────────────────────────────────────────
def _spec(row):
    """清单条目 -> config 里的写法：厂商反查得出来就只写 provider，不重复端点。"""
    out = {"provider": row.get("provider") or provider_of_base(row.get("base") or ""),
           "model": row["model"]}
    if row.get("label") and row["label"] != row["model"]:
        out["label"] = row["label"]
    if not out["provider"]:
        out["base_url"] = (row.get("base") or "").rstrip("/")
        if row.get("key"):
            out["api_key"] = row["key"]      # 自定义端点：密钥只能写在这一行
    return out


def _write_pool(rows, touch=()):
    """落盘清单（[[models]]）与受影响的环节块（生效 model + 旧写法残留键）。"""
    _cfg.edit_pool([_spec(r) for r in rows])
    for task, name in touch:
        _cfg.edit_task_fields(task, {"model": name or ""},
                              drop_keys=("provider", "base_url", "api_key", "alternatives"))


def _seed_defaults():
    """首次使用：把当前有密钥可用的内置模型写进清单，并给出各环节的默认生效项。"""
    rows = []
    for pname, model in DEFAULT_POOL:
        base = _provider_base(pname)
        if base and _key_for_base(base):
            rows.append({"model": model, "base": base, "label": model, "provider": pname,
                         "key": _key_for_base(base)})
    if not rows:
        return False
    names = {r["model"] for r in rows}
    touch = [(task, DEFAULT_ACTIVE.get(task) if DEFAULT_ACTIVE.get(task) in names
              else rows[0]["model"]) for task in TEXT_TASKS]
    _write_pool(rows, touch)
    return True


@_locked
def select(task, model, provider=""):
    """把某环节的生效模型切到 model；清单里没有则先按厂商登记进去。

    model 可以是档案 id、模型名或显示名——工序页传名字，设置页传 id。
    成功返回 {"ok": True, ...}；失败抛 ValueError，由调用方转成界面文案。
    """
    if task not in TEXT_TASKS:
        raise ValueError("未知任务: %s" % task)
    name = (model or "").strip()
    if not name:
        raise ValueError("模型名不能为空")
    rows = pool()
    hit = next((r for r in rows if name in (r["id"], r["model"], r["label"])), None)
    created = False
    if hit is None:
        base = _provider_base(provider) if provider else _declared_base(name)
        key = _key_for_base(base) if base else ""
        if not base or not key:
            raise ValueError("模型 %s 未登记，请先在「设置 · 大模型设置」为对应厂商填好 API Key" % name)
        if len(rows) >= MAX_MODELS:
            raise ValueError("可选模型最多 %d 个" % MAX_MODELS)
        hit = {"id": _pid(name, base), "label": name, "model": name, "base": base,
               "key": key, "provider": provider_of_base(base), "ready": True}
        rows = rows + [hit]
        created = True
    _write_pool(rows, [(task, hit["model"])])
    return {"ok": True, "task": task, "model": hit["model"], "id": hit["id"],
            "created": created}


def _reselect(task, rows, fresh):
    """清单变了之后该环节用哪个模型。

    原来选的还能用（在清单里且拿得到密钥）就保留——重新保存某厂商的模型清单
    不该顺手重置用户已经选好的环节；原选择被删掉了才回落到本次提交清单的首项，
    首项也没有可用密钥就退到清单里任何一个可用的；全都没有就是未选择，
    界面会显示未选择，生成入口同时拦住。
    """
    ready = {r["model"] for r in rows if r.get("key")}
    cur = _cfg.block_model(task)
    if cur in ready:
        return cur
    for name in list(fresh) + [r["model"] for r in rows]:
        if name in ready:
            return name
    return ""


def _declared_base(model):
    """该模型是否已在清单里登记过（同名同端点复用，不重复添加）。

    只认显式登记，不按名字猜端点：否则任意拼错的模型名都能进清单，
    「未知模型一律拒绝」的契约就形同虚设。
    """
    hit = next((r for r in _rows() if r["model"] == model), None)
    return (hit or {}).get("base") or ""


@_locked
def declare(provider, names):
    """设置页提交某厂商的模型清单：整条清单换掉，其余厂商不动。

    这是「设置页改模型」的唯一入口，调用方不得自己改 config。清单变了但不顺手
    重置各环节已选好的模型：原生效项还在清单里且还能用就保留，被删掉了才落到
    本次清单里第一个还能用的模型；一个都没有才是未选择——界面显示未选择，
    生成入口同时拦住，这才符合"界面显示什么就是什么"。
    """
    picked = []
    for x in (names or []):
        nm = str(x).strip()
        if nm and nm not in picked:
            picked.append(nm)
    base = (_provider_base(provider) or "").rstrip("/")
    old = pool()
    mine = [r["model"] for r in old if base and r["provider"] == provider]
    others = [r for r in old if not base or r["provider"] != provider]
    outside = {r["model"] for r in others}            # 别家厂商已登记的模型名
    merged = list(others)
    for nm in picked:
        if nm in outside:
            continue    # 同名条目已归属别的厂商：不重复登记，也不跨厂商顶掉它
        if len(merged) >= MAX_MODELS:
            break
        merged.append({"model": nm, "base": base, "label": nm, "provider": provider,
                       "key": _key_for_base(base)})
    touch = [(task, _reselect(task, merged, picked)) for task in TEXT_TASKS]
    _write_pool(merged, touch)
    return {"ok": True, "provider": provider, "models": picked,
            "added": len([m for m in picked if m not in mine and m not in outside]),
            "removed": [m for m in mine if m not in set(picked)],
            "cleared": [task for task, name in touch if not name]}


@_locked
def remove(task, model):
    """从清单里删掉一个模型；它是某环节的生效项时该环节回到未选择。"""
    rows = pool()
    hit = next((r for r in rows if model in (r["id"], r["model"])), None)
    if hit is None:
        raise ValueError("模型 %s 不在清单里" % model)
    rest = [r for r in rows if r is not hit]
    touch = [(task_, active(task_) if active(task_) != hit["model"] else "")
             for task_ in TEXT_TASKS]
    _write_pool(rest, touch)
    return {"ok": True, "removed": hit["model"], "cleared": [t for t, n in touch if not n]}


def sync_all():
    """启动/自检：把旧档案与旧写法收进 config，返回各环节的生效模型。"""
    rows = pool()
    out = {}
    for task in TEXT_TASKS:
        try:
            out[task] = {"active": active(task), "models": [r["model"] for r in rows]}
        except Exception as exc:
            out[task] = {"err": str(exc)[:120]}
    return out


def public():
    """给界面/CLI 的模型状态（不含密钥）。plot 仍是生成参数档案。"""
    from film_narrator.studio import model_settings as _ms

    out = {"plot": _ms.read("plot")}
    profiles = [{"id": r["id"], "label": r["label"], "model": r["model"], "base": r["base"]}
                for r in pool()]
    for task in TEXT_TASKS:
        out[task] = {"active": current_id(task), "profiles": profiles}
    return out


# ── 旧配置迁移 ────────────────────────────────────────────────────────
def _migrate():
    """把旧版 <task>.json 档案与块内 provider/alternatives 收进 [[models]]。

    只在清单还没建立时做一次；档案文件迁移后改名留档，避免同一件事重新出现两个
    可写的来源。块里与模型无关的调优键（match 的 batch_cap 等）原样保留。
    """
    from film_narrator.studio import model_settings as _ms

    if _cfg.load().get("models"):
        return False
    rows, order, declared = [], [], {}
    for task in TEXT_TASKS:
        declared[task] = _cfg.block_model(task)
        try:
            legacy_json = _ms.legacy_rows(task) if _ms.path(task).is_file() else []
        except Exception:
            legacy_json = []
        for row in list(legacy_json) + list(_cfg._legacy_rows(task)):
            model = str(row.get("model") or "").strip()
            base = (row.get("base") or "").rstrip("/")
            if not model or not base or model in order:
                continue
            order.append(model)
            rows.append({"model": model, "base": base, "label": row.get("label") or model,
                         "provider": row.get("provider") or provider_of_base(base),
                         "key": row.get("key") or ""})
    if not rows:
        return False
    touch = []
    for task in TEXT_TASKS:
        try:
            legacy_name = _ms.legacy_active(task) if _ms.path(task).is_file() else ""
        except Exception:
            legacy_name = ""
        name = next((x for x in (legacy_name, declared.get(task, "")) if x in order), "")
        touch.append((task, name))
    _write_pool(rows, touch)
    for task in TEXT_TASKS:
        try:
            fp = _ms.path(task)
            if fp.is_file():
                os.replace(fp, fp.with_name(fp.name + ".migrated"))
        except OSError:
            pass
    return True


def adopt(task):
    """兼容旧调用名：清单只有一份，无需再"采纳"。"""
    return {"ok": True, "task": task, "added": 0}


def mirror(task):
    """兼容旧调用名：只有一份存储，不存在回写。"""
    return {"ok": True, "task": task}

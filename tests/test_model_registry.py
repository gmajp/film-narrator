"""模型登记层：config.toml 是唯一存储时的读写契约。

覆盖
    首次使用生成的默认清单可见、可改
    生效模型严格按块里的 model 解析（不做运行时替换）
    设置页提交某厂商清单：只换该厂商，别家不动，已选的可保留
    旧档案 / 旧写法一次性迁移，迁移后不再有两份真相
    密钥只在 [providers.*]，自定义端点才在清单行里带 api_key
"""

import json

import pytest

from film_narrator.core import config as cfg
from film_narrator.studio import model_registry as reg
from film_narrator.studio import model_settings as ms

DASH = "https://dashscope.aliyuncs.com/compatible-mode/v1"
ARK = "https://ark.cn-beijing.volces.com/api/v3"
MOON = "https://api.moonshot.cn/v1"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """config 与旧档案都落在 tmp_path，不碰真实用户目录。"""
    home = tmp_path / ".film-narrator"
    home.mkdir()
    monkeypatch.setattr(ms, "HOME", home)
    monkeypatch.setattr(cfg, "CONFIG_PATH", home / "config.toml")
    cfg._cache.update(sig=None, data={}, error="")
    return home


def _write_cfg(home, text):
    (home / "config.toml").write_text(text, encoding="utf-8")
    cfg._cache.update(sig=None, data={}, error="")


def _pool_text(home):
    return (home / "config.toml").read_text(encoding="utf-8")


def _seed_pool(home, rows, active="cast"):
    """等价于设置页已经提交过清单：[[models]] + 各环节的生效模型。"""
    body = ['[providers.dashscope]', 'api_key = "sk-dummy"', '']
    for row in rows:
        body.append(cfg.POOL_HEADER)
        prov = row.get("provider") or "dashscope"
        body.append(f"provider = \"{prov}\"")
        body.append(f'model = "{row["model"]}"')
        if row.get("base_url"):
            body.append(f'base_url = "{row["base_url"]}"')
        if row.get("api_key"):
            body.append(f'api_key = "{row["api_key"]}"')
        body.append('')
    for task in reg.TEXT_TASKS:
        body.append(f"[{task}]")
        on = rows[0]["model"] if task == active else ""
        body.append(f'model = "{on}"')
        body.append('')
    _write_cfg(home, "\n".join(body))


def test_pool_is_readable_without_any_legacy_file(env):
    """清单只认 [[models]]：跨厂商模型同在一处，块里只留生效项。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-d"\n'
                    '[providers.moonshot]\napi_key = "sk-k"\n'
                    f'base_url = "{MOON}"\n'
                    f'{cfg.POOL_HEADER}\nprovider = "dashscope"\nmodel = "qwen-plus"\n'
                    f'{cfg.POOL_HEADER}\nprovider = "moonshot"\nmodel = "kimi-k3.1-pro"\n'
                    '[narration]\nmodel = "kimi-k3.1-pro"\n')
    rows = reg.pool()
    assert [r["model"] for r in rows] == ["qwen-plus", "kimi-k3.1-pro"]
    assert reg.target("narration") == ("kimi-k3.1-pro", MOON, "sk-k")


def test_select_writes_only_the_active_model(env):
    _seed_pool(env, [{"model": "a"}, {"model": "b"}])
    out = reg.select("cast", "b")
    assert out["ok"] and out["created"] is False
    assert reg.active("cast") == "b"
    assert 'model = "b"' in _pool_text(env)
    assert _pool_text(env).count(cfg.POOL_HEADER) == 2       # 切换不复制清单条目


def test_select_accepts_id_and_label(env):
    _seed_pool(env, [{"model": "a"}, {"model": "b"}])
    hit = next(r for r in reg.pool() if r["model"] == "b")
    assert reg.select("cast", hit["id"])["model"] == "b"
    reg.select("cast", "a")
    assert reg.current_id("cast") == next(
        r["id"] for r in reg.pool() if r["model"] == "a")


def test_select_label_survives_rewrite(env):
    """显示名要能存住：整段重写清单时不能把 label 洗掉。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-d"\n'
                    f'{cfg.POOL_HEADER}\nprovider = "dashscope"\nmodel = "a"\nlabel = "甲"\n')
    reg.select("cast", "a")
    assert "label = " in _pool_text(env)
    assert next(r for r in reg.pool() if r["model"] == "a")["label"] == "甲"


def test_unknown_model_is_rejected_not_invented(env):
    """没登记过的模型名一律拒绝：否则拼错的名字也会进清单并被真的调用。"""
    _seed_pool(env, [{"model": "a"}])
    with pytest.raises(ValueError, match="未登记"):
        reg.select("narration", "typo-model")
    assert "typo-model" not in _pool_text(env)


def test_declare_replaces_only_that_vendor(env):
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-d"\n'
                    '[providers.ark]\napi_key = "ark-d"\n'
                    'base_url = "https://ark.cn-beijing.volces.com/api/v3"\n'
                    f'{cfg.POOL_HEADER}\nprovider = "dashscope"\nmodel = "qwen-plus"\n'
                    f'{cfg.POOL_HEADER}\nprovider = "ark"\nmodel = "doubao-seed-2.1-pro"\n')
    out = reg.declare("dashscope", ["qwen-plus", "qwen-max"])
    assert out["ok"] and out["added"] == 1
    models = [r["model"] for r in reg.pool()]
    assert "qwen-max" in models and "doubao-seed-2.1-pro" in models


def test_declare_keeps_a_selection_that_is_still_available(env):
    """重新保存某厂商的模型清单不该重置环节已选的模型。"""
    _seed_pool(env, [{"model": "a"}, {"model": "b"}], active="cast")
    reg.select("cast", "b")
    reg.declare("dashscope", ["b", "c"])
    assert reg.active("cast") == "b"


def test_declare_falls_back_when_the_selection_is_removed(env):
    """生效模型被删掉 → 落到该厂商清单里剩下的第一个，界面显示的就是它；
    清单彻底空了才是未选择。"""
    _seed_pool(env, [{"model": "a"}, {"model": "b"}], active="cast")
    reg.select("cast", "b")
    out = reg.declare("dashscope", ["a"])
    assert out["removed"] == ["b"]
    assert reg.active("cast") == "a" == reg.target("cast")[0]
    assert "b" not in [r["model"] for r in reg.pool()]     # 界面不能再显示被删的模型
    reg.declare("dashscope", [])
    assert reg.target("cast") == ("", "", "")               # 清单空了＝未选择，生成入口拦住


def test_declare_with_empty_list_removes_the_vendor(env):
    _seed_pool(env, [{"model": "a"}, {"model": "b"}])
    reg.declare("dashscope", [])
    assert reg.pool() == []
    assert reg.target("cast") == ("", "", "")


def test_declare_repeated_save_is_stable(env):
    _seed_pool(env, [{"model": "a"}, {"model": "b"}])
    first = _pool_text(env)
    reg.declare("dashscope", ["a", "b"])
    reg.declare("dashscope", ["a", "b"])
    assert [r["model"] for r in reg.pool()] == ["a", "b"]
    assert _pool_text(env).count(cfg.POOL_HEADER) == first.count(cfg.POOL_HEADER)


def test_provider_registered_endpoints_do_not_duplicate_keys(env):
    """密钥只在 [providers.*]：清单行里不再抄一份。"""
    _seed_pool(env, [{"model": "a"}])
    pool_part = _pool_text(env).split(cfg.POOL_HEADER)[1]
    assert "sk-dummy" not in pool_part        # 清单行不抄密钥，只在 [providers.*] 一份


def test_custom_endpoint_keeps_its_own_key(env):
    """端点没登记在 [providers] 时，密钥只能写在清单行里，且要能存住。"""
    _write_cfg(env, f'{cfg.POOL_HEADER}\nmodel = "x"\nbase_url = "http://127.0.0.1:1/v1"\n'
                    'api_key = "sk-own"\n[cast]\nmodel = "x"\n')
    _pool_text(env)
    row = next(r for r in reg.pool() if r["model"] == "x")
    assert row["key"] == "sk-own" and row["ready"] is True
    reg.select("cast", "x")
    assert "sk-own" in _pool_text(env)          # 重写清单时密钥没被洗掉


def test_env_only_key_is_usable_everywhere(env, monkeypatch):
    """只给环境变量密钥（没写进 config）也要能解析出端点与密钥。"""
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-env")
    _write_cfg(env, f'{cfg.POOL_HEADER}\nprovider = "dashscope"\nmodel = "qwen-plus"\n'
                    '[cast]\nmodel = "qwen-plus"\n')
    assert reg.target("cast") == ("qwen-plus", DASH, "sk-env")
    assert next(r for r in reg.pool() if r["model"] == "qwen-plus")["ready"] is True


def test_fresh_install_seeds_a_visible_default(env, monkeypatch):
    """装了但没建过清单：首次读取按默认表落盘，界面显示的就是要调用的。"""
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-env")
    _write_cfg(env, "[providers.dashscope]\n")
    assert reg.active("cast") == "qwen-plus"
    assert "qwen-plus" in [r["model"] for r in reg.pool()]
    assert cfg.POOL_HEADER in _pool_text(env)      # 落盘了，不是调用时刻临时编的


def test_no_key_means_no_models_and_no_silent_default(env, monkeypatch):
    """一个 key 都没有：清单为空、生成入口拦住，不能显示一个跑不了的模型。"""
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("QWEN_API_KEY", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    _write_cfg(env, "[providers.dashscope]\napi_key = \"\"\n")
    assert reg.pool() == []
    assert reg.target("cast") == ("", "", "")


def test_cleared_pool_does_not_regrow(env):
    """用户删空过就不该自己长回来。"""
    _seed_pool(env, [{"model": "a"}])
    reg.declare("dashscope", [])
    assert reg.pool() == []
    assert reg.pool() == []


def test_legacy_block_form_migrates_into_pool(env):
    """旧写法 provider/model/alternatives：读得到，写一次就换成新形式。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-d"\n'
                    '[narration]\nprovider = "dashscope"\nmodel = "old"\n'
                    'alternatives = ["old", "extra"]\n')
    assert sorted(r["model"] for r in reg.pool()) == ["extra", "old"]
    reg.select("narration", "extra")
    text = _pool_text(env)
    assert cfg.POOL_HEADER in text and "alternatives" not in text
    assert cfg.task_models("narration")["active"] == "extra"


def test_legacy_json_profiles_migrate_once(env):
    """旧 <task>.json 档案导入清单后退场，不留第二份真相。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-d"\n')
    home = ms.HOME
    home.mkdir(parents=True, exist_ok=True)
    (home / "narration.json").write_text(json.dumps({
        "v": 1, "active": "p2", "profiles": [
            {"id": "p1", "label": "first", "model": "first", "base": DASH, "key": ""},
            {"id": "p2", "label": "second", "model": "second", "base": DASH, "key": ""}]}),
        encoding="utf-8")
    assert reg.active("narration") == "second"
    assert sorted(r["model"] for r in reg.pool()) == ["first", "second"]
    assert not (home / "narration.json").exists()
    assert (home / "narration.json.migrated").is_file()
    assert "second" in _pool_text(env)


def test_sync_all_does_not_precreate_before_first_read(env):
    _write_cfg(env, "[providers.dashscope]\n")
    assert not ms.path("cast").exists()
    out = reg.sync_all()
    assert set(out) == set(reg.TEXT_TASKS)
    assert cfg.POOL_HEADER in _pool_text(env) or out["cast"]["active"] == ""


def test_sync_all_is_idempotent(env):
    _seed_pool(env, [{"model": "a"}, {"model": "b"}])
    once = _pool_text(env)
    reg.sync_all()
    reg.sync_all()
    assert _pool_text(env) == once


def test_display_and_execution_share_one_resolution(env):
    """界面显示、生效档案、档案 id 三个视图必须始终指向同一个模型。"""
    _seed_pool(env, [{"model": "a"}, {"model": "b"}])
    for task in reg.TEXT_TASKS:
        for name in ("a", "b"):
            reg.select(task, name)
            rows = reg.pool()
            assert reg.active(task) == reg.target(task)[0] == name
            assert reg.current_id(task) == next(r["id"] for r in rows if r["model"] == name)
            assert reg.options(task)[list("ab").index(name)]["id"] == reg.current_id(task)


def test_concurrent_selects_keep_config_parseable(env):
    import threading

    _seed_pool(env, [{"model": m} for m in "abcdefgh"])
    errs = []

    def worker(name):
        try:
            reg.select("cast", name)
        except Exception as exc:                       # noqa: BLE001 - 测试收集所有异常
            errs.append(exc)

    ts = [threading.Thread(target=worker, args=(m,)) for m in "abcdefgh"]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs
    assert cfg.error() == ""
    assert reg.active("cast") in list("abcdefgh")
    assert len([r for r in reg.pool()]) == 8


def test_unknown_active_model_is_not_forgiven(env):
    """块里写了清单里没有的名字：解析出空端点，由调用方报错，不乱猜。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-d"\n'
                    f'{cfg.POOL_HEADER}\nprovider = "dashscope"\nmodel = "a"\n'
                    '[cast]\nmodel = "ghost"\n')
    assert reg.target("cast") == ("", "", "")
    assert any("ghost" in w for w in cfg.warnings())


def test_match_tuning_keys_survive(env):
    """画面匹配的调优键不属于模型清单，重写时不能丢。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-d"\n'
                    f'{cfg.POOL_HEADER}\nprovider = "dashscope"\nmodel = "a"\n'
                    '[match]\nmodel = "a"\nbatch_cap = 60\nmax_tokens_per_row = 90\n')
    reg.select("match", "a")
    blk = cfg.block("match")
    assert blk["batch_cap"] == 60 and blk["max_tokens_per_row"] == 90

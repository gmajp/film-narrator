"""config.toml 读取：缺失回落、密钥映射、模型 base 推断、损坏不崩。"""
from film_narrator.core import config


def _write(monkeypatch, tmp_path, text):
    f = tmp_path / "config.toml"
    f.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", f)
    monkeypatch.setattr(config, "_cache", {"sig": None, "data": {}, "error": ""})
    return f


def test_missing_file_is_harmless(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "nope.toml")
    monkeypatch.setattr(config, "_cache", {"sig": None, "data": {}, "error": ""})
    assert config.exists() is False
    assert config.keys() == {}
    assert config.models()["cast"]["profiles"] == []


def test_keys_map_to_env_names(monkeypatch, tmp_path):
    _write(monkeypatch, tmp_path, "[keys]\ndashscope = 'sk-1'\ntavily = 'tv-2'\n")
    assert config.keys() == {"DASHSCOPE_API_KEY": "sk-1", "TAVILY_API_KEY": "tv-2"}
    assert config.key_for_env("DASHSCOPE_API_KEY") == "sk-1"


def test_model_base_inference(monkeypatch, tmp_path):
    _write(monkeypatch, tmp_path,
           "[models]\nnarration = 'kimi-k3.1-pro'\n"
           "[models.alternatives]\nnarration = ['deepseek-v4.1-flash', 'doubao-seed-2.1-pro']\n")
    profs = config.models()["narration"]["profiles"]
    by = {p["model"]: p["base"] for p in profs}
    assert by["kimi-k3.1-pro"] == config.DASHSCOPE_BASE
    assert by["deepseek-v4.1-flash"] == config.DASHSCOPE_BASE
    assert by["doubao-seed-2.1-pro"] == config.ARK_BASE   # doubao 自动走方舟


def test_explicit_base_override(monkeypatch, tmp_path):
    _write(monkeypatch, tmp_path,
           "[models]\ncast = 'my-model'\n[models.bases]\nmy-model = 'https://x/v1'\n")
    assert config.models()["cast"]["profiles"][0]["base"] == "https://x/v1"


def test_malformed_toml_does_not_crash(monkeypatch, tmp_path):
    _write(monkeypatch, tmp_path, "this is not = valid = toml")
    assert config.keys() == {}
    assert config.error()   # 报告损坏原因，供 doctor 显示

def test_secrets_key_reads_config(monkeypatch, tmp_path):
    # secrets.key 应把 config.toml 的 [keys] 当作来源之一（env 之后、旧 secrets.env 之前）
    from film_narrator.core import secrets
    _write(monkeypatch, tmp_path, "[keys]\nark = 'ark-from-config'\n")
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    assert secrets.key("ARK_API_KEY") == "ark-from-config"

def test_tts_engine_default_and_override(monkeypatch, tmp_path):
    # 无 [tts] → edge；写了非法值也回落 edge；moss 生效
    _write(monkeypatch, tmp_path, "[keys]\ndashscope = 'x'\n")
    assert config.tts_engine() == "edge"
    _write(monkeypatch, tmp_path, "[tts]\nengine = 'moss'\n")
    assert config.tts_engine() == "moss"
    _write(monkeypatch, tmp_path, "[tts]\nengine = 'nonsense'\n")
    assert config.tts_engine() == "edge"

def test_warnings_flags_unknown_fields(monkeypatch, tmp_path):
    _write(monkeypatch, tmp_path, "[keys]\ndashscope = 'x'\n[typo]\n")
    w = config.warnings()
    assert any("typo" in x for x in w)
    _write(monkeypatch, tmp_path, "[keys]\nnope_key = 'x'\n")
    assert any("nope_key" in x for x in config.warnings())


def test_advanced_reads_tuning(monkeypatch, tmp_path):
    _write(monkeypatch, tmp_path,
           "[advanced]\ntavily_search_depth = 'advanced'\nbaike_appid = '123'\n")
    assert config.advanced() == {"TAVILY_SEARCH_DEPTH": "advanced", "BAIDU_BAIKE_APPID": "123"}
    _write(monkeypatch, tmp_path, "[keys]\ndashscope = 'x'\n")
    assert config.advanced() == {}

def test_providers_and_using(monkeypatch, tmp_path):
    _write(monkeypatch, tmp_path,
           "[providers.zhipu]\nbase_url = 'https://z/v4'\napi_key = 'sk-z'\n"
           "[models]\ncast = 'glm-4-plus'\nnarration = 'glm-4-plus'\n"
           "[models.using]\nnarration = 'zhipu'\n")
    assert config.key_for_base_url("https://z/v4") == "sk-z"
    assert config.key_for_base_url("https://nope/v1") == ""
    profs = config.models()
    assert profs["narration"]["profiles"][0]["base"] == "https://z/v4"   # 走 using 指定端点
    assert profs["cast"]["profiles"][0]["base"] == config.DASHSCOPE_BASE  # 未指定→默认百炼


def test_using_unknown_provider_warns(monkeypatch, tmp_path):
    _write(monkeypatch, tmp_path, "[models.using]\nnarration = 'ghost'\n")
    assert any("ghost" in w for w in config.warnings())

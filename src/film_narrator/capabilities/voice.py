"""声音克隆 / 合成适配层：一家厂商一个 adapter，统一接口，便于扩展。

统一约定（失败一律抛 RuntimeError，调用方 try/except 转成 (ok, err)）：
  clone(key, ref_wav_path, name) -> voice_id        # 用参考音频注册一个可复用音色
  synth(key, voice_id, text)      -> mp3_bytes       # 用已注册音色合成一段语音

各厂商的默认端点/模型常量集中在 PROVIDERS 里，settings 与 editor 共用，避免重复实现。
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request


def _http(url, data=None, headers=None, method=None, timeout=120):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _multipart(fields, files):
    """fields: {name: str}; files: {name: (filename, bytes, content_type)} -> (body, boundary)"""
    boundary = f"----fncl{int(time.time() * 1000)}"
    out = bytearray()
    for k, v in fields.items():
        part = (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"'
                f'\r\n\r\n{v}\r\n')
        out += part.encode()
    for k, (fn, blob, ctype) in files.items():
        hdr = (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; '
               f'filename="{fn}"\r\nContent-Type: {ctype}\r\n\r\n')
        out += hdr.encode()
        out += blob + b"\r\n"
    out += (f"--{boundary}--\r\n").encode()
    return bytes(out), boundary


# ---- MOSS (api.mosi.cn) ----
def moss_clone(key, ref_wav_path, name, base="https://api.mosi.cn/v1", model=None):
    if not key:
        raise RuntimeError("未配置 MOSS API Key")
    with open(ref_wav_path, "rb") as f:
        blob = f.read()
    body, bd = _multipart({"name": name or "clone"},
                          {"audio_sample": (os.path.basename(ref_wav_path), blob, "audio/wav")})
    r = json.loads(_http(base + "/audio/voices", data=body, headers={
        "Authorization": "Bearer " + key,
        "Content-Type": "multipart/form-data; boundary=" + bd}))
    vid = r.get("id") or (r.get("voice") or {}).get("id") or r.get("voice_id")
    if not vid:
        raise RuntimeError(f"MOSS 未返回 voice_id：{str(r)[:160]}")
    return str(vid)


def moss_synth(key, voice_id, text, base="https://api.mosi.cn/v1",
               model="moss-tts-2.0-flash-preview"):
    if not key:
        raise RuntimeError("未配置 MOSS API Key")
    if not voice_id:
        raise RuntimeError("尚未克隆音色")
    bd = json.dumps({"model": model, "input": text, "voice_id": voice_id,
                     "response_format": "mp3", "delivery_method": "url"}).encode()
    r = json.loads(_http(base + "/audio/speech", data=bd, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"}))
    url = r.get("url") or (r.get("data") or {}).get("url")
    if not url:
        raise RuntimeError("MOSS 未返回音频 url")
    return _http(url, timeout=60)


# ---- MiniMax (upload -> voice_clone -> t2a) ----
def _minimax_key(key):
    return key or os.getenv("MINIMAX_API_KEY", "")


def minimax_clone(key, ref_wav_path, name, base="https://api.minimaxi.chat/v1", model=None):
    key = _minimax_key(key)
    if not key:
        raise RuntimeError("未配置 MiniMax API Key")
    with open(ref_wav_path, "rb") as f:
        blob = f.read()
    body, bd = _multipart({"purpose": "voice_clone"},
                          {"file": (os.path.basename(ref_wav_path), blob, "audio/wav")})
    up = json.loads(_http(base + "/files/upload", data=body, headers={
        "Authorization": "Bearer " + key,
        "Content-Type": "multipart/form-data; boundary=" + bd}))
    fid = (up.get("file") or {}).get("file_id") or up.get("id") or up.get("file_id")
    if not fid:
        raise RuntimeError(f"MiniMax 上传未返回 file_id：{str(up)[:160]}")
    vid = "fn" + str(int(time.time() * 1000))[-11:]
    cb = json.dumps({"file_id": fid, "voice_id": vid, "model": model or "speech-02-hd"}).encode()
    cr = json.loads(_http(base + "/voice_clone", data=cb, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"}))
    br = cr.get("base_resp") or {}
    if br.get("status_code") not in (0, None):
        raise RuntimeError(f"MiniMax 克隆失败：{str(cr)[:160]}")
    return vid


def minimax_synth(key, voice_id, text, base="https://api.minimaxi.chat/v1",
                  model="speech-02-hd"):
    key = _minimax_key(key)
    if not key:
        raise RuntimeError("未配置 MiniMax API Key")
    if not voice_id:
        raise RuntimeError("尚未克隆音色")
    bd = json.dumps({"model": model, "text": text, "stream": False,
                     "voice_setting": {"voice_id": voice_id, "speed": 1.0,
                                       "vol": 1.0, "pitch": 0}}).encode()
    r = json.loads(_http(base + "/t2a_v2", data=bd, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"}))
    br = r.get("base_resp") or {}
    if br.get("status_code") not in (0, None):
        raise RuntimeError("MiniMax 合成失败：%s" % (br.get("status_msg") or str(r)[:160]))
    audio = (r.get("data") or {}).get("audio")
    if not audio:
        raise RuntimeError(f"MiniMax 未返回音频：{str(r)[:160]}")
    try:
        return bytes.fromhex(audio)
    except Exception:
        import base64
        return base64.b64decode(audio)


# ---- ElevenLabs (instant voice clone) ----
def _el_key(key):
    return key or os.getenv("ELEVENLABS_API_KEY", "")


def elevenlabs_clone(key, ref_wav_path, name, base="https://api.elevenlabs.io/v1", model=None):
    key = _el_key(key)
    if not key:
        raise RuntimeError("未配置 ElevenLabs API Key")
    with open(ref_wav_path, "rb") as f:
        blob = f.read()
    body, bd = _multipart({"name": name or "clone", "description": "film-narrator clone"},
                          {"files": (os.path.basename(ref_wav_path), blob, "audio/wav")})
    r = json.loads(_http(base + "/voices/add", data=body, headers={
        "xi-api-key": key,
        "Content-Type": "multipart/form-data; boundary=" + bd}))
    vid = r.get("voice_id") or r.get("id")
    if not vid:
        raise RuntimeError(f"ElevenLabs 未返回 voice_id：{str(r)[:160]}")
    return str(vid)


def elevenlabs_synth(key, voice_id, text, base="https://api.elevenlabs.io/v1",
                     model_id="eleven_multilingual_v2"):
    key = _el_key(key)
    if not key:
        raise RuntimeError("未配置 ElevenLabs API Key")
    if not voice_id:
        raise RuntimeError("尚未克隆音色")
    bd = json.dumps({"text": text, "model_id": model_id}).encode()
    return _http(f"{base}/text-to-speech/{voice_id}?output_format=mp3_44100_128",
                 data=bd, headers={"xi-api-key": key, "Content-Type": "application/json"})


# 厂商（key 按厂商配）→ 该厂商可用的克隆/合成模型
PROVIDERS = {
    "moss":       {"name": "阿里云百炼", "clone": moss_clone, "synth": moss_synth,
                   "models": [{"id": "moss-tts-2.0-flash-preview",
                               "name": "moss-tts-2.0-flash-preview"}]},
    "minimax":    {"name": "MiniMax",    "clone": minimax_clone,    "synth": minimax_synth,
                   "models": [{"id": "speech-02-hd", "name": "speech-02-hd"},
                              {"id": "speech-02-turbo", "name": "speech-02-turbo"}]},
    "elevenlabs": {"name": "ElevenLabs", "clone": elevenlabs_clone, "synth": elevenlabs_synth,
                   "models": [{"id": "eleven_multilingual_v2", "name": "eleven_multilingual_v2"},
                              {"id": "eleven_turbo_v2_5", "name": "eleven_turbo_v2_5"}]},
}




# ══════════════════════════════════════════════════════════════
#  配音合成（TTS）厂商：只负责"用某音色合成一段语音"，不一定支持克隆。
#  synth(key, voice, text) -> mp3_bytes。失败抛 RuntimeError。
# ══════════════════════════════════════════════════════════════
def openai_synth(key, voice, text, base="https://api.openai.com/v1", model="gpt-4o-mini-tts"):
    if not key:
        raise RuntimeError("未配置 OpenAI API Key")
    bd = json.dumps({"model": model, "input": text, "voice": voice or "alloy"}).encode()
    return _http(base + "/audio/speech", data=bd, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"})


def siliconflow_synth(key, voice, text, base="https://api.siliconflow.cn/v1",
                      model="FunAudioLLM/CosyVoice2-0.5B"):
    if not key:
        raise RuntimeError("未配置硅基流动 API Key")
    bd = json.dumps({"model": model, "input": text, "voice": voice or model,
                     "response_format": "mp3"}).encode()
    return _http(base + "/audio/speech", data=bd, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"})


def azure_synth(key, voice, text, region="eastasia"):
    if not key:
        raise RuntimeError("未配置 Azure 语音 Key")
    if not region:
        raise RuntimeError("未配置 Azure 区域 Region")
    esc = (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    vname = voice or "zh-CN-XiaoxiaoNeural"
    ssml = (f"<speak version='1.0' xml:lang='zh-CN'>"
            f"<voice name='{vname}'>{esc}</voice></speak>")
    url = f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1"
    return _http(url, data=ssml.encode("utf-8"), headers={
        "Ocp-Apim-Subscription-Key": key, "Content-Type": "application/ssml+xml",
        "X-Microsoft-OutputFormat": "audio-24khz-48kbitrate-mono-mp3",
        "User-Agent": "film-narrator"})


def gtts_synth(key, voice, text, lang=None):
    import io

    from gtts import gTTS
    buf = io.BytesIO()
    gTTS(text=text or " ", lang=voice or lang or "zh").write_to_fp(buf)
    return buf.getvalue()


def doubao_synth(key, voice, text, app_id=None, cluster="volcengine_tts"):
    """火山方舟豆包语音合成：key 传 access_token，另需 app_id。"""
    if not (key and app_id):
        raise RuntimeError("未配置豆包语音 app_id / access_token")
    bd = json.dumps({
        "app": {"appid": app_id, "token": key, "cluster": cluster},
        "user": {"uid": "film-narrator"},
        "audio": {"voice": voice or "BV700_streaming", "encoding": "mp3",
                  "speed_ratio": 1.0},
        "request": {"reqid": f"fn{int(time.time() * 1000)}", "text": text,
                    "operation": "query"},
    }).encode()
    r = json.loads(_http("https://openspeech.bytedance.com/api/v1/tts", data=bd, headers={
        "Authorization": "Bearer; " + key, "Content-Type": "application/json"}))
    data = r.get("data")
    if not data:
        raise RuntimeError(f"豆包未返回音频：{str(r)[:160]}")
    import base64
    return base64.b64decode(data)


def elevenlabs_list_voices(key, base="https://api.elevenlabs.io/v1"):
    r = json.loads(_http(base + "/voices", headers={"xi-api-key": key}))
    return [{"id": v.get("voice_id"), "name": v.get("name") or v.get("voice_id")}
            for v in r.get("voices", []) if v.get("voice_id")][:60]


def azure_list_voices(key, region="eastasia"):
    url = f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1/voices/list"
    r = json.loads(_http(url, headers={"Ocp-Apim-Subscription-Key": key}))
    out = []
    for v in r:
        if (v.get("Locale") or "").lower().startswith("zh"):
            out.append({"id": v.get("ShortName"),
                        "name": v.get("FriendlyName") or v.get("ShortName")})
    return out[:40]


# 配音厂商注册表：name=官方名；free=无需 Key；voices=内置音色；
# list_voices=配 Key 后实时拉取；need=额外字段
TTS_PROVIDERS = {
    "openai": {"name": "OpenAI", "synth": openai_synth,
               "voices": [{"id": v, "name": v.title()} for v in
                          ["alloy", "echo", "fable", "onyx", "nova", "shimmer"]]},
    "siliconflow": {"name": "硅基流动", "synth": siliconflow_synth,
                    "voices": [{"id": "FunAudioLLM/CosyVoice2-0.5B", "name": "CosyVoice2-0.5B"}]},
    "azure": {"name": "Azure 语音", "synth": azure_synth, "need": "region",
              "list_voices": azure_list_voices,
              "voices": [{"id": "zh-CN-XiaoxiaoNeural", "name": "晓晓 · 温柔女声"},
                         {"id": "zh-CN-XiaoyiNeural", "name": "晓伊 · 甜美女声"},
                         {"id": "zh-CN-YunxiNeural", "name": "云希 · 阳光男声"},
                         {"id": "zh-CN-YunyangNeural", "name": "云扬 · 播报男声"}]},
    "gtts": {"name": "Google gTTS", "synth": gtts_synth, "free": True,
             "voices": [{"id": "zh", "name": "中文"}, {"id": "en", "name": "English"},
                        {"id": "ja", "name": "日本語"}, {"id": "ko", "name": "한국어"}]},
    "doubao": {"name": "火山方舟（豆包语音）", "synth": doubao_synth, "need": "app_id",
               "voices": [{"id": "BV700_streaming", "name": "通用女声"},
                          {"id": "BV001_streaming", "name": "通用男声"}]},
    "elevenlabs": {"name": "ElevenLabs", "synth": elevenlabs_synth,
                   "list_voices": elevenlabs_list_voices, "voices": []},
}

def clone(provider, key, ref_wav_path, name, model=None):
    p = PROVIDERS.get(provider)
    if not p:
        raise RuntimeError("未知克隆厂商: " + provider)
    return p["clone"](key, ref_wav_path, name, model=model)


def synth(provider, key, voice_id, text, model=None):
    p = PROVIDERS.get(provider)
    if not p:
        raise RuntimeError("未知配音厂商: " + provider)
    if model:
        return p["synth"](key, voice_id, text, model=model)
    return p["synth"](key, voice_id, text)

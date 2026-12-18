"""Studio cast pipeline. All subprocess arguments are passed without a shell."""

import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(script, *args, optional=False):
    result = subprocess.run(
        [sys.executable, "-X", "utf8", HERE / script, *args], check=not optional
    )
    return result.returncode == 0


def present(path):
    return path.is_file() and path.stat().st_size > 0


def collect(folder, movie):
    sources = [
        ("wiki_v13", "wikipedia", "--query"),
        ("baidu_v11", "baidu_baike", "--title"),
        ("maoyan_v11", "maoyan", "--query"),
        ("1905_v11", "1905_browser", "--query"),
        ("tmdb_v11", "tmdb", "--query"),
    ]
    for name, provider, flag in sources:
        md = folder / (name + ".md")
        if md.is_file() and md.stat().st_size > 200:
            continue
        print(f"--- 抓取：{provider}", flush=True)
        ok = run(
            f"02_抓取网站资料/fetch_{provider}.py",
            flag,
            movie,
            "--year",
            os.getenv("YEAR", ""),
            "--director",
            os.getenv("DIRECTOR", ""),
            "--verify",
            "--output",
            md,
            "--json-out",
            md.with_suffix(".json"),
            optional=True,
        )
        if not ok and not present(md):
            md.write_text(f"（{provider} 抓取失败，已跳过）", encoding="utf-8")


def main(tag, model):
    env = os.environ
    for key in ("TAVILY_API_KEY", "LLM_API_KEY"):
        if not env.get(key, "").strip():
            sys.exit(f"生成角色表需要 {key}")
    env.setdefault("LLM_DISABLE_THINKING", "1")
    movie = env["MOVIE"]
    web, gen, out = (Path(env[k]) for k in ("W_", "GEN", "OUT"))
    seed = Path(env["CAST"] + ".json")
    for folder in (web, gen, out, seed.parent, Path(env["LOG"])):
        folder.mkdir(parents=True, exist_ok=True)
    t = time.monotonic()
    print(f"=== 角色表 {tag}（{model}）start", flush=True)
    collect(web, movie)
    print(f"--- [1-2 资料] {time.monotonic() - t:.0f}s", flush=True)
    roster = gen / f"roster_{tag}.json"
    roster_md = roster.with_suffix(".md")
    has_roster = run(
        "03_生成/build_roster.py",
        "--maoyan-json",
        web / "maoyan_v11.json",
        "--seed-json",
        seed,
        "--alias-json",
        web / "1905_v11.json",
        "--out-md",
        roster_md,
        "--out-json",
        roster,
        optional=True,
    )
    args = [
        "--model",
        model,
        "--prompt-template",
        HERE.parent / "prompts/character_table_prompt.md",
        "--no-transcript",
    ]
    extras = [web / "wiki_v13.md", web / "baidu_v11.md"]
    if has_roster:
        extras.append(roster_md)
    extras.append(seed.with_suffix(".txt"))
    for stem, first in [("maoyan_v11", ".json"), ("1905_v11", ".md"), ("tmdb_v11", ".md")]:
        path = web / (stem + first)
        extras.append(
            path if present(path) else path.with_suffix(".md" if first == ".json" else ".json")
        )
    for path in extras:
        if present(path):
            args.extend(["--extra", path])
    if present(roster):
        args.extend(["--roster-json", roster])
    raw = gen / f"role_table_{tag}_raw.md"
    run(
        "03_生成/generate_character_table.py",
        *args,
        "--movie",
        movie,
        "--output",
        raw,
        "--raw-output",
        gen / f"role_table_{tag}_response.json",
        "--disable-web",
    )
    locked = gen / f"role_table_{tag}_locked.md"
    if present(roster) and run(
        "04_后处理/lock_roster.py", "--roster", roster, "--raw", raw, "--out", locked, optional=True
    ):
        raw = locked
    final = out / f"role_table_{env['SLUG']}_{tag}.md"
    run(
        "04_后处理/normalize_role_table.py",
        "--table",
        raw,
        "--out",
        final,
        *(["--cast-json", seed] if present(seed) else []),
    )
    print(f"=== 完成 总耗时 {time.monotonic() - t:.0f}s → {final} ===")


if __name__ == "__main__":
    main(*sys.argv[1:])

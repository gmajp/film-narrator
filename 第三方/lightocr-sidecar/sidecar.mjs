// 常驻 light-ocr sidecar（PP-OCRv6，cpu 档，Apple Silicon 原生，离线）
// 供 视频转剧本 web 的 OCR 调用：POST /ocr {images:[base64png,...]} -> {results:[[{text,conf,box}],...]}
import http from "node:http";
import { createEngine, getVersion } from "@arcships/light-ocr";

const HOST = "127.0.0.1";
const PORT = Number(process.env.LIGHTOCR_PORT || 8802);
const PROVIDER = process.env.LIGHTOCR_PROVIDER || "cpu";   // cpu 最快且英文空格正常；可 auto/apple

let engine = null;
let busy = Promise.resolve();                 // 串行化，避免并发共用引擎竞态
function withEngine(fn) {                     // 单飞队列
  const run = busy.then(fn, fn);
  busy = run.then(() => {}, () => {});
  return run;
}

async function boot() {
  engine = await createEngine({ execution: { provider: PROVIDER } });
  console.log(`[lightocr] engine ready provider=${PROVIDER} version=${getVersion().npm}`);
}

function readBody(req, limit = 64 * 1024 * 1024) {
  return new Promise((res, rej) => {
    let size = 0; const chunks = [];
    req.on("data", c => { size += c.length; if (size > limit) { rej(new Error("too_large")); req.destroy(); } else chunks.push(c); });
    req.on("end", () => res(Buffer.concat(chunks)));
    req.on("error", rej);
  });
}

function linesOf(r) {
  const out = [];
  for (const l of (r.lines || [])) {
    let box = null;
    if (Array.isArray(l.box)) {                       // 四角点 [{x,y},...]
      const xs = l.box.map(p => p.x), ys = l.box.map(p => p.y);
      box = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
    }
    out.push({ text: l.text, conf: l.confidence ?? null, box });
  }
  return out;
}

const server = http.createServer(async (req, res) => {
  const send = (code, obj) => { res.writeHead(code, { "content-type": "application/json" }); res.end(JSON.stringify(obj)); };
  try {
    if (req.method === "GET" && req.url.startsWith("/health")) {
      return send(200, { ok: !!engine, provider: PROVIDER, version: getVersion().npm });
    }
    if (req.method === "POST" && req.url.startsWith("/ocr")) {
      if (!engine) return send(503, { error: "engine_not_ready" });
      const body = JSON.parse((await readBody(req)).toString("utf8"));
      const images = body.images || [];
      const results = await withEngine(async () => {
        const rs = [];
        for (const b64 of images) {
          const buf = Buffer.from(b64, "base64");
          const r = await engine.recognizeEncoded(buf);
          rs.push(linesOf(r));
        }
        return rs;
      });
      return send(200, { results });
    }
    return send(404, { error: "not_found" });
  } catch (e) {
    return send(500, { error: String(e && e.message || e) });
  }
});

await boot();
server.listen(PORT, HOST, () => console.log(`[lightocr] listening http://${HOST}:${PORT}`));

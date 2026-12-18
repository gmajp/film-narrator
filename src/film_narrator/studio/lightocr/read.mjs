import { createInterface } from "node:readline";
import { createEngine } from "@arcships/light-ocr";

const engine = await createEngine({ execution: { provider: "cpu" } });
for await (const frame of createInterface({ input: process.stdin })) {
  const result = await engine.recognizeEncoded(Buffer.from(frame, "base64"));
  const lines = result.lines.filter(line => (line.confidence ?? 1) >= 0.75);
  process.stdout.write(JSON.stringify(lines.map(line => line.text).join("\n")) + "\n");
}

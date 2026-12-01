// The command is restored after the call so the session history shows what the model wrote.
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const run = resolve(dirname(fileURLToPath(import.meta.url)), "../../core/run");
const root = join(tmpdir(), "bashful", "pi");
const quote = (s: string) => `'${s.replace(/'/g, `'\\''`)}'`;

export default function (pi: any) {
  const originals = new Map<string, string>();

  pi.on("tool_call", (event: any) => {
    if (event.toolName !== "bash") return;
    originals.set(event.toolCallId, event.input.command);
    event.input.command = `exec ${quote(run)} ${quote(root)} "\${BASH:-/bin/sh}" -c ${quote(event.input.command)}`;
  });

  pi.on("tool_result", (event: any) => {
    const original = originals.get(event.toolCallId);
    if (original === undefined) return;
    originals.delete(event.toolCallId);
    event.input.command = original;
  });
}

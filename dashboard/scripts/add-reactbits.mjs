// Pulls React Bits components (https://reactbits.dev) into src/components/reactbits as owned source.
// Usage: node scripts/add-reactbits.mjs SplitText CountUp ...
import { mkdir, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";

const names = process.argv.slice(2);
const deps = new Set();
for (const name of names) {
  const res = await fetch(`https://reactbits.dev/r/${name}-TS-CSS.json`);
  if (!res.ok) throw new Error(`${name}: HTTP ${res.status}`);
  const item = await res.json();
  for (const d of item.dependencies ?? []) deps.add(d);
  for (const f of item.files) {
    const rel = f.path.includes("/") ? f.path : `${name}/${f.path}`;
    const out = join("src/components/reactbits", rel);
    await mkdir(dirname(out), { recursive: true });
    await writeFile(out, f.content);
    console.log("wrote", out);
  }
}
console.log("dependencies:", [...deps].join(" ") || "(none)");

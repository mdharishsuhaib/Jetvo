// Renders the logo SVGs to WebP with the system's Chrome (no image libraries needed).
// Usage: node scripts/render-logos.mjs
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync, existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { tmpdir } from "node:os";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");
const jobs = [
  { src: "dashboard/public/favicon.svg", out: "dashboard/public/favicon.webp", w: 192, h: 192 },
  { src: "design/logo-mark.svg", out: "dashboard/public/logo-mark.webp", w: 120, h: 135 },
  { src: "docs/img/logo.svg", out: "docs/img/logo.webp", w: 720, h: 198 },
];

const chrome = [
  process.env.CHROME,
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "/usr/bin/google-chrome", "/usr/bin/chromium",
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
].find((p) => p && existsSync(p));
if (!chrome) throw new Error("Chrome/Edge not found; set CHROME=/path/to/chrome");

const items = jobs.map((j) => ({ ...j, data: "data:image/svg+xml;base64," + readFileSync(join(root, j.src)).toString("base64") }));
const html = `<!doctype html><body><pre id="out"></pre><script>
(async () => {
  const jobs = ${JSON.stringify(items.map(({ data, w, h }) => ({ data, w, h })))};
  const out = [];
  for (const j of jobs) {
    const img = new Image(); img.src = j.data; await img.decode();
    const c = document.createElement("canvas"); c.width = j.w; c.height = j.h;
    c.getContext("2d").drawImage(img, 0, 0, j.w, j.h);
    out.push(c.toDataURL("image/webp", 1));
  }
  document.getElementById("out").textContent = JSON.stringify(out);
})();
</script></body>`;
const page = join(tmpdir(), "jetvo-render-logos.html");
writeFileSync(page, html);
const dom = execFileSync(chrome, ["--headless=new", "--disable-gpu", "--virtual-time-budget=5000", "--dump-dom", "file:///" + page.replace(/\\/g, "/")], { encoding: "utf8", maxBuffer: 64 << 20 });
const json = dom.match(/<pre id="out">([\s\S]*?)<\/pre>/)?.[1];
if (!json) throw new Error("render failed: " + dom.slice(0, 300));
JSON.parse(json.replace(/&quot;/g, '"')).forEach((url, i) => {
  if (!url.startsWith("data:image/webp")) throw new Error(`${jobs[i].src}: browser did not produce WebP`);
  const buf = Buffer.from(url.split(",")[1], "base64");
  writeFileSync(join(root, jobs[i].out), buf);
  console.log(`wrote ${jobs[i].out} (${jobs[i].w}x${jobs[i].h}, ${buf.length} bytes)`);
});

const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const html = fs.readFileSync("src/app/static/index.html", "utf8");
let inlineCount = 0;
let moduleCount = 0;

for (const [, attrs, body] of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script\s*>/gi)) {
  if (/\bsrc\s*=/i.test(attrs)) continue;
  const type = /\btype\s*=\s*["']([^"']+)["']/i.exec(attrs)?.[1];
  if (type && !["module", "application/javascript", "text/javascript"].includes(type)) continue;
  inlineCount++;
  const result = spawnSync(
    process.execPath,
    ["--check", "--input-type=" + (type === "module" ? "module" : "commonjs")],
    { input: body, stdio: ["pipe", "inherit", "inherit"] }
  );
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error("Invalid inline script #" + inlineCount);
}

const jsDir = path.join("src", "app", "static", "js");
if (fs.existsSync(jsDir)) {
  for (const file of fs.readdirSync(jsDir).filter((f) => f.endsWith(".js")).sort()) {
    moduleCount++;
    const full = path.join(jsDir, file);
    const body = fs.readFileSync(full, "utf8");
    const result = spawnSync(process.execPath, ["--check", "--input-type=module"], {
      input: body,
      stdio: ["pipe", "inherit", "inherit"],
    });
    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error("Invalid ES module: " + full);
  }
}

const iconsPath = path.join("src", "app", "static", "desk_icons.js");
if (fs.existsSync(iconsPath)) {
  const result = spawnSync(process.execPath, ["--check", iconsPath], { stdio: "inherit" });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error("Invalid script: " + iconsPath);
  moduleCount++;
}

if (inlineCount + moduleCount === 0) throw new Error("No frontend JavaScript found");
console.log(`Checked inline scripts: ${inlineCount}, ES modules/assets: ${moduleCount}`);

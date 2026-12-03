const fs = require("node:fs");
const {spawnSync} = require("node:child_process");
const html = fs.readFileSync("src/app/static/index.html", "utf8");
let count = 0;
for (const [, attrs, body] of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script\s*>/gi)) {
  if (/\bsrc\s*=/i.test(attrs)) continue;
  const type = /\btype\s*=\s*["']([^"']+)["']/i.exec(attrs)?.[1];
  if (type && !["module", "application/javascript", "text/javascript"].includes(type)) continue;
  count++;
  const result = spawnSync(process.execPath, ["--check", "--input-type=" + (type === "module" ? "module" : "commonjs")], {
    input: body, stdio: ["pipe", "inherit", "inherit"]
  });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error("Invalid inline script #" + count);
}
if (!count) throw new Error("No inline JavaScript found");
console.log("Checked inline scripts:", count);

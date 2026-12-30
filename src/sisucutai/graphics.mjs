// Capture a trusted, self-contained composition with the local HyperFrames runtime.
import { createRequire } from "node:module";
import { readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";

const [tools, executablePath, output, w, h, count] = process.argv.slice(2);
const require = createRequire(resolve(tools, "package.json"));
const puppeteer = require("puppeteer-core").default;
const width = Number(w), height = Number(h), frames = Number(count);
const html = await readFile(resolve(output, "source.html"), "utf8");
const policy = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; " +
    "img-src data:; font-src data:; base-uri 'none'; form-action 'none'";
const browser = await puppeteer.launch({
    executablePath, headless: true,
    args: ["--disable-background-networking", "--disable-component-update", "--disable-sync",
           "--host-resolver-rules=MAP * ~NOTFOUND", "--no-first-run"],
});
try {
    const page = await browser.newPage();
    await page.setViewport({ width, height, deviceScaleFactor: 1 });
    await page.setOfflineMode(true);
    await page.setRequestInterception(true);
    let failed = false;
    page.on("pageerror", () => { failed = true; });
    page.on("request", request => {
        if (request.url().startsWith("data:")) return request.continue();
        failed = true;
        return request.abort();
    });
    const gsap = await readFile(require.resolve("gsap/dist/gsap.min.js"), "utf8");
    await page.setContent(`<!doctype html><meta charset="UTF-8">
        <meta http-equiv="Content-Security-Policy" content="${policy}">
        <style>body{margin:0;overflow:hidden}</style>
        <script>document.addEventListener("securitypolicyviolation",()=>window.blocked=true);
        window.__timelines={};window.sisu={width:${width},height:${height},frames:${frames},fps:30};</script>
        <script>${gsap}</script>${html}`);
    await page.addScriptTag({path: resolve(tools, "node_modules/hyperframes/dist/hyperframe.runtime.iife.js")});
    await page.waitForFunction(() => window.__playerReady, { timeout: 10000 });
    const valid = await page.evaluate(async () => {
        await document.fonts.ready;
        await Promise.all([...document.images].map(img => img.decode()));
        const root = document.querySelector("[data-composition-id]");
        return root && +root.dataset.width === innerWidth && +root.dataset.height === innerHeight &&
            +root.dataset.fps === 30 && Math.round(window.__player.getDuration()*30) === sisu.frames;
    });
    if (!valid) throw Error("Invalid composition dimensions, rate or duration");
    const client = await page.createCDPSession();
    await client.send("Emulation.setDefaultBackgroundColorOverride", {color: {r:0,g:0,b:0,a:0}});
    for (let frame = 0; frame < frames; frame++) {
        const ready = await page.evaluate(async n => {
            await window.__player.renderSeek(n/30);
            return !window.blocked && Math.round(window.__player.getTime()*30) === n;
        }, frame);
        if (!ready || failed || page.isClosed()) throw Error("Blocked asset, script error or missed frame");
        const {data} = await client.send("Page.captureScreenshot", {format:"png", optimizeForSpeed:true});
        await writeFile(resolve(output, String(frame).padStart(4,"0")+".png"), data, "base64");
    }
} finally {
    await browser.close();
}

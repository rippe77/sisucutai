// Capture a trusted, self-contained composition with the local HyperFrames runtime.
import { createRequire } from "node:module";
import { readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [tools, executablePath, output, w, h, count] = process.argv.slice(2);
const require = createRequire(resolve(tools, "package.json"));
const { default: puppeteer } = await import(pathToFileURL(require.resolve("puppeteer-core")).href);
const width = Number(w), height = Number(h), frames = Number(count);
const html = await readFile(resolve(output, "source.html"), "utf8");
const {three, targets} = JSON.parse(await readFile(resolve(output, "options.json"), "utf8"));
// Three.js now ships browser ES modules. Bundle only the locked library, never the composition.
const library = three ? (await require("esbuild").build({
    stdin: { contents: 'export * from "three";', resolveDir: tools },
    bundle: true, platform: "browser", format: "iife", globalName: "THREE", write: false,
})).outputFiles[0].text : "";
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
    if (three) {
        const backend = await page.evaluate(() => {
            const gl = document.createElement("canvas").getContext("webgl2");
            if (!gl) return null;
            const debug = gl.getExtension("WEBGL_debug_renderer_info");
            const name = debug ? gl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : "";
            gl.getExtension("WEBGL_lose_context")?.loseContext();
            if (/SwiftShader|llvmpipe|software|WARP|Basic Render/i.test(name)) return "software";
            if (/NVIDIA|AMD|Intel|Apple|Radeon/i.test(name)) return "hardware";
            return "unknown";
        });
        await writeFile(resolve(output, "webgl.json"), JSON.stringify(backend));
        if (!backend) throw Error("WebGL 2 unavailable");
    }
    const gsap = await readFile(require.resolve("gsap/dist/gsap.min.js"), "utf8");
    await page.setContent(`<!doctype html><meta charset="UTF-8">
        <meta http-equiv="Content-Security-Policy" content="${policy}">
        <style>body{margin:0;overflow:hidden}</style>
        <script>document.addEventListener("securitypolicyviolation",()=>window.blocked=true);
        window.__timelines={};window.sisu={width:${width},height:${height},frames:${frames},fps:30,tracking:${!!targets}};</script>
        ${three ? `<script>${library}</script>` : ""}
        <script>${gsap}</script>${html}`);
    await page.addScriptTag({path: resolve(tools, "node_modules/hyperframes/dist/hyperframe.runtime.iife.js")});
    await page.waitForFunction(() => window.__playerReady, { timeout: 10000 });
    const valid = await page.evaluate(async () => {
        await document.fonts.ready;
        await Promise.all([...document.images].map(img => img.decode()));
        const root = document.querySelector("[data-composition-id]");
        if (window.sisu.tracking && typeof window.sisu.draw !== "function") return false;
        return root && +root.dataset.width === innerWidth && +root.dataset.height === innerHeight &&
            +root.dataset.fps === 30 && Math.round(window.__player.getDuration()*30) === sisu.frames;
    });
    if (!valid) throw Error("Invalid composition dimensions, rate or duration");
    const client = await page.createCDPSession();
    await client.send("Emulation.setDefaultBackgroundColorOverride", {color: {r:0,g:0,b:0,a:0}});
    const first = targets?.find(Boolean);
    const initialArea = first ? first[2]*first[3] : 1;
    for (let frame = 0; frame < frames; frame++) {
        const box = targets?.[frame];
        const target = box ? {
            x:box[0]*width, y:box[1]*height, width:box[2]*width, height:box[3]*height,
            scale:Math.sqrt(box[2]*box[3]/initialArea),
        } : null;
        const ready = await page.evaluate(async (n, target) => {
            await window.__player.renderSeek(n/30);
            await window.sisu.draw?.({frame:n, time:n/30, target});
            return !window.blocked && Math.round(window.__player.getTime()*30) === n;
        }, frame, target);
        if (!ready || failed || page.isClosed()) throw Error("Blocked asset, script error or missed frame");
        const {data} = await client.send("Page.captureScreenshot", {format:"png", optimizeForSpeed:true});
        await writeFile(resolve(output, String(frame).padStart(4,"0")+".png"), data, "base64");
    }
} finally {
    await browser.close();
}

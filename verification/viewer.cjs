// Run after make showcase with the Playwright Node package and local Chromium.
const {chromium} = require("playwright");
const {readFileSync} = require("node:fs");
const {resolve} = require("node:path");
const assert = require("node:assert/strict");
(async function () {
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM || "/usr/bin/chromium",headless:true});
  try {
    for (const width of [1366,390]) {
      const p=await browser.newPage({viewport:{width,height:930}});
      const errors=[];
      p.on("pageerror",e=>errors.push(String(e)));
      await p.setContent(readFileSync(resolve("dist/vision-platform.html"),"utf8"));
      await p.locator("#image").evaluate(el=>el.decode());
      if (process.env.SCREENSHOT) await p.screenshot({path:process.env.SCREENSHOT+width+".png",fullPage:true});
      assert.equal(await p.locator("#stat").innerText(),"114");
      await p.locator("#choices button").last().click();
      assert.equal(await p.locator("#stat").innerText(),"114");
      for (const [t,a,count] of [[127,1,179],[192,1,268],[255,1,0],[0,1,3]]) {
        await p.locator("#minimum").fill(String(a));
        await p.locator("#threshold").fill(String(t));
        assert.equal(await p.locator("#stat").innerText(),String(count));
      }
      for (const tab of await p.locator("#tabs button").all()) {
        await tab.click();
        assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
        for (const v of await p.locator("#choices button").all()) {
          await v.click();
          if(await p.locator("#image").isVisible()) await p.locator("#image").evaluate(el=>el.decode());
        }
      }
      assert.deepEqual(errors,[]);
      console.log("Verified all five panels, four threshold checks and responsive layout at",width);
      await p.close();
    }
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});

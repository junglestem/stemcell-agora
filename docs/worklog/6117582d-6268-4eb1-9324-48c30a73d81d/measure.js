const { chromium } = require('/home/charlie/.local/share/mise/installs/playwright/latest/node_modules/playwright');
const [,, label, url, outdir] = process.argv;
(async () => {
  const b = await chromium.launch();
  const res = [];
  for (const theme of ['dark','light']) for (const [vw,vh] of [[1440,900],[390,844]]) {
    const ctx = await b.newContext({ viewport:{width:vw,height:vh}, colorScheme:theme, deviceScaleFactor:1 });
    const p = await ctx.newPage();
    await p.goto(url, {waitUntil:'networkidle', timeout:90000});
    await p.evaluate(t => { document.documentElement.dataset.theme = t; }, theme);
    await p.waitForTimeout(500);
    const m = await p.evaluate(() => {
      const r = e => { if(!e) return null; const b=e.getBoundingClientRect(); return {x:+b.x.toFixed(2),y:+b.y.toFixed(2),w:+b.width.toFixed(2),h:+b.height.toFixed(2)}; };
      const card = document.querySelector('.login-card');
      const form = card.querySelector('form.login');
      const inputs = [...form.querySelectorAll('input:not([type=hidden])')];
      const btn = form.querySelector('button');
      const cs = getComputedStyle(card);
      const br = card.querySelector('.login-branding');
      const aside = card.querySelector(':scope > .login-aside, .login-aside');
      return { rootFont:getComputedStyle(document.documentElement).fontSize, cardFont:cs.fontSize, bodyFont:getComputedStyle(document.body).fontSize,
        card:r(card), pad:[cs.paddingTop,cs.paddingRight,cs.paddingBottom,cs.paddingLeft], border:cs.borderTopWidth, maxW:cs.maxWidth,
        branding:r(br), brandingMB:getComputedStyle(br).marginBottom, logo:r([...card.querySelectorAll('.login-logo')].find(e=>getComputedStyle(e).display!=='none')), form:r(form), formGap:getComputedStyle(form).rowGap,
        inputs:inputs.map(r), inputFont:getComputedStyle(inputs[0]).fontSize, inputLH:getComputedStyle(inputs[0]).lineHeight, button:r(btn), btnFont:getComputedStyle(btn).fontSize, btnLH:getComputedStyle(btn).lineHeight,
        aside:r(aside), asideMT:aside&&getComputedStyle(aside).marginTop, asideFont:aside&&getComputedStyle(aside).fontSize,
        children:[...card.children].map(c=>({cls:c.className||c.tagName,...r(c)})), viewport:[innerWidth,innerHeight], docW:document.documentElement.clientWidth };
    });
    const f = `${outdir}/${label}-${theme}-${vw}.png`;
    await p.screenshot({path:f});
    res.push({theme,vw,m,f});
    await ctx.close();
  }
  console.log(JSON.stringify(res,null,1));
  await b.close();
})();

#!/usr/bin/env node
// 真浏览器冒烟：headless Chrome + CDP。任一页面有 JS 异常或断言不过 → 退出码 1。
// 用法: node smoke.mjs [BASE] [PROJ] [SETTLE_MS]
import {spawn} from "node:child_process";
import {mkdtempSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";

const BASE = process.argv[2] || "http://localhost:8800";
const PROJ = process.argv[3] || "p004";
const SETTLE = +(process.argv[4] || 2500);
const CHROME = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Chromium.app/Contents/MacOS/Chromium"].find(p => {try{require("fs").accessSync(p)}catch(e){return false};return true});
const fs = await import("node:fs");
const chrome = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome","/Applications/Chromium.app/Contents/MacOS/Chromium"].find(p=>fs.existsSync(p));
if (!chrome) { console.log("  \x1b[33m⚠ 没找到 Chrome/Chromium，跳过浏览器冒烟\x1b[0m"); process.exit(0); }

const HANDLER_PROBE = `(()=>{const names=new Set();
 document.querySelectorAll('[onclick],[onchange],[oninput]').forEach(el=>{for(const a of ['onclick','onchange','oninput']){const v=el.getAttribute(a);if(!v)continue;
  for(const m of v.matchAll(/(?:^|[^\\w$.\\)\\]])\\s*([A-Za-z_$][\\w$]*)\\s*\\(/g)) names.add(m[1]);}});
 const deny=new Set(['if','for','while','switch','catch','return','typeof','function','do','then','catch','finally','call','apply','bind','json','text','blob','number','string','boolean','value','alert','confirm','parseInt','parseFloat','isNaN','encodeURIComponent','decodeURIComponent','Math','JSON','Number','String','Array','Object','Set','Map','Date','Promise','require','split','join','map','filter','forEach','push','pop','sort','slice','splice','includes','indexOf','lastIndexOf','trim','replace','replaceAll','test','match','matchAll','toFixed','toString','toLowerCase','toUpperCase','padStart','padEnd','startsWith','endsWith','concat','reduce','some','every','find','findIndex','reverse','keys','entries','values','has','add','delete','clear','get','set','format','now','abs','min','max','pow','round','floor','ceil','sqrt','log','sign','scrollTo','scrollBy','focus','blur','click','select','scrollIntoView','addEventListener','removeEventListener','preventDefault','stopPropagation','querySelector','querySelectorAll','closest','getAttribute','setAttribute','removeAttribute','classList','style','appendChild','append','prepend','insertBefore','removeChild','remove','dispatchEvent','contains','toggle','item','rect','from','of','isArray','stringify','parse','assign','freeze','entries','localeCompare','normalize','charAt','charCodeAt','substring','substr','repeat','split','matchMedia','requestAnimationFrame','setTimeout','setInterval','clearTimeout','clearInterval','location','navigator','screen','history','localStorage','sessionStorage','fetch','open','close','print','reload','assign_']);
 // 用 new Function 在全局作用域里查：const/let 定义的顶层函数（如 $）不挂在 window 上，typeof window[n] 会误报
 const exists=n=>{try{return (new Function('return typeof '+n))()==='function'}catch(e){return true}};
 const miss=[...names].filter(n=>!deny.has(n)&&!exists(n));
 /* 图标引用完整性：<use href="#i-x"> 必须在 sprite 里有对应 symbol（写错 id 会静默变成空白，肉眼最难发现） */
 const bad=[...document.querySelectorAll('.ic use')].map(u=>u.getAttribute('href')||'')
   .filter(h=>h&&!document.querySelector('#icspr '+h.replace(/([^.a-zA-Z0-9_-])/g,'\\$1')));
 const lost=[...new Set(bad)];
 /* 可访问名：纯图标按钮很容易变成"无名按钮"（本次就因此从 100 掉到 93） */
 const anon=[...document.querySelectorAll("button")].filter(b=>{
   const txt=(b.textContent||"").replace(/\s+/g,"").trim();
   return !txt && !(b.getAttribute("aria-label")||"").trim() && !(b.getAttribute("title")||"").trim();}).length;
 return {内联处理器:names.size, 未定义处理器:miss, 图标引用数:document.querySelectorAll('.ic use').length, 失效图标:lost, 无名按钮数:anon});})()`;

const PAGES = [
  ["① 内容理解", `${BASE}/?project=${PROJ}`, `({
     无JS异常:true,
     场数:(typeof D!=='undefined'&&D&&D.scenes)?D.scenes.length:'D 未就绪',
     状态芯片:(document.getElementById('gchip')||{}).textContent||'(空)',
     生成按钮:(document.getElementById('gbtn')||{}).textContent||'缺 #gbtn',
     工具栏:!!document.querySelector('.pvbar,.ltabs'),
     场块数:document.querySelectorAll('.sc').length,
     懒渲染:getComputedStyle(document.querySelector('.sc')||document.body).contentVisibility})`],
  ["② 解说稿", `${BASE}/step2?project=${PROJ}`, `({
     风格选项:document.querySelectorAll('#genstyle option').length,
     模型选项:document.querySelectorAll('#genmodel option').length,
     已选风格:genstyle.value||'(空)', 已选模型:genmodel.value||'(空)',
     上传可点:upbtn.disabled===false, 编辑可点:ebtn.disabled===false,
     生成按钮:genbtn.textContent})`],
  ["③ 视频合成", `${BASE}/step3?project=${PROJ}`, `({步骤条:(document.querySelector('.step')||{}).innerText?.replace(/\\s+/g,' ').slice(0,40)||'缺步骤条'})`],
  ["材料上传", `${BASE}/upload?project=${PROJ}`, `({标题:document.title||'(空)'})`],
  ["项目列表", `${BASE}/projects?project=${PROJ}`, `({项目数:document.querySelectorAll('.card,[data-pid],.proj').length})`],
  ["分镜墙", `${BASE}/fenjing?project=${PROJ}`, `({卡片数:document.querySelectorAll('.shot-card').length, 网格:document.querySelectorAll('.shots-grid').length, 统计:(document.getElementById('stats')||{}).textContent.slice(0,30), 有图:document.querySelectorAll('.shot-card img').length})`],
];
// 每页的硬断言：返回 [名称, 通过条件表达式]
const RULES = {
  "① 内容理解": [["场数可读", "typeof v['场数']==='number'"], ["状态芯片非空", "v['状态芯片']!==''"], ["生成按钮存在", "String(v['生成按钮']).includes('生成')"],
      ["场块数与数据一致", "v['场块数']>0 && v['场块数']===v['场数']"], ["屏外场块已懒渲染", "v['懒渲染']==='auto'"]],
  "② 解说稿":   [["风格下拉有选项", "v['风格选项']>0"], ["模型下拉有选项", "v['模型选项']>0"], ["上传按钮可点", "v['上传可点']===true"], ["编辑按钮可点", "v['编辑可点']===true"], ["一键生成按钮存在", "String(v['生成按钮']).includes('一键生成')"]],
  "③ 视频合成": [["步骤条含视频合成", "String(v['步骤条']).includes('视频合成')"]],
  "材料上传":   [], "项目列表": [],
  "分镜墙":     [["镜头卡片已渲染","v['卡片数']>300"],["平铺单网格","v['网格']===1"],["统计条有内容","String(v['统计']).indexOf('镜头')>=0"]],
};

const port = 9400 + Math.floor(Math.random()*300);
const prof = mkdtempSync(join(tmpdir(), "webcheck-"));
const child = spawn(chrome, ["--headless=new","--disable-gpu","--no-sandbox",`--remote-debugging-port=${port}`,`--user-data-dir=${prof}`,"about:blank"], {stdio:"ignore"});
const B = `http://127.0.0.1:${port}`;
const sleep = ms => new Promise(r=>setTimeout(r,ms));
let up=false;
for (let i=0;i<60;i++){ try{ await fetch(B+"/json/version"); up=true; break; }catch(e){ await sleep(300);} }
if (!up){ console.log("  \x1b[31m✗ Chrome 调试端口未就绪\x1b[0m"); child.kill("SIGKILL"); process.exit(1); }

let FAIL=0; let res0;
for (const [name,url,expr] of PAGES){
  const t = await (await fetch(B+"/json/new?"+encodeURIComponent(url),{method:"PUT"})).json();
  const res = await new Promise(resolve=>{
    const ws=new WebSocket(t.webSocketDebuggerUrl); let id=0; const pend=new Map(); const errs=[]; let done=false;
    const send=(m,p={})=>new Promise(r=>{const i=++id;pend.set(i,r);ws.send(JSON.stringify({id:i,method:m,params:p}))});
    ws.onmessage=async e=>{const d=JSON.parse(e.data);
      if(d.id&&pend.has(d.id)){pend.get(d.id)(d.result);pend.delete(d.id)}
      if(d.method==="Runtime.exceptionThrown")errs.push(String(d.params.exceptionDetails?.exception?.description||d.params.exceptionDetails?.text||"异常").split("\n")[0].slice(0,140));
      if(d.method==="Page.loadEventFired"&&!done){done=true; await sleep(SETTLE);
        const v=await send("Runtime.evaluate",{returnByValue:true,expression:`(()=>{try{return ${expr}}catch(e){return {"求值异常":String(e).slice(0,80)}}})()`});
        const h=await send("Runtime.evaluate",{returnByValue:true,expression:HANDLER_PROBE});
        const hv=h.result?.value||{}; if(hv['未定义处理器']&&hv['未定义处理器'].length){res0=hv['未定义处理器'];}
        resolve({val:v.result?.value,errs});}};
    ws.onerror=()=>resolve({val:null,errs:["WebSocket 连接失败"]});
    ws.onopen=async()=>{await send("Runtime.enable");await send("Page.enable");await send("Page.navigate",{url})};
    setTimeout(()=>resolve({val:null,errs:["超时：页面未在 30s 内完成加载"]}),30000);
  });
  const v=res.val||{}; const bad=[...res.errs];
  if(typeof res0!=="undefined"&&res0){ for(const m of res0) bad.push("内联事件指向不存在的函数："+m+"()（点了没反应）"); res0=undefined; }
  for (const [rn,cond] of (RULES[name]||[])) { try{ if(!eval(cond)) bad.push("断言失败："+rn); }catch(e){ bad.push("断言报错："+rn); } }
  if (typeof res0!=="undefined"&&res0){ for(const m of res0) bad.push("内联事件指向不存在的函数："+m+"()（点了没反应）"); res0=undefined; }
  if (Array.isArray(v['失效图标'])&&v['失效图标'].length) bad.push("sprite 里缺这些图标符号："+v['失效图标'].join(","));
  if (v['无名按钮数']>0) bad.push("有 "+v['无名按钮数']+" 个按钮没有可访问名（屏幕阅读器会念成\"按钮\"）");
  if (v['图标引用数']>0 && v['失效图标']===undefined) bad.push("图标检查未生效");
  if (bad.length){ FAIL=1; console.log(`  \x1b[31m✗ ${name}\x1b[0m  ${JSON.stringify(v)}`); bad.forEach(b=>console.log(`      · ${b}`)); }
  else console.log(`  \x1b[32m✓ ${name}\x1b[0m  ${JSON.stringify(v)}`);
  try{ await fetch(B+"/json/close/"+t.id); }catch(e){}
}
child.kill("SIGKILL");
process.exit(FAIL);

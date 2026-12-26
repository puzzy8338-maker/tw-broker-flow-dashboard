const {test}=require("node:test"),assert=require("node:assert/strict"),A=require("../docs/analysis.js"),F=require("../docs/xlsx.js");
test("aggregate weighted rate and preserve branch case",()=>{
 const stats={"20261223":{rows:3,brokers:[["989F","B",2,1,1],["989f","B",1,0,0]]},"20261224":{rows:2,brokers:[["989F","B",1,1,0],["989f","S",0,0,1]]}};
 const out=A.aggregate(stats,"20261223","20261224",{},0);
 assert.deepEqual(out.summary.B,{n:4,h:2,p:1});
 assert.equal(out.B[0].code,"989F");assert.equal(out.B[0].win,2/3);assert.equal(out.S[0].win,null);
});
test("fixed uploaded winner and thresholds",()=>{
 const sets=A.winnerSets({"買超":[["券商分點代號","win_rate","n_trades"],["元大(989F)","50%",10],["元大(989f)","49%",10]],"賣超":[["券商分點代號","win_rate"],["元大(989f)",".60"]]},.5,0);
 assert.deepEqual([...sets.B],["989F"]);assert.deepEqual([...sets.S],["989f"]);
 const csv=[["date","方向","股票代碼","股票","券商分點代號","金額估算"],["20261224","買超","0050","元大台灣50","989F","12000"],["20261224","買超","0050","元大台灣50","989f","12000"]];
 const result=A.previewRank(csv,"20261224",sets,{},{});assert.equal(result.B[0][2],1);assert.equal(result.B[0][0],"0050");assert.equal(result.B[0][4],null);
});
test("XLSX zipped XML and CSV",async()=>{
 const data=F.xlsx([{name:"買超",rows:[["券商分點代號","win_rate"],["989F",.5]],percentCols:[1]}]);
 const zip=F.zipNames(data);assert(zip.entries.has("xl/workbook.xml"));
 const xml=new TextDecoder().decode(await F.unzipEntry(zip,"xl/worksheets/sheet1.xml"));assert(xml.includes("989F")&&xml.includes("<v>0.5</v>"));
 assert.deepEqual(F.parseCSV('\uFEFFa,"b,b"\r\n1,"a""b"'),[["a","b,b"],["1",'a"b']]);
});

test("editable min winrate selects inclusive thresholds, including zero matches",()=>{
 const workbook={"買超":[["券商分點代號","win_rate","n_trades"],["989F",.5,10],["989f","60%",10]],"賣超":[["券商分點代號","win_rate","n_trades"],["989F","75%",10],["989f",.4,10]]};
 assert.equal(A.minRatePercent("50"),.5);assert.equal(A.minRatePercent("62.5"),.625);
 for (const invalid of ["", "-0.1", "100.1", "foo", Infinity])assert.throws(()=>A.minRatePercent(invalid));
 assert.deepEqual([...A.winnerSets(workbook,A.minRatePercent("50")).B],["989F","989f"]);
 assert.deepEqual([...A.winnerSets(workbook,A.minRatePercent("60")).B],["989f"]);
 assert.equal(A.winnerSets(workbook,A.minRatePercent("100")).B.size,0);
 assert.equal(A.winnerSets(workbook,A.minRatePercent("0")).S.size,2);
 const csv=[["date","方向","股票代碼","股票","券商分點代號","金額估算"],["20261224","買超","0050","元大台灣50","989F","12000"],["20261224","買超","0050","元大台灣50","989f","18000"]];
 const saved={B:[["0050","元大台灣50",2,30000,1000000000,"3.00%","",false]],S:[]};
 const res=A.previewRank(csv,"20261224",A.winnerSets(workbook,.6),{},saved);
 assert.equal(res.B[0][2],1);assert.equal(res.B[0][3],18000);assert.equal(res.B[0][5],"1.80%");assert.equal(saved.B[0][2],2);
});

test("daily rank tabs display only the selected direction and preserve independent pagination",()=>{
 const fs=require("node:fs"),vm=require("node:vm");
 class Element {
  constructor(tag="div",dataset={}){this.tag=tag;this.dataset=dataset;this.children=[];this.value="";this.hidden=false;this.disabled=false;this.textContent="";this.style={};this.attrs={};this.classList={toggle:()=>{}}}
  append(...children){for(const child of children){if(child.tag==="fragment")this.children.push(...child.children);else this.children.push(child)}}
  replaceChildren(...children){this.children=[];this.append(...children)}
  setAttribute(name,value){this.attrs[name]=value}
  focus(){this.focused=true}
 }
 const elements=new Map(),views=["B","S"].map(rview=>new Element("button",{rview}));
 elements.set("rank-tab-B",views[0]);elements.set("rank-tab-S",views[1]);
 const doc={
  getElementById(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id)},
  createElement(tag){return new Element(tag)},createDocumentFragment(){return new Element("fragment")},
  querySelectorAll(sel){return sel==="[data-rview]"?views:[]}
 };
 // Exercise the actual app rendering/event code without performing network loads.
 const source=fs.readFileSync(require.resolve("../docs/app.js"),"utf8").split("\n(async()=>{")[0];
 const html=fs.readFileSync(require.resolve("../docs/index.html"),"utf8");
 for(const side of ["B","S"]){
  for(const id of ["card","total","scroll","body","prev","next","page"])assert.ok(html.includes('id="rank-'+id+'-'+side+'"'),"missing markup "+id+"-"+side);
 }
 const context=vm.createContext({document:doc,BrokerFiles:F,BrokerAnalysis:A,console});
 vm.runInContext(source+'\nrankData={B:Array.from({length:45},(_,i)=>["B"+i,"買超股"+i,1,100,200,"50%","分點甲",false]),S:Array.from({length:41},(_,i)=>["S"+i,"賣超股"+i,1,-100,200,"-50%","分點乙",false])};initEvents();renderRank();',context);
 const el=id=>doc.getElementById(id);
 assert.equal(el("rank-card-B").hidden,false);
 assert.equal(el("rank-card-S").hidden,true);
 assert.equal(views[0].attrs["aria-selected"],"true");
 assert.equal(views[1].attrs["aria-selected"],"false");
 assert.equal(views[0].tabIndex,0);
 assert.equal(views[1].tabIndex,-1);
 assert.equal(el("rank-total-B").textContent,"45 檔");
 assert.equal(el("rank-total-S").textContent,"41 檔");
 assert.equal(el("rank-body-B").children.length,40);
 assert.equal(el("rank-body-S").children.length,40);
 el("rank-next-S").onclick();
 assert.match(el("rank-page-S").textContent,/^2 \/ 2/);
 assert.match(el("rank-page-B").textContent,/^1 \/ 2/);
 assert.equal(el("rank-body-S").children[0].children[0].textContent,"賣超股40");
 views[1].onclick();assert.equal(el("rank-card-B").hidden,true);assert.equal(el("rank-card-S").hidden,false);
 assert.equal(views[1].attrs["aria-selected"],"true");
 assert.equal(views[0].attrs["aria-selected"],"false");
 assert.match(el("rank-page-S").textContent,/^2 \/ 2/);
 views[0].onclick();assert.equal(el("rank-card-B").hidden,false);assert.equal(el("rank-card-S").hidden,true);
 assert.match(el("rank-page-B").textContent,/^1 \/ 2/);
 let prevented=false;views[0].onkeydown({key:"ArrowRight",preventDefault(){prevented=true}});
 assert.equal(prevented,true);assert.equal(views[1].focused,true);
 assert.equal(el("rank-card-B").hidden,true);assert.equal(el("rank-card-S").hidden,false);
 el("rank-search").value="S40";el("rank-search").oninput();
 assert.equal(el("rank-body-S").children[0].children[0].textContent,"賣超股40");
 assert.match(el("rank-body-B").children[0].children[0].textContent,/沒有符合搜尋/);
 assert.match(el("rank-page-S").textContent,/^1 \/ 1/);
});

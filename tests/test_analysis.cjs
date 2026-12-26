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

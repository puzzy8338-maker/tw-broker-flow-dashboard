(function(root){"use strict";
function code(x){let s=String(x??"").trim();return s.match(/\(([0-9A-Za-z]{3,6})\)\s*$/)?.[1]||s}
function rate(x){let s=String(x??"").trim();if(!s)return NaN;let n=Number(s.replace(/%$/,""));return s.endsWith("%")||n>1?n/100:n}
function aggregate(stats,from,to,names={},min=0){
 let m=new Map(),summary={B:{n:0,h:0,p:0},S:{n:0,h:0,p:0}},dates=[],empty=[];
 for(const [day,data] of Object.entries(stats).sort()){
  if(day<from||day>to)continue;
  if(!data.rows){empty.push(day);continue}dates.push(day);
  for(const [c,side,n,h,p] of data.brokers){
   if(!summary[side])continue;
   let x=m.get(side+":"+c)||{code:c,side,n:0,h:0,p:0};x.n+=n;x.h+=h;x.p+=p;m.set(side+":"+c,x);
   summary[side].n+=n;summary[side].h+=h;summary[side].p+=p
  }
 }
 let all=[...m.values()].filter(x=>x.n>=min);
 for(let x of all){x.name=names[x.code]?names[x.code]+"("+x.code+")":x.code;x.win=x.n?x.h/x.n:null}
 const sort=(a,b)=>(b.win??-1)-(a.win??-1)||b.n-a.n||a.code.localeCompare(b.code);
 return {B:all.filter(x=>x.side==="B").sort(sort),S:all.filter(x=>x.side==="S").sort(sort),summary,dates,empty}
}
function minRatePercent(value){
 const s=String(value??"").trim(),n=Number(s);
 if(!s||!Number.isFinite(n)||n<0||n>100)throw Error("最低勝率請輸入 0 至 100% 的數值。");
 return n/100;
}
function winnerSets(wb,minRate=.5,minTrades=0){
 const out={B:new Set(),S:new Set()},aliases=["券商分點代號","券商分點代碼","分點代號","代號","代碼","券商代號","分點"],rates=["win_rate","勝率","winrate","WinRate","WIN_RATE"],trades=["n_trades","交易次數","次數","trades","NTrades","N_TRADES"];
 for(const [name,rows] of Object.entries(wb)){
  let side=name.includes("買")?"B":name.includes("賣")?"S":null;if(!side||!rows.length)continue;
  const header=rows[0].map(x=>String(x??"").trim());
  let ci=header.findIndex(x=>aliases.includes(x)),ri=header.findIndex(x=>rates.includes(x)),ni=header.findIndex(x=>trades.includes(x));
  if(ci<0||ri<0)continue;
  for(const row of rows.slice(1)){let c=code(row[ci]),wr=rate(row[ri]),n=Number(row[ni]||0);if(/^[0-9A-Za-z]{3,6}$/.test(c)&&Number.isFinite(wr)&&wr>=minRate&&wr<=1&&n>=minTrades)out[side].add(c)}
 }return out
}
function previewRank(csv,day,winners,names,existing,base=10000){
 const h=csv[0]||[],c=(r,name)=>r[h.indexOf(name)],groups={B:new Map(),S:new Map()};
 const turnover={};
 for(let side of ["B","S"])for(let row of existing[side]||[])if(Number(row[4])>0)turnover[row[0]]=Number(row[4]);
 for(let r of csv.slice(1)){
  if(c(r,"date")!==day)continue;
  let side=c(r,"方向")==="買超"?"B":c(r,"方向")==="賣超"?"S":null,bc=code(c(r,"券商分點代號")),stock=String(c(r,"股票代碼")??""),amt=Number(String(c(r,"金額估算")??"").replaceAll(",",""));
  if(!side||!winners[side].has(bc)||!stock||!Number.isFinite(amt)||Math.abs(amt)<((bc==="9268"||bc.endsWith("0"))?100000:base))continue;
  let group=groups[side].get(stock)||{stock,label:c(r,"股票"),n:0,amount:0,brokers:new Set()};group.n++;group.amount+=amt;group.brokers.add(names[bc]?names[bc]+"("+bc+")":bc);groups[side].set(stock,group)
 }
 let out={B:[],S:[]};
 for(let side of ["B","S"])out[side]=[...groups[side].values()].sort((a,b)=>b.n-a.n||a.stock.localeCompare(b.stock)).map(g=>[g.stock,g.label,g.n,g.amount,turnover[g.stock]??null,turnover[g.stock]?(g.amount*1000/turnover[g.stock]*100).toFixed(2)+"%":"",[...g.brokers].sort().join("、"),false]);
 return out;
}
const api={aggregate,winnerSets,previewRank,code,rate,minRatePercent};if(typeof module!=="undefined")module.exports=api;else root.BrokerAnalysis=api;
})(typeof window!=="undefined"?window:globalThis);

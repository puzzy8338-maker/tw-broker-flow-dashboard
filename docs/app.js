"use strict";
const F=BrokerFiles,A=BrokerAnalysis,$=id=>document.getElementById(id);
const fmt=new Intl.NumberFormat("zh-TW",{maximumFractionDigits:2}),integer=n=>fmt.format(n??0);
const dayFmt=d=>d?d.slice(0,4)+"-"+d.slice(4,6)+"-"+d.slice(6,8):"—",undash=d=>d.replaceAll("-","");
const tpToday=()=>new Intl.DateTimeFormat("sv-SE",{timeZone:"Asia/Taipei",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date()).replaceAll("-","");
let idx,names={},rankData={B:[],S:[]},originalRank={B:[],S:[]},rankView="B",rankPages={B:0,S:0},summarySide="B",summaryPage=0,summary=null,summaryRange=null,preview=null,previewName="",rankToken=0;
let gzipCache=new Map(),zipCache=new Map();
let uploadedWorkbook=null,uploadedName="",fixedWorkbook=null,fixedName="config/winner.xlsx",previewRate=null,winnerBusy=false;
const FIXED_CONFIG="https://raw.githubusercontent.com/puzzy8338-maker/tw-broker-flow-dashboard/main/config/";
function winnerDefault(){return Number.isFinite(idx?.min_winrate)?idx.min_winrate:.5}
function setWinnerBusy(busy){winnerBusy=busy;for(const id of ["rank-min-winrate","apply-winner","winner-upload","reset-winner"])$(id).disabled=busy||!idx}
function winnerSourceText(){const source=uploadedWorkbook?"目前重算名單："+uploadedName+"（本機上傳）":"固定名單："+fixedName; $("winner-config").textContent=source+"；自動更新門檻 "+fmt.format(winnerDefault()*100)+"%，網頁調整僅影響本次重算。"}
function validWorkbook(wb){const all=A.winnerSets(wb,0,0);if(!all.B.size&&!all.S.size)throw Error("XLSX 沒有可用分點或勝率欄位，請使用 broker_summary XLSX（買超／賣超工作表）。");return wb}
async function fetchFixedWinner(){
 if(fixedWorkbook)return fixedWorkbook;
 const response=await fetch(FIXED_CONFIG+"winner.xlsx",{cache:"no-cache",signal:AbortSignal.timeout(20000)});
 if(!response.ok)throw Error("無法讀取 GitHub 固定 Winner XLSX（"+response.status+"），請先上傳 broker_summary XLSX 或稍後重試。");
 const bytes=await response.arrayBuffer();
 const wb=validWorkbook(await F.readXlsx(bytes));
 // Metadata is optional; do not mislabel a newly replaced workbook with stale metadata.
 try{
  const r=await fetch(FIXED_CONFIG+"winner_metadata.json",{cache:"no-cache",signal:AbortSignal.timeout(5000)});
  if(r.ok&&globalThis.crypto?.subtle){let m=await r.json(),hash=[...new Uint8Array(await crypto.subtle.digest("SHA-256",bytes))].map(b=>b.toString(16).padStart(2,"0")).join("");
   if(m.sha256===hash&&m.original_filename)fixedName=m.original_filename}
 }catch{}
 fixedWorkbook=wb;return wb;
}
function activateWinner(wb,name,minRate){
 preview=A.winnerSets(wb,minRate,idx.min_broker_trades);
 previewName=name;previewRate=minRate;
 $("rank-min-winrate").value=String(Number((minRate*100).toFixed(8)));
 $("reset-winner").hidden=false;winnerSourceText();
 return loadRank()
}
async function applyWinner(){
 if(winnerBusy||!idx)return;
 try{
  const minRate=A.minRatePercent($("rank-min-winrate").value);
  setWinnerBusy(true);notice("rank-status","讀取 Winner 名單並重新計算…");
  const wb=uploadedWorkbook||await fetchFixedWinner();
  await activateWinner(wb,uploadedWorkbook?uploadedName:fixedName,minRate);
 }catch(e){notice("rank-status",e.message,true)}finally{setWinnerBusy(false)}
}
function notice(id,msg,err=false){$(id).textContent=msg;$(id).classList.toggle("err",err)}
function countStat(container,items){let el=$(container);el.replaceChildren();for(let [name,val] of items){let s=document.createElement("span"),b=document.createElement("b");b.textContent=val;s.append(b,document.createTextNode(name));el.append(s)}}
async function json(path){let r=await fetch("data/"+path,{cache:"no-cache"});if(!r.ok)throw Error("資料讀取失敗："+path);return r.json()}
async function gz(path){if(!gzipCache.has(path))gzipCache.set(path,(async()=>{let r=await fetch("data/"+path,{cache:"no-cache"});if(!r.ok)throw Error("資料讀取失敗："+path);let a=await r.arrayBuffer();let ds=new Blob([a]).stream().pipeThrough(new DecompressionStream("gzip"));return JSON.parse(await new Response(ds).text())})().catch(e=>{gzipCache.delete(path);throw e}));return gzipCache.get(path)}
async function monthZip(month){if(!zipCache.has(month)){zipCache.clear();zipCache.set(month,(async()=>{let r=await fetch("data/monthly/"+month+".zip",{cache:"no-cache"});if(!r.ok)throw Error("月份資料讀取失敗");return F.zipNames(await r.arrayBuffer())})().catch(e=>{zipCache.delete(month);throw e}))}return zipCache.get(month)}
function download(bytes,name,mime="application/octet-stream"){let url=URL.createObjectURL(new Blob([bytes],{type:mime})),a=document.createElement("a");a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),30000)}
async function dayDownload(day,type){if(!day)throw Error("尚未選擇日期");let name=type==="rank"?"winner_rank_"+day+".xlsx":"trades_"+day+".csv",z=await monthZip(day.slice(0,6));download(await F.unzipEntry(z,name),name,type==="rank"?"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":"text/csv;charset=utf-8")}
function addCell(row,value,cls){let t=document.createElement("td");t.textContent=value??"—";if(cls)t.className=cls;row.append(t);return t}
function emptyTable(id,cols,message){let tr=document.createElement("tr"),td=addCell(tr,message);td.colSpan=cols;td.style.padding="24px";td.style.textAlign="center";$(id).replaceChildren(tr)}
function renderRankSide(side){
 const search=$("rank-search").value.toLowerCase().trim(),all=rankData[side]||[];
 const rows=all.filter(r=>!search||[r[0],r[1],r[6]].some(x=>String(x??"").toLowerCase().includes(search)));
 const pages=Math.max(1,Math.ceil(rows.length/40));
 rankPages[side]=Math.max(0,Math.min(rankPages[side],pages-1));
 $("rank-total-"+side).textContent=integer(all.length)+" 檔";
 $("rank-page-"+side).textContent=(rankPages[side]+1)+" / "+pages+" · "+integer(rows.length)+" 筆";
 $("rank-prev-"+side).disabled=rankPages[side]===0;
 $("rank-next-"+side).disabled=rankPages[side]+1>=pages;
 const body="rank-body-"+side;
 if(!rows.length){emptyTable(body,6,all.length?"沒有符合搜尋條件的股票":"當日沒有符合條件的"+(side==="B"?"買超":"賣超")+"股票");return}
 let frag=document.createDocumentFragment();
 for(let r of rows.slice(rankPages[side]*40,(rankPages[side]+1)*40)){
  let tr=document.createElement("tr");if(r[7])tr.className="spike";
  addCell(tr,r[1]||r[0],"stock");addCell(tr,integer(r[2]),"num "+(side==="B"?"buy":"sell"));addCell(tr,r[3]==null?"—":fmt.format(r[3]),"num");addCell(tr,Number(r[4])>0?fmt.format(r[4]):"—","num");addCell(tr,r[5]||"—","num");addCell(tr,r[6]||"—","brokers");frag.append(tr)
 }
 $(body).replaceChildren(frag);
 $("rank-scroll-"+side).scrollTop=0;
}
function renderRank(){
 for(const side of ["B","S"]){
  const selected=rankView===side,tab=$("rank-tab-"+side);
  $("rank-card-"+side).hidden=!selected;
  tab.classList.toggle("active",selected);
  tab.setAttribute("aria-selected",String(selected));
  tab.tabIndex=selected?0:-1;
  renderRankSide(side);
 }
}
function selectRankTab(side,focus=false){
 if(side!=="B"&&side!=="S")return;
 rankView=side;renderRank();
 if(focus)$("rank-tab-"+side).focus();
}
async function loadRank(){
 let day=$("rank-date").value,token=++rankToken;rankPages={B:0,S:0};$("rank-xlsx").disabled=true;
 if(!day){notice("rank-status","沒有可用排名");renderRank();return}
 notice("rank-status","載入 "+dayFmt(day)+" 資料中…");
 try{
  const rankMonth=idx.days[day]?.rank?await gz("ranks/"+day.slice(0,6)+".json.gz"):{};
  if(token!==rankToken)return;
  originalRank=rankMonth[day]||{B:[],S:[]};rankData=originalRank;
  if(preview){
   if(!idx.days[day]?.trades)throw Error("該日沒有 trades CSV，無法以新門檻重算；可還原歷史排名。");
   let z=await monthZip(day.slice(0,6)),csv=F.parseCSV(new TextDecoder("utf-8").decode(await F.unzipEntry(z,"trades_"+day+".csv")));
   if(token!==rankToken)return;
   rankData=A.previewRank(csv,day,preview,names,originalRank,idx.min_amount_thousand);
   notice("rank-status",dayFmt(day)+" · 重算 "+previewName+" · Min winrate ≥ "+fmt.format(previewRate*100)+"% · 買超名單 "+preview.B.size+" / 賣超名單 "+preview.S.size+"；缺少當日成交金額的股票占比留白。");
   $("rank-xlsx").disabled=false;
  } else {
   let x=idx.days[day],c=idx.coverage?.[day],suffix=c?" · 已驗證分點 "+c.verified+"/"+c.requested+(c.status==="complete"?"":"（部分資料）"):" · 既有歷史排名";
   notice("rank-status",dayFmt(day)+suffix+(x?.rank?"":" · 尚無當日 winner_rank（可上傳 XLSX 預覽）"));
   $("rank-xlsx").disabled=!x?.rank;
  }
  renderRank();
 }catch(e){if(token!==rankToken)return;notice("rank-status",e.message,true);rankData={B:[],S:[]};renderRank()}
}
function renderSummary(){
 if(!summary){emptyTable("summary-body",5,"請先選擇日期並產生報表");$("summary-page").textContent="—";$("summary-prev").disabled=true;$("summary-next").disabled=true;return}
 let q=$("summary-search").value.trim().toLowerCase(),rows=summary[summarySide].filter(x=>!q||x.name.toLowerCase().includes(q)),pages=Math.max(1,Math.ceil(rows.length/40));summaryPage=Math.max(0,Math.min(summaryPage,pages-1));$("summary-page").textContent=(summaryPage+1)+" / "+pages+" · "+rows.length+" 個分點";$("summary-prev").disabled=!summaryPage;$("summary-next").disabled=summaryPage+1>=pages;
 if(!rows.length){emptyTable("summary-body",5,"沒有有效樣本");return}
 let frag=document.createDocumentFragment();for(let x of rows.slice(summaryPage*40,(summaryPage+1)*40)){let tr=document.createElement("tr");addCell(tr,x.name);addCell(tr,integer(x.n),"num");addCell(tr,integer(x.h),"num");addCell(tr,x.win===null?"等待驗證":(x.win*100).toFixed(2)+"%","num "+(summarySide==="B"?"buy":"sell"));addCell(tr,integer(x.p),"num");frag.append(tr)}$("summary-body").replaceChildren(frag)
}
async function generate(){
 let from=undash($("from").value),to=undash($("to").value),min=Math.max(0,Math.floor(Number($("min").value)||0));
 if(!from||!to||from>=to){notice("summary-status","Date From 與 Date To 須至少相隔一天，起日不可晚於迄日。",true);return}
 if(from<idx.first_trade||to>idx.latest_trade){notice("summary-status","請選擇已儲存的歷史資料區間。",true);return}
 $("generate").disabled=true;$("summary-xlsx").disabled=true;notice("summary-status","讀取選定期間的每日統計…");
 try{let months=idx.months.filter(m=>m>=from.slice(0,6)&&m<=to.slice(0,6));let stats={};for(let data of await Promise.all(months.map(m=>gz("stats/"+m+".json.gz"))))Object.assign(stats,data);
 summary=A.aggregate(stats,from,to,names,min);summaryRange={from,to,min};summaryPage=0;let b=summary.summary.B,s=summary.summary.S;
 const sessions=Object.values(idx.calendar?.months||{}).flat().filter(d=>d>=from&&d<=to),present=new Set(summary.dates),missing=sessions.filter(d=>!present.has(d));
 countStat("sum-stats",[["有資料日",summary.dates.length],["買超勝率",b.n?(b.h/b.n*100).toFixed(2)+"%":"—"],["賣超勝率",s.n?(s.h/s.n*100).toFixed(2)+"%":"—"],["待驗證",integer(b.p+s.p)]]);
 notice("summary-status",dayFmt(from)+" ~ "+dayFmt(to)+" · "+summary.dates.length+" 日有資料 · "+integer(b.n+s.n)+" 筆有效樣本 · "+integer(b.p+s.p)+" 筆待驗證不納入分母"+(missing.length?" · 已知缺少交易日 "+missing.length+" 天":sessions.length?"":" · 官方交易日曆尚待更新"));
 $("summary-xlsx").disabled=!summary.dates.length;renderSummary()
 }catch(e){notice("summary-status",e.message,true)}finally{$("generate").disabled=false}
}
function exportSummary(){
 if(!summary||!summaryRange)return;let cols=["券商分點代號","方向","n_trades","n_hits","win_rate","待驗證"];
 const rows=side=>[cols,...summary[side].map(x=>[x.name,side==="B"?"買超":"賣超",x.n,x.h,x.win,x.p])],r=summaryRange,b=summary.summary.B,s=summary.summary.S;
 const notes=[["項目","值"],["Date From",r.from],["Date To",r.to],["有資料日",summary.dates.length],["有效樣本",b.n+s.n],["待驗證樣本",b.p+s.p],["最低有效交易筆數",r.min],["資料日期",summary.dates.join("、")],["說明","缺少隔日行情不計入分母；依原 Colab 最低金額門檻"]];
 download(F.xlsx([{name:"買超",rows:rows("B"),percentCols:[4]},{name:"賣超",rows:rows("S"),percentCols:[4]},{name:"資料區間",rows:notes}]),"broker_summary_"+r.from+"_"+r.to+".xlsx","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
}
function archiveRows(){
 let frag=document.createDocumentFragment();
 for(let m of [...idx.months].reverse()){let v=Object.entries(idx.days).filter(([d])=>d.startsWith(m)).map(([,x])=>x),tr=document.createElement("tr");
 addCell(tr,m.slice(0,4)+"-"+m.slice(4));addCell(tr,v.filter(x=>x.rows>0).length,"num");addCell(tr,v.filter(x=>x.rank).length,"num");addCell(tr,integer(v.reduce((n,x)=>n+(x.pending||0),0)),"num");
 for(let [path,label] of [["monthly/"+m+".zip","更新中 ZIP ↓"],["backup/drive_"+m+".zip","原始 ZIP ↓"]]){let td=addCell(tr,"");if(path.startsWith("backup/")&&!idx.backup_archives?.includes(path.split("/").pop())){td.textContent="—";continue}let a=document.createElement("a");a.href="data/"+path;a.textContent=label;a.download="";td.append(a)}frag.append(tr)}
 $("archives").replaceChildren(frag);let e=$("backup-note");e.replaceChildren(document.createTextNode("Google Drive 原始備份："+integer(idx.backup_files)+" 個檔案 · "+fmt.format(idx.backup_bytes/1e6)+" MB。另有彙總報表／圖表："));let a=document.createElement("a");a.href="data/backup/drive_other.zip";a.textContent="其他原始檔案 ZIP ↓";a.download="";e.append(a)
}
function initEvents(){
 document.querySelectorAll("[data-tab]").forEach(b=>b.onclick=()=>{document.querySelectorAll("[data-tab]").forEach(x=>x.classList.toggle("nav-active",x===b));for(let id of ["rank","summary","archive"])$(id).hidden=id!==b.dataset.tab});
 document.querySelectorAll("[data-rview]").forEach(b=>{
  b.onclick=()=>selectRankTab(b.dataset.rview);
  b.onkeydown=e=>{
   let target;
   if(e.key==="Home")target="B";
   else if(e.key==="End")target="S";
   else if(e.key==="ArrowLeft"||e.key==="ArrowRight")target=b.dataset.rview==="B"?"S":"B";
   else return;
   e.preventDefault();selectRankTab(target,true);
  };
 });
 document.querySelectorAll("[data-sside]").forEach(b=>b.onclick=()=>{summarySide=b.dataset.sside;summaryPage=0;document.querySelectorAll("[data-sside]").forEach(x=>x.classList.toggle("active",x===b));renderSummary()});
 $("rank-date").onchange=loadRank;$("rank-search").oninput=()=>{rankPages={B:0,S:0};renderRank()};
 for(const side of ["B","S"]){$("rank-prev-"+side).onclick=()=>{rankPages[side]--;renderRankSide(side)};$("rank-next-"+side).onclick=()=>{rankPages[side]++;renderRankSide(side)}}
 $("summary-search").oninput=()=>{summaryPage=0;renderSummary()};$("summary-prev").onclick=()=>{summaryPage--;renderSummary()};$("summary-next").onclick=()=>{summaryPage++;renderSummary()};
 $("generate").onclick=generate;$("summary-xlsx").onclick=exportSummary;
 $("rank-xlsx").onclick=async()=>{let d=$("rank-date").value;try{if(preview){let header=["date","方向","股票代碼","股票","次數","累積金額估算(千)","成交金額","高勝率分點占比","券商分點代號"];let sheets=["B","S"].map(s=>({name:s==="B"?"買超":"賣超",rows:[header,...rankData[s].map(r=>[d,s==="B"?"買超":"賣超",...r.slice(0,7)])]}));sheets.push({name:"重算條件",rows:[["項目","值"],["日期",d],["Winner XLSX",previewName],["min_winrate",fmt.format(previewRate*100)+"%"],["min_broker_trades",idx.min_broker_trades],["說明","重算結果，不覆寫歷史排名；缺少成交金額時占比留白"]]});download(F.xlsx(sheets),"winner_rank_"+d+"_min"+Number((previewRate*100).toFixed(8))+"pct.xlsx","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}else await dayDownload(d,"rank")}catch(e){notice("rank-status",e.message,true)}};
 $("apply-winner").onclick=applyWinner;
 $("rank-min-winrate").onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();applyWinner()}};
 $("winner-upload").onchange=async e=>{let file=e.target.files?.[0];if(!file||winnerBusy||!idx)return;try{
  const minRate=A.minRatePercent($("rank-min-winrate").value);
  if(file.size>20*1024*1024)throw Error("XLSX 需小於 20 MB");
  setWinnerBusy(true);notice("rank-status","解析本機 Winner XLSX…");
  let wb=validWorkbook(await F.readXlsx(await file.arrayBuffer()));uploadedWorkbook=wb;uploadedName=file.name;await activateWinner(wb,uploadedName,minRate);
 }catch(e){notice("rank-status",e.message,true);$("winner-upload").value=""}finally{setWinnerBusy(false)}};
 $("reset-winner").onclick=()=>{preview=null;previewName="";previewRate=null;uploadedWorkbook=null;uploadedName="";$("rank-min-winrate").value=String(winnerDefault()*100);$("winner-upload").value="";$("reset-winner").hidden=true;winnerSourceText();loadRank()};
 $("trade-download").onclick=async()=>{try{await dayDownload($("archive-day").value,"trade")}catch(e){notice("archive-status",e.message,true)}};
 $("archive-rank").onclick=async()=>{try{await dayDownload($("archive-day").value,"rank")}catch(e){notice("archive-status",e.message,true)}};
 $("archive-day").onchange=()=>{$("trade-download").disabled=!idx.days[$("archive-day").value]?.trades;$("archive-rank").disabled=!idx.days[$("archive-day").value]?.rank};
}
(async()=>{
 initEvents();renderSummary();
 try{
  [idx,names]=await Promise.all([json("index.json"),json("broker_names.json")]);
  let last;try{last=await json("last_run.json")}catch{last=null}
  const dates=Object.keys(idx.days).sort().reverse(),day=idx.latest_rank||idx.latest_trade,today=tpToday(),trade=idx.days[idx.latest_trade]||{},rank=idx.days[day]||{},all=Object.values(idx.days),sum=(key)=>all.reduce((n,x)=>n+(x[key]||0),0);
  $("latest-trade").textContent=dayFmt(idx.latest_trade);$("latest-rows").textContent=integer(trade.rows)+" 筆成交紀錄";
  $("latest-rank").textContent=dayFmt(idx.latest_rank);$("rank-count").textContent="買超 "+integer(rank.rank_buy)+" / 賣超 "+integer(rank.rank_sell);
  $("resolved").textContent=integer(sum("resolved"));$("pending").textContent=integer(sum("pending"))+" 筆待驗證";
  $("history-days").textContent=all.filter(x=>x.rows>0).length+" 天";$("history-range").textContent=dayFmt(idx.first_trade)+" ~ "+dayFmt(idx.latest_trade);
  $("status").textContent=last?last.status==="ok"?"已更新":"部分資料":"歷史已匯入";$("status").classList.add(last?.status==="partial"?"warn":"ok");$("last").textContent="資料更新 "+String(idx.updated||"").slice(0,16).replace("T"," ")+" (台灣)";
  $("rank-note").textContent=(idx.days[today]?.rank?"今日排名":"當日排名未產生時顯示最新已儲存排名")+" · 以股票獲高勝率分點買／賣超的次數排序。";
  $("rank-min-winrate").value=String(winnerDefault()*100);setWinnerBusy(false);winnerSourceText();
  for(let d of dates){let x=idx.days[d];if(x.rank||x.rows>0){let op=new Option(dayFmt(d)+(x.rank?"":"（尚無排名）"),d);$("rank-date").append(op)}$("archive-day").append(new Option(dayFmt(d),d))}
  $("rank-date").value=idx.days[today]?.rank?today:day;$("archive-day").value=idx.latest_trade;$("archive-day").onchange();$("from").value=dayFmt(idx.first_trade);$("to").value=dayFmt(idx.latest_trade);
  for(let id of ["from","to"]){$(id).min=dayFmt(idx.first_trade);$(id).max=dayFmt(idx.latest_trade)}
  archiveRows();await loadRank()
 }catch(e){notice("rank-status",e.message,true);$("status").textContent="載入失敗";$("status").classList.add("warn")}
})();

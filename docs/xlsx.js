/* Self-contained ZIP / XLSX helpers. Browser does not upload user workbooks. */
(function(root){
"use strict";
const enc=new TextEncoder(),dec=new TextDecoder();
function concat(parts){let size=parts.reduce((n,p)=>n+p.length,0),a=new Uint8Array(size),o=0;for(const p of parts){a.set(p,o);o+=p.length}return a}
function zipNames(a){
  a = a instanceof Uint8Array?a:new Uint8Array(a);
  const v=new DataView(a.buffer,a.byteOffset,a.byteLength);let end=-1;
  for(let i=a.length-22;i>=Math.max(0,a.length-65557);i--)if(v.getUint32(i,true)===0x06054b50 && i+22+v.getUint16(i+20,true)===a.length){end=i;break}
  if(end<0)throw Error("無法讀取 ZIP / XLSX");
  const entries=new Map();let p=v.getUint32(end+16,true),n=v.getUint16(end+10,true);
  for(let i=0;i<n;i++){
    if(p+46>a.length||v.getUint32(p,true)!==0x02014b50)throw Error("ZIP 檔案索引異常");
    let len=v.getUint16(p+28,true),extra=v.getUint16(p+30,true),comment=v.getUint16(p+32,true),name=dec.decode(a.slice(p+46,p+46+len));
    if(entries.has(name))throw Error("ZIP 重複檔名");
    entries.set(name,{method:v.getUint16(p+10,true),compressed:v.getUint32(p+20,true),size:v.getUint32(p+24,true),offset:v.getUint32(p+42,true)});
    p+=46+len+extra+comment;
  }
  return {a,v,entries};
}
async function unzipEntry(zip,name){
  const z=zip.entries?zip:zipNames(zip),e=z.entries.get(name);
  if(!e)throw Error("找不到 "+name);
  if(e.size>100*1024*1024||e.offset+30>z.a.length)throw Error("ZIP 檔案太大或已損壞");
  const o=e.offset;
  if(z.v.getUint32(o,true)!==0x04034b50)throw Error("ZIP 標頭異常");
  const start=o+30+z.v.getUint16(o+26,true)+z.v.getUint16(o+28,true);
  if(start+e.compressed>z.a.length)throw Error("ZIP 檔案不完整");
  const compressed=z.a.slice(start,start+e.compressed);
  let result;
  if(e.method===0)result=compressed;
  else if(e.method===8)result=new Uint8Array(await new Response(new Blob([compressed]).stream().pipeThrough(new DecompressionStream("deflate-raw"))).arrayBuffer());
  else throw Error("不支援 ZIP 壓縮格式");
  if(result.length!==e.size)throw Error("ZIP 解壓縮長度不符");
  return result
}
const table=Uint32Array.from({length:256},(_,i)=>{let c=i;for(let k=0;k<8;k++)c=c&1?0xedb88320^(c>>>1):c>>>1;return c>>>0});
function crc32(a){let c=0xffffffff;for(let b of a)c=table[(c^b)&255]^(c>>>8);return(c^0xffffffff)>>>0}
function zipStore(entries){
 let locals=[],centrals=[],offset=0;
 for(const [path,content] of Object.entries(entries)){
  let name=enc.encode(path),bytes=typeof content==="string"?enc.encode(content):content,crc=crc32(bytes);
  let l=new Uint8Array(30),lv=new DataView(l.buffer);lv.setUint32(0,0x04034b50,true);lv.setUint16(4,20,true);lv.setUint16(6,0x800,true);lv.setUint16(12,33,true);lv.setUint32(14,crc,true);lv.setUint32(18,bytes.length,true);lv.setUint32(22,bytes.length,true);lv.setUint16(26,name.length,true);
  let c=new Uint8Array(46),cv=new DataView(c.buffer);cv.setUint32(0,0x02014b50,true);cv.setUint16(4,20,true);cv.setUint16(6,20,true);cv.setUint16(8,0x800,true);cv.setUint16(14,33,true);cv.setUint32(16,crc,true);cv.setUint32(20,bytes.length,true);cv.setUint32(24,bytes.length,true);cv.setUint16(28,name.length,true);cv.setUint32(42,offset,true);
  locals.push(l,name,bytes);centrals.push(c,name);offset+=l.length+name.length+bytes.length;
 }
 const central=concat(centrals),end=new Uint8Array(22),v=new DataView(end.buffer);v.setUint32(0,0x06054b50,true);v.setUint16(8,Object.keys(entries).length,true);v.setUint16(10,Object.keys(entries).length,true);v.setUint32(12,central.length,true);v.setUint32(16,offset,true);
 return concat([...locals,central,end])
}
function xml(s){return String(s??"").replace(/[\x00-\x08\x0b\x0c\x0e-\x1f]/g,"").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;")}
function col(n){let out="";for(n++;n;n=Math.floor((n-1)/26))out=String.fromCharCode(65+(n-1)%26)+out;return out}
const NS="http://schemas.openxmlformats.org/spreadsheetml/2006/main",REL="http://schemas.openxmlformats.org/officeDocument/2006/relationships",PKG="http://schemas.openxmlformats.org/package/2006/relationships";
const decl='<?xml version="1.0" encoding="UTF-8" standalone="yes"?>';
function xlsx(sheets){
 let entries={}, overrides=[],rels=[],names=[];
 sheets.forEach((sheet,i)=>{
  let n=i+1,path="xl/worksheets/sheet"+n+".xml";
  let rowXml=sheet.rows.map((row,ri)=>'<row r="'+(ri+1)+'">'+row.map((value,ci)=>{
    if(value==null||value==="")return "";
    let pos=col(ci)+(ri+1),style=ri===0?' s="1"':(sheet.percentCols||[]).includes(ci)&&typeof value==="number"?' s="2"':"";
    if(typeof value==="number"&&Number.isFinite(value))return '<c r="'+pos+'"'+style+'><v>'+value+'</v></c>';
    return '<c r="'+pos+'" t="inlineStr"'+style+'><is><t xml:space="preserve">'+xml(value)+'</t></is></c>';
  }).join("")+'</row>').join("");
  entries[path]=decl+'<worksheet xmlns="'+NS+'"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><sheetData>'+rowXml+'</sheetData></worksheet>';
  overrides.push('<Override PartName="/'+path+'" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>');
  rels.push('<Relationship Id="rId'+n+'" Type="'+REL+'/worksheet" Target="worksheets/sheet'+n+'.xml"/>');
  names.push('<sheet name="'+xml(sheet.name)+'" sheetId="'+n+'" r:id="rId'+n+'"/>');
 });
 entries["[Content_Types].xml"]=decl+'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'+overrides.join("")+'</Types>';
 entries["_rels/.rels"]=decl+'<Relationships xmlns="'+PKG+'"><Relationship Id="rId1" Type="'+REL+'/officeDocument" Target="xl/workbook.xml"/></Relationships>';
 entries["xl/workbook.xml"]=decl+'<workbook xmlns="'+NS+'" xmlns:r="'+REL+'"><sheets>'+names.join("")+'</sheets></workbook>';
 entries["xl/_rels/workbook.xml.rels"]=decl+'<Relationships xmlns="'+PKG+'">'+rels.join("")+'<Relationship Id="rIdStyles" Type="'+REL+'/styles" Target="styles.xml"/></Relationships>';
 entries["xl/styles.xml"]=decl+'<styleSheet xmlns="'+NS+'"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/><color rgb="FFFFFFFF"/></font></fonts><fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF123047"/><bgColor indexed="64"/></patternFill></fill></fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/><xf numFmtId="10" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>';
 return zipStore(entries)
}
function parseXml(text){const d=new DOMParser().parseFromString(text,"application/xml");if(d.getElementsByTagName("parsererror").length)throw Error("XLSX XML 無法解析");return d}
function elements(d,name){return Array.from(d.getElementsByTagNameNS("*",name))}
function normalizePath(path){let parts=[];for(let x of path.split("/")){if(x==="."||!x)continue;if(x==="..")parts.pop();else parts.push(x)}return parts.join("/")}
async function readXlsx(bytes){
 const zip=zipNames(bytes);const get=async(n)=>parseXml(dec.decode(await unzipEntry(zip,n)));
 const wb=await get("xl/workbook.xml"),rels=await get("xl/_rels/workbook.xml.rels");
 let targets={};for(const r of elements(rels,"Relationship")){let t=r.getAttribute("Target");targets[r.getAttribute("Id")]=normalizePath(t.startsWith("/")?t:"xl/"+t)}
 let shared=[];if(zip.entries.has("xl/sharedStrings.xml"))shared=elements(await get("xl/sharedStrings.xml"),"si").map(s=>elements(s,"t").map(t=>t.textContent).join(""));
 let result={};
 for(const sheet of elements(wb,"sheet")){
  const name=sheet.getAttribute("name"),ref=sheet.getAttributeNS(REL,"id")||sheet.getAttribute("r:id");if(!targets[ref])continue;
  let doc=await get(targets[ref]),rows=[];
  for(const row of elements(doc,"row")){
   let values=[];for(const c of elements(row,"c")){
    let a=(c.getAttribute("r")||"").match(/^[A-Z]+/);if(!a)continue;
    let i=0;for(const ch of a[0])i=i*26+ch.charCodeAt(0)-64;i--;
    let v=elements(c,"v")[0]?.textContent??"",t=c.getAttribute("t");
    if(t==="s")v=shared[Number(v)]??"";
    if(t==="inlineStr")v=elements(c,"t").map(x=>x.textContent).join("");
    values[i]=v;
   }rows.push(values)
  }result[name]=rows
 }return result;
}
function parseCSV(text){
 text=text.replace(/^\uFEFF/,"");let rows=[],row=[],v="",q=false;
 for(let i=0;i<text.length;i++){
  let c=text[i];if(q){if(c==='"'){if(text[i+1]==='"'){v+='"';i++}else q=false}else v+=c;continue}
  if(c==='"'&&!v)q=true;else if(c===","){row.push(v);v=""}else if(c==="\r"||c==="\n"){if(c==="\r"&&text[i+1]==="\n")i++;row.push(v);rows.push(row);row=[];v=""}else v+=c;
 }
 if(v||row.length){row.push(v);rows.push(row)}return rows;
}
const api={zipNames,unzipEntry,zipStore,xlsx,readXlsx,parseCSV,crc32};
if(typeof module!=="undefined")module.exports=api;else root.BrokerFiles=api;
})(typeof window!=="undefined"?window:globalThis);

import fs from 'node:fs/promises';
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';
const p=JSON.parse(await fs.readFile(process.argv[2],'utf8'));
const require=createRequire(p.node_modules+'/../historical-runtime.cjs');
const {Workbook,SpreadsheetFile}=await import(pathToFileURL(require.resolve('@oai/artifact-tool')).href);
for(const view of p.views){
 const wb=Workbook.create(),s=wb.worksheets.add(p.sheet);
 const last=view.matrix.length,cols=view.matrix[0].length;
 s.getRangeByIndexes(0,0,last,cols).values=view.matrix.map(r=>r.map(v=>typeof v==='string'&&/^[=+@-]/.test(v)?"'"+v:v));
 s.getRangeByIndexes(0,0,last,cols).format.font={name:'Arial',size:10};
 s.getRangeByIndexes(0,0,last,cols).format.rowHeight=24;
 s.getRangeByIndexes(0,0,1,cols).format.font.bold=true;
 s.getRangeByIndexes(0,0,1,cols).format.fill='#DDEBF7';
 s.getRangeByIndexes(0,0,1,cols).format.rowHeight=35;
 s.getRangeByIndexes(0,0,1,cols).format.wrapText=true;
 for(const c of view.widths)s.getRangeByIndexes(0,c.min-1,last,Math.min(cols,c.max)-c.min+1).format.columnWidth=c.width;
 for(const [cell,formula]of Object.entries(view.formulas))s.getRange(cell).formulas=[['='+formula]];
 for(const col of view.money_cols)s.getRange(col+'2:'+col+last).setNumberFormat('#,##0.0000');
 if(view.kind==='air'){s.getRange('V2:V'+last).setNumberFormat('#,##0');s.getRange('H2:H'+last).setNumberFormat('#,##0');}
 else s.getRange('O2:O'+last).setNumberFormat('0.00%');
 for(const cell of view.pending)s.getRange(cell).format.fill='#FFF2CC';
 s.freezePanes.freezeRows(1);s.showGridLines=false;wb.recalculate();
 const checks=await wb.inspect({kind:'table',range:"'"+p.sheet+"'!H1:R5",tableMaxRows:5,tableMaxCols:11,maxChars:1700});
 const scan=await wb.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\\\?|#NUM!',options:{useRegex:true,maxResults:10},maxChars:2000});
 await fs.writeFile(view.inspect,JSON.stringify({checks:checks.ndjson,errors:scan.ndjson}));
 await(await SpreadsheetFile.exportXlsx(wb)).save(view.authored);
 const png=await wb.render({sheetName:p.sheet,range:view.preview_range,scale:1,format:'png'});
 await fs.writeFile(view.preview,new Uint8Array(await png.arrayBuffer()));
}

import { useEffect, useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { api } from '../../../../services/api';
import type { DocReadResponse, DocExcelModel, DocWordModel, DocPptModel } from '../../../../types';
import { DownloadButton, EditorHeader, type EditorProps } from './editorShared';
import { KIND_COLOR, KIND_ICON } from './fileTypes';

type Draft = Record<string, string>;
type Fields = { draft: Draft; change: (id: string, original: string, value: string) => void };
const tool = 'rounded px-2 py-1 text-xs hover:bg-muted disabled:opacity-40';
const field = 'w-full resize-y rounded border bg-background p-2 text-sm';
const cellKey = (s: number, r: number, c: number) => `${s}:${r}:${c}`;
const message = (e: unknown) => e instanceof Error ? e.message : String(e);

// 仅提交文字和坐标，图片不随保存请求回传。
function changes(model: DocReadResponse, draft: Draft) {
  if (model.kind === 'word') {
    const blocks: object[] = model.doc.blocks.map((b, i) => b.type === 'paragraph'
      ? { type: b.type, index: b.index, text: draft[i] ?? b.text }
      : { type: b.type, index: b.index, rows: b.rows.map((row, r) => row.map((v, c) => draft[cellKey(i,r,c)] ?? v)) });
    if (draft.append) for (const text of draft.append.split('\n')) blocks.push({ type: 'paragraph', text });
    return { blocks };
  }
  if (model.kind === 'excel') return { changes: Object.entries(draft).map(([key, value]) => {
    const [s, row, col] = key.split(':').map(Number);
    return { sheet: model.doc.sheets[s].name, row, col, value };
  }) };
  if (model.kind === 'ppt') return { slides: model.doc.slides.map(({ index, shapes }) => ({
    index, shapes: shapes.map(sh => {
      const key = `${index}:${sh.index}`;
      if (sh.paragraphs && draft[key] !== undefined) return { index: sh.index, paragraphs: draft[key].split('\n') };
      const cells = sh.rows?.flatMap((row, r) => row.flatMap((_, c) => {
        const value = draft[`${key}:${r}:${c}`];
        return value === undefined ? [] : [{ row: r, col: c, value }];
      }));
      return cells?.length ? { index: sh.index, cells } : null;
    }).filter(Boolean),
  })) };
  throw new Error('PDF 仅支持查看');
}

export function OfficeEditor(props: EditorProps) {
  const { tid, doc, root, onClose, reloadKey, dirtyPaths } = props;
  const [model, setModel] = useState<(DocReadResponse & {version: string}) | null>(null);
  const [draft, setDraft] = useState<Draft>({});
  const [editing, edit] = useState(false);
  const [saving, busy] = useState(false);
  const [error, fail] = useState('');
  const [revision, refresh] = useState(0);
  const dirty = Object.keys(draft).length > 0;
  useEffect(() => {
    if (dirtyPaths.has(doc.path)) return;
    let active = true;
    fail(''); setModel(null);
    api.workspace.docRead(tid, doc.path, root || undefined)
      .then(data => { if (active) setModel(data); })
      .catch(e => { if (active) fail(message(e)); });
    return () => { active = false; };
  }, [tid, doc.path, root, reloadKey, revision, dirtyPaths]);
  const change: Fields['change'] = (id, original, value) => {
    const next = { ...draft, [id]: value };
    if (value === original) delete next[id];
    if (Object.keys(next).length) dirtyPaths.add(doc.path); else dirtyPaths.delete(doc.path);
    setDraft(next);
  };
  async function save() {
    if (!model || !dirty || saving) return;
    busy(true); fail('');
    try {
      await api.workspace.docSave(tid, doc.path, { version: model.version, ...changes(model, draft) }, root || undefined);
      dirtyPaths.delete(doc.path); setDraft({}); refresh(n => n + 1);
    } catch (e) { fail(message(e)); } finally { busy(false); }
  }
  const fields = { draft, change, editing };
  return <div className="flex min-w-0 flex-1 flex-col" onKeyDown={e => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') { e.preventDefault(); void save(); }
  }}>
    <EditorHeader doc={doc} icon={KIND_ICON[doc.kind]} color={KIND_COLOR[doc.kind]} onClose={onClose} extra={<>
      {model && model.kind !== 'pdf' && <>
        <button className={tool} onClick={() => edit(!editing)}>{editing ? '预览' : '编辑'}</button>
        <button className={`${tool} text-primary`} disabled={!dirty || saving} onClick={save}>{saving ? '保存中…' : dirty ? '保存 *' : '保存'}</button>
      </>}
      <DownloadButton {...props} />
    </>} />
    {error && <p role="alert" className="p-3 text-xs text-destructive">{error} {!model && '可下载原文件查看。'}</p>}
    {!model && !error && <Loader2 className="m-auto animate-spin" />}
    {model && <div inert={saving} className="flex min-h-0 flex-1 flex-col">
      {editing && model.kind !== 'pdf' && <p className="border-b px-3 py-1 text-[11px] text-muted-foreground">保存会修改原件，复杂排版可能变化。重要文件请先下载备份。</p>}
      {model.kind === 'word' && <Word data={model.doc} {...fields} />}
      {model.kind === 'excel' && <Excel data={model.doc} {...fields} />}
      {model.kind === 'ppt' && <Slides data={model.doc} {...fields} />}
      {model.kind === 'pdf' && <Pdf {...props} pages={model.doc.pages} />}
    </div>}
  </div>;
}

type View<T> = Fields & { editing: boolean; data: T };
function TextTable({ rows, prefix, editing, draft, change }: Fields & {rows: string[][]; prefix: string; editing: boolean}) {
  return <div className="overflow-auto"><table className="w-full border-collapse text-sm"><tbody>{rows.map((row,r) => <tr key={r}>{row.map((v,c) => {
    const key = `${prefix}:${r}:${c}`;
    return <td key={c} className="border p-1 whitespace-pre-wrap">{editing
      ? <textarea className={`${field} min-w-24 text-foreground`} rows={1} value={draft[key] ?? v} onChange={e => change(key,v,e.target.value)} />
      : draft[key] ?? v}</td>;
  })}</tr>)}</tbody></table></div>;
}

function Word(props: View<DocWordModel>) {
  const { data, editing, draft, change } = props;
  return <div className="flex-1 overflow-auto bg-muted p-4">
    <article className="mx-auto min-h-full max-w-3xl space-y-3 bg-background p-[7%] text-sm leading-7 shadow-sm">
      {data.blocks.map((b,i) => {
        if (b.type === 'table') return <div key={i}><TextTable {...props} prefix={String(i)} rows={b.rows} /></div>;
        return <div key={i} className="whitespace-pre-wrap break-words" style={{ textAlign: b.align === 'center' ? 'center' : b.align === 'right' ? 'right' : 'left' }}>
          {b.list && '• '}
          {editing && !b.images ? <textarea rows={Math.min(12, 1 + Math.floor(b.text.length / 40))} className={field} value={draft[i] ?? b.text} onChange={e => change(String(i),b.text,e.target.value)} />
            : <span className={b.heading == null ? '' : b.heading <= 1 ? 'text-2xl font-bold' : 'text-lg font-semibold'}>
              {draft[i] ?? (b.runs.map(r => r.text).join('') === b.text ? b.runs.map((r,j) => <span key={j} style={{fontWeight:r.bold?'bold':undefined,fontStyle:r.italic?'italic':undefined,textDecoration:r.underline?'underline':undefined}}>{r.text}</span>) : b.text)}
            </span>}
          {b.images?.map((src,j) => <img key={j} src={src} alt="文档插图" className="mx-auto max-w-full" />)}
        </div>;
      })}
      {editing ? <textarea className={field} placeholder="在末尾追加段落，回车分段" value={draft.append ?? ''} onChange={e => change('append','',e.target.value)} />
        : <p className="whitespace-pre-wrap">{draft.append || (!data.blocks.length && '空白文档，点击编辑开始输入。')}</p>}
    </article>
  </div>;
}

function Excel({ data, editing, draft, change }: View<DocExcelModel>) {
  const [s, select] = useState(0);
  const sheet = data.sheets[s];
  if (!sheet) return <p>没有工作表</p>;
  const cols = Math.min(data.maxCols, Math.max(8,sheet.colCount + 1));
  const rows = Math.min(data.maxRows, Math.max(20,sheet.rowCount + 1));
  return <>
    <div className="flex gap-1 overflow-x-auto border-b p-1">{data.sheets.map((item,i) => <button key={i} className={`${tool} whitespace-nowrap ${s===i?'bg-muted font-semibold text-emerald-600':''}`} onClick={() => select(i)}>{item.name}</button>)}</div>
    {sheet.truncated && <p className="p-1 text-xs">仅显示前 {data.maxRows} 行、{data.maxCols} 列，其他单元格不参与编辑。</p>}
    <div className="flex-1 overflow-auto"><table className="border-separate border-spacing-0 text-xs">
      <thead className="sticky top-0 z-10 bg-muted"><tr><th />{Array.from({length:cols},(_,c) => <th className="border-b border-r p-1" key={c}>{c>=26?'A':''}{String.fromCharCode(65+c%26)}</th>)}</tr></thead>
      <tbody>{Array.from({length:rows},(_,r) => <tr key={r}><th className="sticky left-0 border-b bg-muted px-2 font-mono font-normal">{r+1}</th>
        {Array.from({length:cols},(_,c) => {
          const merged = sheet.merges.find(m => m.r1<=r && m.r2>=r && m.c1<=c && m.c2>=c);
          if (merged && (r!==merged.r1 || c!==merged.c1)) return null;
          const cell = sheet.rows[r]?.[c], key = cellKey(s,r,c);
          const original = cell?.f ?? cell?.v ?? '';
          return <td key={c} rowSpan={merged ? Math.min(rows,merged.r2+1)-r : 1} colSpan={merged ? Math.min(cols,merged.c2+1)-c : 1} className={`min-w-28 border-b border-r ${key in draft?'bg-emerald-500/10':''}`}>
            <input className="w-full bg-transparent p-1.5 focus:outline-emerald-600" title={draft[key] ?? original} readOnly={!editing} value={draft[key] ?? (editing ? original : cell?.v ?? '')} onChange={e => change(key,original,e.target.value)} />
          </td>;
        })}</tr>)}</tbody></table></div>
  </>;
}

function Pager({ page, count, go }: {page:number; count:number; go:(n:number)=>void}) {
  return <div className="flex items-center justify-center gap-2 text-xs">
    <button className={tool} disabled={page<=1} onClick={() => go(page-1)}>上一页</button>
    <span className="font-mono">{page} / {count}</span>
    <button className={tool} disabled={page>=count} onClick={() => go(page+1)}>下一页</button>
  </div>;
}

function Slides(props: View<DocPptModel>) {
  const {data,editing,draft,change} = props;
  const [page,go] = useState(1);
  const slide = data.slides[page-1];
  if (!slide) return <p>没有幻灯片</p>;
  return <>
    <Pager page={page} count={data.slides.length} go={go} />
    <div className="flex-1 overflow-auto bg-muted p-3">
      <div className="relative mx-auto max-w-5xl overflow-hidden bg-white text-zinc-900 shadow [container-type:inline-size]" style={{aspectRatio:`${data.width}/${data.height}`}}>
        {slide.shapes.map(sh => {
          const key = `${slide.index}:${sh.index}`;
          return <div key={key} className="absolute overflow-hidden whitespace-pre-wrap break-words text-[2cqw]" style={{left:`${100*sh.x/data.width}%`,top:`${100*sh.y/data.height}%`,width:`${100*sh.w/data.width}%`,height:`${100*sh.h/data.height}%`,backgroundColor:sh.fill?`#${sh.fill}`:undefined}}>
            {sh.src && <img className="size-full object-contain" alt={sh.name} src={sh.src} />}
            {draft[key] ?? sh.paragraphs?.map((p,i) => <p key={i} style={{fontSize:`${(p.size || 18)*1270000/data.width}cqw`,textAlign:p.align==='center'?'center':'left'}}>{p.runs.length ? p.runs.map((r,j) => <span key={j} style={{color:r.color?`#${r.color}`:undefined,fontWeight:r.bold?'bold':undefined,fontStyle:r.italic?'italic':undefined}}>{r.text}</span>) : p.text}</p>)}
            {sh.rows && <TextTable {...props} editing={false} prefix={key} rows={sh.rows} />}
          </div>;
        })}
      </div>
      {editing && slide.shapes.map(sh => {
        const key = `${slide.index}:${sh.index}`;
        const text = sh.paragraphs?.map(p => p.text).join('\n') ?? '';
        return sh.rows ? <div key={key}><TextTable {...props} prefix={key} rows={sh.rows} /></div> : sh.paragraphs && <label key={key} className="mt-3 block text-xs">{sh.name}<textarea className={field} value={draft[key] ?? text} onChange={e => change(key,text,e.target.value)} /></label>;
      })}
    </div>
  </>;
}

function Pdf({tid,doc,root,pages}: EditorProps & {pages:number}) {
  const [page,go] = useState(1);
  const [zoom,scale] = useState(100);
  const [url,setUrl] = useState('');
  const [error,fail] = useState('');
  const pane = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let active = true, current = '';
    setUrl(''); fail(''); pane.current?.scrollTo(0,0);
    api.workspace.pdfPageBlob(tid,doc.path,page,Math.min(2400,zoom*14),root || undefined).then(src => {
      if (!active) return URL.revokeObjectURL(src);
      current = src; setUrl(src);
    }).catch(e => { if (active) fail(message(e)); });
    return () => { active = false; if (current) URL.revokeObjectURL(current); };
  },[tid,doc.path,root,page,zoom]);
  return <>
    <div className="flex flex-wrap items-center justify-center gap-2 text-xs">
      <Pager page={page} count={pages} go={go} />
      <button className={tool} disabled={zoom<=50} onClick={() => scale(zoom-25)}>−</button>{zoom}%
      <button className={tool} disabled={zoom>=300} onClick={() => scale(zoom+25)}>＋</button>
    </div>
    <div ref={pane} className="flex-1 overflow-auto bg-muted p-3">{error || (url ? <img className="mx-auto max-w-none shadow" style={{width:`${zoom}%`}} alt={`第 ${page} 页`} src={url} /> : <Loader2 className="mx-auto animate-spin" />)}</div>
  </>;
}

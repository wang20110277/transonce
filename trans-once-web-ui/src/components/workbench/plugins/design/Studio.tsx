import {useLayoutEffect,useRef,useState} from 'react';
import type {WorkbenchContext} from '../../host/types';
import {download,kinds,parseProject,part,sample,stage,type Mode,type Part,type Project,type Shape} from './stage';

export default function Studio({ctx}:{ctx:WorkbenchContext}) {
  const canvas=useRef<HTMLCanvasElement>(null), view=useRef<ReturnType<typeof stage>|null>(null);
  const [doc,setDoc]=useState(sample), [index,select]=useState(0), [mode,setMode]=useState<Mode>('translate');
  const [time,seek]=useState(0), [busy,setBusy]=useState(false), [failed,fail]=useState(false);
  const cancel=useRef(()=>{});
  const history=useRef<Project[]>([]);
  const current=useRef(doc);
  const p=doc.parts[index];
  function change(next:Project,i=index){
    history.current.push(current.current); if(history.current.length>80) history.current.shift();
    setDoc(next); select(Math.max(0,Math.min(i,next.parts.length-1))); seek(0);
  }
  function patch(i:number,props:Partial<Part>){
    const d=current.current;
    change({...d,parts:d.parts.map((item,n)=>i===n?{...item,...props}:item)},i);
  }
  function toast(message:string){ctx.emit({kind:'toast',message})}
  useLayoutEffect(()=>{
    if(!ctx.active)return;
    try{view.current=stage(canvas.current!,select,patch);fail(false)}catch{fail(true);return}
    return ()=>{cancel.current();view.current?.dispose();view.current=null};
  },[ctx.active]);
  useLayoutEffect(()=>{
    current.current=doc;
    view.current?.sync(doc,index,mode);
  },[doc,index,mode,ctx.active]);
  useLayoutEffect(()=>{view.current?.frame(time,busy||time!==0)},[time,busy,ctx.active,doc,index,mode]);

  function play(record:boolean){
    const v=view.current; if(!v)return;
    let stream:MediaStream|undefined, recorder:MediaRecorder|undefined, id=0, complete=false;
    const chunks:Blob[]=[];
    function stop(){
      cancelAnimationFrame(id);
      if(recorder?.state==='recording')recorder.stop();
      stream?.getTracks().forEach(t=>t.stop()); seek(0);setBusy(false);cancel.current=()=>{};
    }
    cancel.current=stop;
    v.frame(0,true);setBusy(true);seek(0);
    if(record){
      try{
        const mimeType=['video/mp4','video/webm'].find(t=>MediaRecorder.isTypeSupported(t));
        if(!mimeType)throw Error();
        stream=canvas.current!.captureStream(30); recorder=new MediaRecorder(stream,{mimeType});
        recorder.ondataavailable=e=>{if(e.data.size)chunks.push(e.data)};
        recorder.onerror=()=>{complete=false;stop();toast('视频编码失败，请缩小视窗后重试')};
        recorder.onstop=()=>{if(complete){if(chunks.length) download(new Blob(chunks,{type:mimeType}),'转台.'+mimeType.slice(6));else toast('未录制到画面')}};
        recorder.start();
      }catch{stop();v.frame(0,false);toast('当前环境无法录制，请使用支持视频录制的浏览器');return}
    }
    const start=performance.now();
    function tick(){
      const t=(performance.now()-start)/(1000*doc.seconds);
      if(t>=1){complete=true;stop();return}
      seek(t);id=requestAnimationFrame(tick);
    }
    tick();
  }
  const button='rounded px-2 py-1 hover:bg-[#354563] disabled:opacity-40 aria-pressed:bg-[#65c6ca] aria-pressed:text-[#192338]';
  const row='flex items-center flex-wrap gap-1 px-2 py-1.5';
  return <div className="flex h-full w-full min-h-0 flex-col overflow-auto bg-[#192338] text-slate-100 text-xs accent-[#65c6ca] [color-scheme:dark]">
    <fieldset disabled={busy} className={row+' bg-[#10192a]'}>
      <button className={button} onClick={()=>change({...sample,parts:[]},0)}>新建</button>
      <label className={button+' cursor-pointer focus-within:ring'}>打开<input type="file" className="sr-only" accept=".json" onChange={async e=>{
        const file=e.target.files?.[0];e.target.value='';if(!file)return;
        try{if(file.size>500000)throw Error();change(parseProject(await file.text()),0)}catch{toast('请选择有效的设计工程 JSON（不超过 500 KB）')}
      }}/></label>
      <button className={button} onClick={()=>download(new Blob([JSON.stringify(doc,null,2)],{type:'application/json'}),'场景.design.json')}>保存工程</button>
      <button className={button} disabled={!history.current.length} onClick={()=>{setDoc(history.current.pop()!);select(0);seek(0)}}>撤销</button>
      <button className={button} onClick={()=>ctx.emit({kind:'askAgent',prompt:`请按以下三维设计工程结构修改场景，保留字段，几何体可选 ${kinds.join('、')}，旋转单位为度，输出可打开的 scene.design.json。当前工程：${JSON.stringify(doc)}\n我的要求：`})}>交给 Agent</button>
      <button className={button+' ml-auto'} onClick={()=>{view.current?.frame(time,true);canvas.current?.toBlob(b=>b&&download(b,'场景.png'));view.current?.frame(time,time!==0)}} disabled={failed}>PNG</button>
      <button className={button+' text-[#65c6ca]'} disabled={failed} onClick={()=>play(true)}>导出视频</button>
    </fieldset>
    <fieldset disabled={busy||failed} className={row}>
      <select value="" className="bg-[#354563] rounded p-1" disabled={doc.parts.length>=100} onChange={e=>change({...doc,parts:[...doc.parts,part(e.target.value as Shape)]},doc.parts.length)}>
        <option value="" disabled>＋ 添加模型</option>{kinds.map(k=><option key={k}>{k}</option>)}
      </select>
      {(['translate','rotate','scale'] as const).map((m,i)=><button key={m} aria-pressed={mode===m} className={button} onClick={()=>{seek(0);setMode(m)}}>{['移动','旋转','缩放'][i]}</button>)}
      <button className={button} onClick={()=>view.current?.home()}>复位视角</button>
    </fieldset>
    <div className="relative flex-1 min-h-52">
      <canvas className="absolute inset-0 w-full h-full" ref={canvas}/>
      <span className="pointer-events-none absolute bottom-2 left-3 text-slate-300">{failed?'无法启动 WebGL 2，请检查硬件加速':busy?'转台播放中':time?'回到起点可编辑':'拖动旋转视角 · 滚轮缩放 · 点击选中'}</span>
    </div>
    <div className={row+' bg-[#10192a]'}>
      <button disabled={failed} className={button+' text-[#edb477]'} onClick={()=>busy?cancel.current():play(false)}>{busy?'停止':'▶ 转台'}</button>
      <input aria-label="转台进度" className="min-w-14 flex-1" type="range" disabled={busy} value={time} min={0} max={1} step={.001} onChange={e=>seek(+e.target.value)}/>
      <span className="font-mono">{(time*doc.seconds).toFixed(2)}s /</span>
      <select aria-label="时长" className="bg-transparent" disabled={busy} value={doc.seconds} onChange={e=>change({...doc,seconds:+e.target.value})}>{[3,6,10,15].map(s=><option key={s} value={s}>{s}s</option>)}</select>
    </div>
    <fieldset disabled={busy||time!==0} className="p-2 space-y-2 disabled:opacity-50">
      <div className="flex gap-2 items-center flex-wrap">
        <select aria-label="场景对象" className="bg-[#354563] rounded p-1" value={index} onChange={e=>select(+e.target.value)}>
          {!p&&<option>空场景</option>}{doc.parts.map((o,i)=><option value={i} key={i}>{i+1} · {o.kind}</option>)}
        </select>
        {p&&<><input aria-label="材质颜色" className="w-7" type="color" value={p.color} onChange={e=>patch(index,{color:e.target.value})}/>
        <button onClick={()=>change({...doc,parts:doc.parts.filter((_,i)=>i!==index)})}>删除</button></>}
        <label>主光 <input className="w-20 align-middle" type="range" min={0} max={10} step={.1} value={doc.light} onChange={e=>change({...doc,light:+e.target.value})}/></label>
        {p&&(['metal','rough'] as const).map(k=><label key={k}>{k==='metal'?'金属度':'粗糙度'} <input className="w-16 align-middle" type="range" min={0} max={1} step={.01} value={p[k]} onChange={e=>patch(index,{[k]:+e.target.value})}/></label>)}
      </div>
      {p&&(['position','rotation','size'] as const).map((k,n)=><div key={k} className="grid grid-cols-[3rem_repeat(3,1fr)] items-center gap-2">
        {['位置','旋转 °','缩放'][n]}{p[k].map((x,i)=><label key={i} className="flex gap-1 items-center text-slate-300">{'XYZ'[i]}<input type="number" step={n===1?5:.1} className="w-full min-w-0 bg-[#10192a] p-1 rounded font-mono" value={+x.toFixed(3)} onChange={e=>patch(index,{[k]:p[k].map((v,j)=>i===j?+e.target.value:v)})}/></label>)}
      </div>)}
    </fieldset>
  </div>;
}

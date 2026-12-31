import * as T from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { TransformControls } from 'three/addons/controls/TransformControls.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

const shapes = {
  立方体: () => new T.BoxGeometry(), 球体: () => new T.SphereGeometry(.65,48,32),
  圆柱: () => new T.CylinderGeometry(1,1,1,64), 圆环: () => new T.TorusGeometry(.9,.18,32,96),
  环结: () => new T.TorusKnotGeometry(.76,.22,192,32),
};
export type Shape = keyof typeof shapes;
export const kinds = Object.keys(shapes) as Shape[];
export type Mode = 'translate'|'rotate'|'scale';
export function part(kind: Shape, y = 1, color = '#65c6ca', size = [1,1,1]) {
  return {kind,color,size,position:[0,y,0],rotation:[0,0,0],metal:.55,rough:.27};
}
export type Part = ReturnType<typeof part>;
export const sample = {parts:[part('环结',1.65),part('圆柱',.18,'#354563',[1.65,.36,1.65]),part('圆柱',.32,'#edb477',[1.66,.035,1.66])],light:3,seconds:6};
export type Project = typeof sample;
export function parseProject(text:string):Project {
  const doc = JSON.parse(text);
  const between = (v:number,min:number,max:number) => Number.isFinite(v) && v>=min && v<=max;
  if (!between(doc?.light,0,10) || ![3,6,10,15].includes(doc.seconds) || !Array.isArray(doc.parts) || doc.parts.length>100 ||
    !doc.parts.every((p:Part) => kinds.includes(p?.kind) && typeof p.color==='string' && /^#[0-9a-f]{6}$/i.test(p.color) && between(p.metal,0,1) && between(p.rough,0,1) &&
      [p.position,p.rotation,p.size].every(a=>Array.isArray(a) && a.length===3 && a.every(Number.isFinite)))) throw Error('无效的设计工程');
  return doc;
}
export function download(blob:Blob,name:string) {
  const a=document.createElement('a'); a.href=URL.createObjectURL(blob); a.download=name; a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),30000);
}

export function stage(canvas:HTMLCanvasElement, select:(i:number)=>void, update:(i:number,p:Partial<Part>)=>void) {
  const renderer=new T.WebGLRenderer({canvas,antialias:true,preserveDrawingBuffer:true});
  const scene=new T.Scene(), root=new T.Group(), camera=new T.PerspectiveCamera(40,1,.01,500);
  scene.background=new T.Color('#192338');
  const pmrem=new T.PMREMGenerator(renderer), room=new RoomEnvironment();
  const env=pmrem.fromScene(room); scene.environment=env.texture;
  room.dispose(); pmrem.dispose();
  const light=new T.DirectionalLight(0xffeddb,3); light.position.set(3,6,2);
  const grid=new T.GridHelper(30,30,0x658197,0x334259);
  const orbit=new OrbitControls(camera,canvas), tool=new TransformControls(camera,canvas);
  tool.setSize(.7);
  const helper=tool.getHelper(); scene.add(root,light,grid,helper);
  function render(){renderer.render(scene,camera)}
  function home(){camera.position.set(3,3.2,5); orbit.target.set(0,1.35,0); orbit.update(); render()}
  home();
  orbit.addEventListener('change',render); tool.addEventListener('change',render);
  tool.addEventListener('dragging-changed',e=>{orbit.enabled=!e.value});
  tool.addEventListener('mouseUp',()=>{
    const m=tool.object!;
    update(root.children.indexOf(m),{position:m.position.toArray(),rotation:[m.rotation.x,m.rotation.y,m.rotation.z].map(T.MathUtils.radToDeg),size:m.scale.toArray()});
  });
  const ray=new T.Raycaster();
  let down:T.Vector2|undefined;
  canvas.onpointerdown=e=>{down=tool.axis ? undefined : new T.Vector2(e.clientX,e.clientY)};
  canvas.onpointerup=e=>{
    if(!down || down.distanceTo(new T.Vector2(e.clientX,e.clientY))>4) return;
    const rect=canvas.getBoundingClientRect();
    ray.setFromCamera(new T.Vector2(2*e.offsetX/rect.width-1,1-2*e.offsetY/rect.height),camera);
    const hit=ray.intersectObjects(root.children)[0]; if(hit) select(root.children.indexOf(hit.object));
  };
  function resize(){
    const w=canvas.clientWidth,h=canvas.clientHeight; if(!w||!h)return;
    const ratio=Math.min(devicePixelRatio,2); renderer.setSize(2*Math.ceil(w*ratio/2),2*Math.ceil(h*ratio/2),false);
    camera.aspect=w/h; camera.updateProjectionMatrix(); render();
  }
  const observer=new ResizeObserver(resize); observer.observe(canvas); resize();
  const geometries=new Map<Shape,T.BufferGeometry>();
  function trim(length:number){while(root.children.length>length){const m=root.children.at(-1) as T.Mesh<T.BufferGeometry,T.MeshStandardMaterial>; root.remove(m); m.material.dispose()}}
  function sync(doc:Project,index:number,mode:Mode){
    tool.detach(); trim(doc.parts.length); light.intensity=doc.light;
    doc.parts.forEach((p,i)=>{
      if(!geometries.has(p.kind)) geometries.set(p.kind,shapes[p.kind]());
      const geo=geometries.get(p.kind)!;
      const mesh=root.children[i] as T.Mesh<T.BufferGeometry,T.MeshStandardMaterial> || new T.Mesh(geo,new T.MeshStandardMaterial());
      if(!mesh.parent) root.add(mesh);
      mesh.geometry=geo; mesh.material.color.set(p.color); mesh.material.metalness=p.metal; mesh.material.roughness=p.rough;
      mesh.position.fromArray(p.position); mesh.scale.fromArray(p.size);
      mesh.rotation.set(...p.rotation.map(T.MathUtils.degToRad) as [number,number,number]);
    });
    tool.setMode(mode); if(root.children[index]) tool.attach(root.children[index]); render();
  }
  function frame(t:number,clean:boolean){
    root.rotation.y=t*Math.PI*2; grid.visible=helper.visible=tool.enabled=orbit.enabled=!clean; render();
  }
  return {sync,frame,home,root,dispose(){
    observer.disconnect(); canvas.onpointerdown=canvas.onpointerup=null;
    tool.detach(); tool.dispose(); orbit.dispose(); trim(0); geometries.forEach(g=>g.dispose()); grid.dispose(); env.dispose(); renderer.dispose();
  }};
}

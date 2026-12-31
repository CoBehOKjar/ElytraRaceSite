(()=>{
"use strict";

const replay = document.querySelector(".race-replay");
const labels = replay.dataset;
const statusLine = replay.querySelector('[role="status"]');
const panel = replay.querySelector(".replay-content");

async function loadReplay() {
  const response = await fetch(labels.url, {cache:"no-store"});
  if(!response.ok) throw new Error();
  const data = await response.json();
  panel.hidden = false;
  startReplay(data);
  statusLine.hidden = true;
}

loadReplay().catch(() => {
  panel.hidden = true;
  statusLine.textContent = labels.failure;
});

function startReplay(data) {
const $ = id => panel.querySelector("#"+id);
function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}
function svg(tag, attrs = {}, parent) {
  const node = document.createElementNS("http://www.w3.org/2000/svg",tag);
  for (const [k,v] of Object.entries(attrs)) node.setAttribute(k,v);
  parent?.append(node);
  return node;
}
const clamp = (x,lo,hi) => Math.max(lo,Math.min(x,hi));

const pad = n => String(n).padStart(2,"0");
function clock(ticks) {
  const ms = Math.round(ticks*50);
  return pad(Math.floor(ms/60000))+":"+pad(Math.floor(ms/1000)%60)+":"+String(ms%1000).padStart(3,"0");
}
const number = n => n.toLocaleString("ru-RU",{minimumFractionDigits:1, maximumFractionDigits:1});
function upperBound(list, value, key=x=>x) {
  let a=0,b=list.length;
  while(a<b) {
    const m=(a+b)>>1;
    if(key(list[m])<=value) a=m+1; else b=m;
  }
  return a;
}
const players=data.players;
for (const p of players) {
  p.positions=[];
  p.events=[];
}
for (const [x,y,z,id,tick] of data.positions) {
  players[id].positions.push({x,y,z,tick});
}
for (const [firework,death,lap,id,tick] of data.events) {
  for (const [kind,active] of Object.entries({firework,death,lap})) {
    if(active) players[id].events.push({id,tick,kind});
  }
}
data.positions=data.events=null;
const start=Math.min(...players.map(p=>Math.min(p.positions[0].tick,p.events[0]?.tick??Infinity)));
const end=Math.max(...players.map(p=>Math.max(p.positions.at(-1).tick,p.events.at(-1)?.tick??0)));
const ticksPerSecond=20;
function indexAt(p,tick) {
  return clamp(upperBound(p.positions,tick,row=>row.tick)-1,0,p.positions.length-1);
}

function analyse(p) {
  const rows=p.positions;
  const deaths=p.events.filter(e=>e.kind==="death");
  let distance=0, deathIndex=0;
  for(let i=0;i<rows.length;i++){
    const cur=rows[i], prev=rows[i-1];
    cur.jump=false;
    while(deathIndex<deaths.length && deaths[deathIndex].tick<cur.tick){
      cur.jump=true;
      deathIndex++;
    }
    const step=prev&&!cur.jump?Math.hypot(cur.x-prev.x,cur.y-prev.y,cur.z-prev.z):0;
    cur.speed=prev?step*ticksPerSecond/(cur.tick-prev.tick):0;
    cur.distance=distance+=step;
  }
  rows[0].speed=rows[1]?.speed||0;
  const last=Math.max(rows.at(-1).tick,p.events.at(-1)?.tick??0);
  p.laps=[];
  let from=start,fireworks=[];
  function finish(to,complete) {
    const a=indexAt(p,from),b=indexAt(p,to);
    const length=rows[b].distance-rows[a].distance;
    p.laps.push({from,to,duration:to-from,length,fireworks,speed:length*ticksPerSecond/(to-from||1),a,b,complete});
    from=to;
    fireworks=[];
  }
  for(const event of p.events) {
    event.position=rows[indexAt(p,event.tick)];
    event.lap=p.laps.length+1;
    if(event.kind==="firework")fireworks.push(event);
    if(event.kind==="lap" && event.tick>from)finish(event.tick,true);
  }
  // Неполный круг нужен для воспроизведения, но не для рекордов.
  if(from<last || !p.laps.length)finish(last,false);
  const completed=p.laps.filter(l=>l.complete);
  const times=completed.map(l=>l.duration);
  const mean=values=>values.reduce((sum,value)=>sum+value,0)/values.length;
  const average=last>start?distance*ticksPerSecond/(last-start):null;
  p.stats=completed.length
    ? [Math.min(...times),mean(times),Math.max(...times),mean(completed.map(l=>l.fireworks.length)),average,Math.max(...completed.map(l=>l.speed))]
    : [null,null,null,null,average,null];
}
players.forEach(analyse);
const events=players.flatMap(p=>p.events).sort((a,b)=>a.tick-b.tick);
const lapCount=Math.max(...players.map(p=>p.laps.length));
const completedCount=Math.max(...players.map(p=>p.laps.filter(l=>l.complete).length));
const selected=new Set(players.map(p=>p.id));
const chosen=()=>players.filter(p=>selected.has(p.id));
let tick=start, running=false;
const rates=[.125,.25,.5,1,1.5,2,4,8,16];
let rate=3;
function lapAt(p) {
  return Math.min(p.laps.length-1,upperBound(p.laps,tick,l=>l.to));
}
function leader(list) {
  const progress=p=>{
    const i=lapAt(p),l=p.laps[i];
    const distance=p.positions[indexAt(p,tick)].distance-p.positions[l.a].distance;
    return i+(l.length?distance/l.length:0);
  };
  return list.reduce((best,p)=>progress(p)>progress(best)?p:best,list[0]);
}
function face(p) {
  const img=el("span","face mc-head mc-head--small");
  img.setAttribute("aria-hidden","true");
  if(p.head)img.style.setProperty("--skin",'url("'+p.head+'")');
  img.style.setProperty("--team",p.color);
  return img;
}
function identity(p) {
  const item=el("span","identity");
  item.append(face(p),p.name);
  return item;
}

// Карта и две независимые камеры используют одну геометрию трассы.

function trajectoryBounds() {
  let left=Infinity,top=Infinity,right=-Infinity,bottom=-Infinity;
  for(const p of players)for(const {x,z} of p.positions){
    left=Math.min(left,x);right=Math.max(right,x);
    top=Math.min(top,z);bottom=Math.max(bottom,z);
  }
  const margin=Math.max(1,(right-left)*.06,(bottom-top)*.06);
  return {left:left-margin,top:top-margin,width:right-left+margin*2,height:bottom-top+margin*2};
}
const {left,top,width,height,image}=data.track??trajectoryBounds();
function trackPoint(p) {
  return [p.x-left,p.z-top];
}
const paths=image?[]:players.map(p=>{
  const stride=Math.ceil(p.positions.length/2000);
  let move=true,path="";
  p.positions.forEach((point,i)=>{
    if(point.jump)move=true;
    if(i%stride && i!==p.positions.length-1)return;
    path+=(move?"M":"L")+trackPoint(point).join(" ");
    move=false;
  });
  return path;
});
function camera(box,mini) {
  const root=svg("svg",{role:"img","aria-label":mini?labels.zoom:labels.map},box);
  if(image)svg("image",{href:image,width,height,preserveAspectRatio:"none"},root);
  for(const d of paths)svg("path",{d,fill:"none",stroke:"#405662","stroke-width":3,"vector-effect":"non-scaling-stroke"},root);
  const dots=svg("g",{},root);
  const trails=svg("g",{},root);
  const heads=svg("g",{},root);
  const markers=players.map(p=>{
    const trail=svg("polyline",{fill:"none",stroke:p.color,"stroke-linecap":"round","stroke-linejoin":"round",opacity:.9},trails);
    const group=svg("g",{},heads);
    svg("title",{},group).textContent=p.name;
    svg("rect",{x:-.55,y:-.55,width:1.1,height:1.1,fill:p.color,stroke:"#122129","stroke-width":.07},group);
    const head=svg("foreignObject",{x:-14,y:-14,width:28,height:28,transform:"scale(.03)"},group);
    head.append(face(p));
    return {trail,group};
  });
  return {box,root,mini,markers,dots,lastDots:"",zoom:1,cx:width/2,cy:height/2};
}
const mainMap=camera($("track"),false);
function paintMap(cam,list) {
  const w=cam.box.clientWidth,h=cam.box.clientHeight;
  if(!w||!h)return;
  const points=list.map(p=>trackPoint(p.positions[indexAt(p,tick)]));
  const size=cam.mini?21:clamp(w/23,17,31);
  let units=Math.max(width/w,height/h)/cam.zoom;
  if(cam.mini&&points.length) {
    const xs=points.map(pt=>pt[0]),ys=points.map(pt=>pt[1]);
    const left=Math.min(...xs),right=Math.max(...xs),top=Math.min(...ys),bottom=Math.max(...ys);
    cam.cx=(left+right)/2;
    cam.cy=(top+bottom)/2;
    units=Math.max(Math.max(width,height)*.145/w,(right-left)/(w-56),(bottom-top)/(h-56));
  }
  if(cam.mini&&!list.length){cam.cx=width/2;cam.cy=height/2}
  cam.units=units;
  cam.root.setAttribute("viewBox",[cam.cx-w*units/2,cam.cy-h*units/2,w*units,h*units].join(" "));
  const dots=[];
  for(const p of players){
    const {trail,group}=cam.markers[p.id];
    const visible=selected.has(p.id);
    group.style.display=trail.style.display=visible?"":"none";
    if(!visible)continue;
    const i=indexAt(p,tick), row=p.positions[i];
    const [x,y]=trackPoint(row);
    group.setAttribute("transform","translate("+x+" "+y+") scale("+size*units+")");
    const path=[];
    for(let j=i;j>=0&&p.positions[j].tick>tick-29;j--){
      path.push(trackPoint(p.positions[j]).join(","));
      if(p.positions[j].jump)break;
    }
    trail.setAttribute("points",path.join(" "));
    trail.setAttribute("stroke-width",3*units);
    const lap=p.laps[lapAt(p)];
    for(const ev of lap.fireworks)if(ev.tick<=tick)dots.push(ev);
  }
  const signature=units+":"+dots.map(e=>e.id+"-"+e.tick).join(",");
  if(cam.lastDots!==signature){
    cam.lastDots=signature;cam.dots.replaceChildren();
    for(const ev of dots) {
      const [x,y]=trackPoint(ev.position);
      svg("rect",{x:x-3.5*units,y:y-3.5*units,width:7*units,height:7*units,fill:players[ev.id].color,stroke:"#13202b","stroke-width":units},cam.dots);
    }
  }
}
function zoom(factor,dx=0,dy=0) {
  const cam=mainMap,prev=cam.zoom;
  cam.zoom=clamp(cam.zoom*factor,1,12);
  cam.cx+=dx*cam.units*(1-prev/cam.zoom);
  cam.cy+=dy*cam.units*(1-prev/cam.zoom);
  if(cam.zoom===1){cam.cx=width/2;cam.cy=height/2}
  $("scale").textContent=number(cam.zoom)+"×";
  paintMap(cam,chosen());
}
$("plus").onclick=()=>zoom(1.4);
$("minus").onclick=()=>zoom(1/1.4);
$("reset").onclick=()=>zoom(0);
$("track").addEventListener("wheel",e=>{
  e.preventDefault();
  const r=e.currentTarget.getBoundingClientRect();
  zoom(e.deltaY<0?1.18:1/1.18,e.clientX-r.left-r.width/2,e.clientY-r.top-r.height/2);
},{passive:false});
const pointers=new Map();
const separation=()=>{
  const [a,b]=pointers.values();
  return Math.hypot(a.x-b.x,a.y-b.y);
};
mainMap.root.onpointerdown=e=>{
  if(e.button!==0)return;
  mainMap.root.setPointerCapture(e.pointerId);
  pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
};
mainMap.root.onlostpointercapture=e=>pointers.delete(e.pointerId);
mainMap.root.onpointermove=e=>{
  const last=pointers.get(e.pointerId);
  if(!last)return;
  const old=pointers.size===2?separation():0;
  pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
  if(old){zoom(separation()/old);return}
  if(mainMap.zoom<=1)return;
  mainMap.cx=clamp(mainMap.cx+(last.x-e.clientX)*mainMap.units,0,width);
  mainMap.cy=clamp(mainMap.cy+(last.y-e.clientY)*mainMap.units,0,height);
  paintMap(mainMap,chosen());
};

// События добавляются порциями. Фильтр не меняет статистику всех участников.
let filtered=[],rendered=0,lastActive=null;
const feed=$("events");
function appendBatch() {
  const page=filtered.slice(rendered,rendered+50);
  rendered+=page.length;
  for(const event of page) {
    const p=players[event.id];
    const variant={death:"danger",lap:"info",firework:"warning"}[event.kind];
    const button=el("button","alert alert--"+variant);
    const text=el("span"),what=el("span","what");
    const action={death:labels.death,lap:labels.lapEvent.replace("{n}",event.lap),firework:labels.rocket}[event.kind];
    what.append(el("b","",p.name)," "+action);
    const pos=event.position;
    const coordinates=[pos.x,pos.y,pos.z].map(Math.round).join(" ");
    text.append(what,el("span","when",clock(event.tick-start)+(event.kind==="lap"?"":", "+coordinates)));
    button.append(face(p),text);
    button.onclick=()=>{pause();seek(event.tick)};
    feed.append(button);
  }
  highlight();
}
function highlight() {
  const i=upperBound(filtered,tick,e=>e.tick)-1;
  const active=i>=0&&i<rendered?feed.children[i]:null;
  if(active===lastActive)return;
  lastActive?.classList.remove("current");
  active?.classList.add("current");
  lastActive=active;
}
function eventList() {
  filtered=$("filter").checked?events.filter(e=>selected.has(e.id)):events;
  $("eventCount").textContent=filtered.length;
  rendered=0;feed.replaceChildren();feed.scrollTop=0;
  if(!filtered.length)feed.append(el("div","empty",labels.noEvents));
  appendBatch();
}
feed.onscroll=()=>{
  if(rendered<filtered.length && feed.scrollTop+feed.clientHeight>feed.scrollHeight-100)appendBatch();
};
$("filter").onchange=eventList;
for(const p of players) {
  const label=el("label","check"),input=el("input");
  input.type="checkbox";input.checked=selected.has(p.id);
  input.onchange=()=>{
    if(input.checked)selected.add(p.id);else selected.delete(p.id);
    refreshSelection();
  };
  label.append(input,el("span","check__box"),face(p),p.name);
  $("racers").append(label);
}
$("all").onchange=()=>{
  selected.clear();
  if($("all").checked)players.forEach(p=>selected.add(p.id));
  refreshSelection();
};
function refreshSelection() {
  $("all").checked=selected.size===players.length;
  $("all").indeterminate=selected.size>0&&selected.size<players.length;
  $("selectedCount").textContent=selected.size+" / "+players.length;
  $("racers").querySelectorAll("input").forEach((input,i)=>input.checked=selected.has(i));
  if($("filter").checked)eventList();
  stats();
  seek(tick);
}
function records(index) {
  $("lapHeading").textContent=labels.leaders+" "+(index+1);
  [...$("laps").children].forEach((btn,i)=>{
    btn.classList.toggle("btn--dark",i!==index);
    btn.setAttribute("aria-pressed",i===index);
  });
  const body=$("records").tBodies[0];
  body.replaceChildren();
  const row=body.insertRow();
  const columns=[
    [l=>l.duration,clock],[l=>l.fireworks.length,String],
    [l=>l.length,number],[l=>l.speed,number]
  ];
  columns.forEach(([metric,format],i)=>{
    const entries=players.filter(p=>p.laps[index]?.complete);
    const values=entries.map(p=>metric(p.laps[index]));
    const best=i===3?Math.max(...values):Math.min(...values);
    const cell=row.insertCell();
    cell.dataset.label=$("records").tHead.rows[0].cells[i].textContent;
    for(const p of entries.filter((_,idx)=>values[idx]===best))cell.append(identity(p));
    cell.append(format(best));
  });
}
for(let i=0;i<completedCount;i++) {
  const btn=el("button","btn btn--sm");
  btn.append(el("span","",i+1));
  btn.onclick=()=>records(i);
  $("laps").append(btn);
}
const statHeaders=[...$("stats").tHead.rows[0].cells];
const nickOrder=new Intl.Collator("ru",{numeric:true,sensitivity:"base"});
let sortColumn=-1, sortDirection=1;
statHeaders.forEach((header,column)=>{
  const button=el("button","",header.textContent);
  header.scope="col";
  header.replaceChildren(button);
  button.onclick=()=>{
    sortDirection=sortColumn===column ? -sortDirection : (column>=5 ? -1 : 1);
    sortColumn=column;
    for(const cell of statHeaders)cell.removeAttribute("aria-sort");
    header.setAttribute("aria-sort",sortDirection===1?"ascending":"descending");
    stats();
  };
});
function stats() {
  const body=$("stats").tBodies[0],list=chosen();
  body.replaceChildren();
  if(!list.length) {
    const cell=body.insertRow().insertCell();
    cell.colSpan=7;cell.className="empty";cell.textContent=labels.choose;
    return;
  }
  if(sortColumn>=0)list.sort((a,b)=>{
    if(sortColumn>0) {
      const blank=Number(a.stats[sortColumn-1]===null)-Number(b.stats[sortColumn-1]===null);
      if(blank)return blank;
    }
    const diff=sortColumn===0 ? nickOrder.compare(a.name,b.name)
      : a.stats[sortColumn-1]-b.stats[sortColumn-1];
    return diff*sortDirection;
  });
  const best=list[0].stats.map((_,i)=>(i>=4?Math.max:Math.min)(...list.map(p=>p.stats[i]).filter(v=>v!==null)));
  for(const p of list) {
    const row=body.insertRow();
    row.insertCell().append(identity(p));
    p.stats.forEach((value,i)=>{
      const cell=row.insertCell();
      if(value===null){cell.textContent="–";return}
      cell.textContent=i<3?clock(value):number(value);
      if(value===best[i])cell.className="best";
    });
  }
}

// Линии строятся один раз на круг. При перемотке меняется только маркер времени.
function graph(title,metric,unit) {
  const section=el("section","box plot-row");
  const plot=el("div","plot"),header=el("div","flex spread");
  const counter=el("span","micro muted");
  header.append(el("h2","",title+" · "+unit),counter);
  const legend=el("div","legend");
  const chart=el("div","chart"),canvas=el("canvas"),tip=el("output");
  tip.hidden=true;
  canvas.setAttribute("aria-label",title+" "+labels.axis);
  chart.append(canvas,tip);plot.append(header,legend,chart);
  const mini=el("div","map mini");
  section.append(plot,mini);$("graphs").append(section);
  const cam=camera(mini,true);
  const g={metric,unit,canvas,cache:el("canvas"),legend,counter,cam,tip};
  function locate(e) {
    return Math.round(clamp((e.clientX-canvas.getBoundingClientRect().left-g.left)/g.width,0,1)*g.duration);
  }
  canvas.onpointermove=e=>{
    if(!g.list.length)return;
    const at=locate(e);
    const lines=[clock(at)];
    for(const p of g.list) {
      const l=p.laps[g.lap];
      if(at<=l.duration)lines.push(p.name+" · "+number(p.positions[indexAt(p,l.from+at)][metric])+" "+unit);
    }
    tip.textContent=lines.join("\n");
    tip.hidden=false;
    const x=e.clientX-canvas.getBoundingClientRect().left;
    tip.style.left=clamp(x+12+tip.offsetWidth>canvas.clientWidth?x-tip.offsetWidth-12:x+12,0,canvas.clientWidth-tip.offsetWidth)+"px";
  };
  canvas.onpointerleave=()=>tip.hidden=true;
  canvas.onclick=e=>{
    if(!g.list.length)return;
    const at=locate(e),l=leader(g.list).laps[g.lap];
    pause();seek(l.from+Math.min(at,Math.max(0,l.duration-1)));
  };
  return g;
}
const graphs=[graph(labels.speed,"speed",labels.unit),graph(labels.height,"y","Y")];
function drawGraph(g,list,lap) {
  const w=g.canvas.clientWidth,h=g.canvas.clientHeight,dpr=Math.min(devicePixelRatio,2);
  const key=[w,h,dpr,lap,...list.map(p=>p.id)].join("/");
  if(g.key===key)return;
  g.key=key;g.list=list;g.lap=lap;g.tip.hidden=true;
  g.counter.textContent=list.length?labels.lap+" "+(lap+1)+" / "+lapCount:"";
  g.legend.replaceChildren();
  g.cache.width=g.canvas.width=Math.round(w*dpr);
  g.cache.height=g.canvas.height=Math.round(h*dpr);
  const ctx=g.cache.getContext("2d");
  ctx.scale(dpr,dpr);
  ctx.font="12px Rubik, sans-serif";ctx.fillStyle="#a5b4c0";
  if(!list.length) {
    ctx.fillText(labels.choose,8,45);
    return;
  }
  let min=Infinity,max=-Infinity;
  g.duration=Math.max(1,...list.map(p=>p.laps[lap].duration));
  const series=list.map(p=>{
    const l=p.laps[lap];
    const data=p.positions.slice(l.a,l.b+1);
    for(const point of data) {
      min=Math.min(min,point[g.metric]);max=Math.max(max,point[g.metric]);
    }
    const team=list.filter(q=>q.team && q.team===p.team);
    const stripe=team.length<=1?"":team[0]===p?"#fff":"#10151a";
    const tag=el("span"),line=el("i");
    line.style.background=stripe?"repeating-linear-gradient(90deg,"+stripe+" 0 5px, transparent 5px 10px) center/100% 2px no-repeat,"+p.color:p.color;
    tag.append(line,p.name);g.legend.append(tag);
    return {p,l,data,stripe};
  });
  const step=Math.max(5,Math.ceil((max-min)/25)*5);
  min=Math.floor(min/step)*step;
  max=Math.ceil(max/step)*step;
  if(min===max)max+=step;
  g.left=38;g.width=w-g.left-24;g.bottom=h-34;
  g.x=t=>g.left+t/g.duration*g.width;
  g.y=value=>g.bottom-(value-min)/(max-min)*(g.bottom-12);
  ctx.strokeStyle="#34424c";ctx.lineWidth=1;
  ctx.textAlign="right";
  for(let v=min;v<=max;v+=step){
    ctx.beginPath();ctx.moveTo(g.left,g.y(v));ctx.lineTo(w-24,g.y(v));ctx.stroke();
    ctx.fillText(v,g.left-9,g.y(v)+4);
  }
  ctx.textAlign="center";
  const tickStep=Math.ceil(g.duration/Math.max(1,Math.floor(g.width/76))/100)*100;
  for(let t=0;t<=g.duration;t+=tickStep) {
    ctx.beginPath();ctx.moveTo(g.x(t),12);ctx.lineTo(g.x(t),g.bottom);ctx.stroke();
    ctx.fillText(clock(t).slice(0,5),g.x(t),h-10);
  }
  ctx.lineJoin="round";
  for(const {p,l,data,stripe} of series) {
    ctx.beginPath();
    for(const point of data) {
      const x=g.x(point.tick-l.from),y=g.y(point[g.metric]);
      if(point.jump)ctx.moveTo(x,y);else ctx.lineTo(x,y);
    }
    ctx.lineWidth=stripe?3.5:2.4;ctx.strokeStyle=p.color;ctx.stroke();
    if(stripe){
      ctx.strokeStyle=stripe;ctx.lineWidth=1.6;ctx.setLineDash([6,5]);ctx.stroke();ctx.setLineDash([]);
    }
  }
}
function updateGraph(g,list,lap,at) {
  const all=list;
  list=list.filter(p=>p.laps[lap]);
  drawGraph(g,list,lap);
  const ctx=g.canvas.getContext("2d");
  ctx.clearRect(0,0,g.canvas.width,g.canvas.height);
  ctx.drawImage(g.cache,0,0);
  if(list.length) {
    ctx.save();ctx.scale(g.canvas.width/g.canvas.clientWidth,g.canvas.height/g.canvas.clientHeight);
    const x=g.x(at);
    ctx.strokeStyle="#eaf4fbcc";ctx.lineWidth=1.5;
    ctx.beginPath();ctx.moveTo(x,4);ctx.lineTo(x,g.bottom);ctx.stroke();
    for(const p of list) {
      const l=p.laps[lap];
      if(at>l.duration)continue;
      const y=g.y(p.positions[indexAt(p,l.from+at)][g.metric]);
      ctx.fillStyle="#121a20";ctx.fillRect(x-5,y-5,10,10);
      ctx.fillStyle=p.color;ctx.fillRect(x-3,y-3,6,6);
    }
    ctx.restore();
  }
  paintMap(g.cam,all);
}

// Единое время записи для ползунка, карты, событий и графиков.
const timeline=$("seek");
timeline.min=start;timeline.max=end;timeline.disabled=$("play").disabled=end===start;
function seek(value) {
  tick=clamp(Math.round(value),start,end);
  timeline.value=tick;
  timeline.style.setProperty("--pos",100*(tick-start)/(end-start||1)+"%");
  $("time").replaceChildren(clock(tick-start),el("span","muted"," / "+clock(end-start)));
  timeline.setAttribute("aria-valuetext",clock(tick-start));
  const list=chosen(),first=leader(list);
  const lap=first?lapAt(first):0;
  const at=first?Math.min(tick-first.laps[lap].from,first.laps[lap].duration):0;
  $("lapBadge").textContent=first?labels.lap+" "+(lap+1)+" / "+lapCount:labels.none;
  highlight();
  paintMap(mainMap,list);
  for(const g of graphs)updateGraph(g,list,lap,at);
}
let frame,anchor,baseTick;
function pause(){
  cancelAnimationFrame(frame);running=false;
  $("play").classList.remove("playing");
  $("play").setAttribute("aria-label",labels.play);
}
function advance(now){
  const next=baseTick+Math.floor((now-anchor)*rates[rate]/50);
  if(next>tick)seek(next);
  if(tick>=end)pause();else frame=requestAnimationFrame(advance);
}
function sync(){
  anchor=performance.now();baseTick=tick;
}
function toggle(){
  if(end===start)return;
  if(running){pause();return}
  if(tick>=end)seek(start);
  running=true;sync();
  $("play").classList.add("playing");
  $("play").setAttribute("aria-label",labels.pause);
  frame=requestAnimationFrame(advance);
}
function changeRate(delta) {
  rate=clamp(rate+delta,0,rates.length-1);
  sync();
  $("slower").disabled=rate===0;
  $("faster").disabled=rate===rates.length-1;
  $("rate").textContent=rates[rate].toLocaleString("ru-RU")+"×";
}
$("play").onclick=toggle;
$("slower").onclick=()=>changeRate(-1);
$("faster").onclick=()=>changeRate(1);
timeline.oninput=()=>{seek(Number(timeline.value));sync()};
document.addEventListener("keydown",event=>{
  if(event.code!=="Space" || event.defaultPrevented || event.isComposing ||
     event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || document.querySelector("dialog[open], :popover-open"))return;
  if(event.target.isContentEditable || (!panel.contains(event.target) && event.target.closest("button,a")) ||
     event.target.closest("input:not([type=range]), textarea, select, summary"))return;
  event.preventDefault();
  if(!event.repeat)toggle();
});
document.addEventListener("visibilitychange",()=>{if(document.hidden)pause()});
eventList();
if(completedCount)records(0);
else {
  $("laps").append(el("div","empty",labels.noLaps));
  $("records").closest(".box").hidden=true;
}
changeRate(0);
refreshSelection();
zoom(1);
const observer=new ResizeObserver(()=>seek(tick));
for(const box of [$("track"),...graphs.flatMap(g=>[g.canvas,g.cam.box])])observer.observe(box);
document.fonts.ready.then(()=>{graphs.forEach(g=>g.key=null);seek(tick)});
}

})();

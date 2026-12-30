"use strict";
const byId = id => document.getElementById(id);
const examples = {
  inspection: {
    name:"工業檢測", title:"找出電路板上的區域", arch:"SOBEL → CCL",
    desc:"使用電路模擬輸出的邊緣圖。調整滑桿時，瀏覽器會重新計算八連通區域，週期數仍沿用預設測試。",
    label:"連通區域", value:114,
    views:[["RTL 外框","assets/boxes.png"],["原圖","assets/board.png"],["邊緣","assets/edges.png"],["互動分析",null]]
  },
  localization: {
    name:"視覺定位", title:"追蹤兩幀之間的位移", arch:"ISP → FAST / BRIEF",
    desc:"兩張合成影像向右移動 6 像素、向下移動 4 像素。RTL 的每一筆配對都與 OpenCV 相符。主機端另辨識到 ArUco 標記 23。",
    label:"正確配對",value:"749 / 749",views:[["位移與特徵點","assets/features.png"]]
  },
  depth: {
    name:"深度感知", title:"把視差轉成物件距離", arch:"STEREO → MASK → CCL",
    desc:"電路排除無效視差並輸出物件框。主機將模擬的 dToF 光子事件換算成光軸深度，與對齊的視差融合。圖中為其中一組合成場景。",
    label:"排除的無效像素",value:"18,432",views:[["視差、光達與融合結果","assets/depth.png"]]
  },
  detection: {
    name:"AI 偵測", title:"比對良品和待測板", arch:"STREAMDET / F4",
    desc:"兩張影像逐像素送入量化網路。此合成案例四個缺陷的類別及中心點都符合標註。這組結果只代表單次測試。",
    label:"中心點命中",value:"4 / 4",
    views:[["偵測結果","assets/cnn.png"],["參考板","assets/reference.png"],["待測板","assets/test.png"]]
  },
  compression: {
    name:"影像壓縮", title:"從 Bayer 到 JPEG", arch:"ISP → JPEG 4:4:4",
    desc:"測試不整除 8 的影像尺寸及輸出停頓。兩張 JPEG 的每個位元組都與參考編碼器一致。相同的 RGB 資料也用於 H.264 軟體重建測試。",
    label:"JPEG 總位元組",value:"24,043",views:[["色條","assets/chart.jpg"],["紋理","assets/noise.jpg"]]
  }
};
const canvas = byId("plot"), ctx = canvas.getContext("2d");
const source = new Image();
let pixels, active, view;
source.onload = () => {
  ctx.drawImage(source,0,0);
  pixels = ctx.getImageData(0,0,480,320).data;
  if (active==="inspection" && view===3) compute();
};
source.src = examples.inspection.views[2][1];

function compute() {
  if (!pixels) return;
  const t = +byId("threshold").value, min = +byId("minimum").value;
  const w = 480, h = 320, seen = new Uint8Array(w*h), q = new Int32Array(w*h);
  ctx.fillStyle = "#080e14";
  ctx.fillRect(0,0,w,h);
  ctx.fillStyle = "#667888";
  ctx.strokeStyle = "#73f0ca";
  let count=0;
  for (let i=0;i<w*h;i++) {
    if (seen[i] || pixels[4*i]<=t) continue;
    let a=w, b=h, c=0, d=0, tail=1;
    q[0]=i; seen[i]=1;
    for (let j=0;j<tail;j++) {
      const k=q[j], x=k%w, y=Math.floor(k/w);
      a=Math.min(a,x); b=Math.min(b,y); c=Math.max(c,x); d=Math.max(d,y);
      ctx.fillRect(x,y,1,1);
      for (let row=Math.max(0,y-1);row<=Math.min(h-1,y+1);row++) {
        for (let col=Math.max(0,x-1);col<=Math.min(w-1,x+1);col++) {
          const next=row*w+col;
          if (!seen[next] && pixels[4*next]>t) {
            q[tail++]=next;
            seen[next]=1;
          }
        }
      }
    }
    if (tail>=min) {
      count++;
      ctx.strokeRect(a+.5,b+.5,Math.max(1,c-a),Math.max(1,d-b));
    }
  }
  byId("stat").textContent=String(count);
  byId("limit").value=t;
  byId("area").value=min;
}
function activate(group,index) {
  [...byId(group).children].forEach((el,k)=>el.setAttribute("aria-pressed",String(k===index)));
}
function display(k) {
  view=k;
  const ex=examples[active], [label,path]=ex.views[k];
  activate("choices",k);
  byId("image").hidden=!path;
  canvas.hidden=!!path;
  if (!path) return compute();
  byId("image").src=path;
  byId("image").alt=ex.name+" · "+label;
  byId("stat").textContent=ex.value;
  if (active==="inspection") {
    byId("threshold").value=byId("limit").value=127;
    byId("minimum").value=byId("area").value=10;
  }
}
function button(parent,text,fn) {
  const b=document.createElement("button");
  b.textContent=text;
  b.onclick=fn;
  byId(parent).append(b);
  return b;
}
function select(name) {
  active=name;
  const ex=examples[name], data=results[name];
  activate("tabs", Object.keys(examples).indexOf(name));
  for (const field of ["arch","title","desc"]) byId(field).textContent=ex[field];
  byId("shape").textContent=data.width+" × "+data.height;
  byId("cycles").textContent=data.cycles.toLocaleString("en-US");
  byId("frames").textContent=data.frames;
  byId("statName").textContent=ex.label;
  byId("cmd").textContent="python -m sdk "+name;
  byId("choices").replaceChildren();
  ex.views.forEach(([label],i)=>button("choices", label, ()=>display(i)));
  byId("tune").hidden=name!=="inspection";
  display(0);
}
Object.entries(examples).forEach(([key,item],i)=>{
  const b=button("tabs",item.name,()=>select(key));
  const n=document.createElement("span");
  n.className="num"; n.textContent="0"+(i+1);
  b.prepend(n);
});
for (const id of ["threshold","minimum"]) byId(id).oninput=()=>display(3);
select("inspection");

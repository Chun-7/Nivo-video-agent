// 组件只接收显示所需的数据，文件路径、密钥和用户输入都留在 Python 端。
const shapes = {
  play: '<path d="M6 4L20 12 6 20Z" fill="currentColor"/>',
  pause: '<path d="M8 4V20M16 4V20" stroke-width="4"/>',
  previous: '<path d="M6 5V19M18 5L8 12 18 19Z" fill="currentColor"/>',
  next: '<path d="M18 5V19M6 5L16 12 6 19Z" fill="currentColor"/>',
  sound: '<path d="M3 9H7L12 5V19L7 15H3Z M16 8Q20 12 16 16 M19 5Q26 12 19 19"/>',
  mute: '<path d="M3 9H7L12 5V19L7 15H3Z M16 9L22 15 M16 15L22 9"/>',
  full: '<path d="M3 9V3H9 M15 3H21V9 M21 15V21H15 M9 21H3V15"/>',
  landscape: '<rect x="2" y="4" width="20" height="16" rx="3"/><path d="M3 16L8 11L13 16L17 12L22 17"/><circle cx="15" cy="9" r="1"/>',
};
const icon = name => '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">'+shapes[name]+'</svg>';
const clock = t => [Math.floor(t/60), Math.floor(t%60)].map(v=>String(v).padStart(2,'0')).join(':');
const control = (action,label) => '<button class="'+action+'" title="'+label+'" aria-label="'+label+'">'+icon(action)+'</button>';

function drawStrip(root, data, emit) {
  const last = root.querySelector('.film');
  const scroll = last?.scrollLeft || 0;
  root.innerHTML = '<style>'+
    '*{box-sizing:border-box} .film{display:flex;gap:clamp(14px,1.5vw,28px);padding:4px;overflow-x:auto;scrollbar-width:thin;scrollbar-color:#b5bdd7 transparent}'+
    'button{flex:0 0 max(132px,calc((100% - 5 * clamp(14px,1.5vw,28px)) / 6));position:relative;display:grid;place-content:center;justify-items:center;gap:6px;aspect-ratio:1.94;color:#67779b;border:none;font:500 13px "Microsoft YaHei",sans-serif;border-radius:9px;cursor:pointer;background:linear-gradient(135deg,#e9eefb,#f4f6fc);background-size:cover;background-position:center}'+
    'button:hover,button:focus-visible{outline:2px solid #a095ff}button[aria-pressed=true]{outline:3px solid #6642f0;outline-offset:1px}'+
    'button:not(:last-child):after{position:absolute;left:calc(100% + clamp(7px,.75vw,14px));top:50%;transform:translate(-50%,-50%);content:"";width:10px;height:10px;background:#7048ef;clip-path:polygon(0 0,50% 50%,50% 0,100% 50%,50% 100%,50% 50%,0 100%)}'+
    'button{grid-template-columns:minmax(0,1fr)}button span{max-width:86%;text-overflow:ellipsis;overflow:hidden;white-space:nowrap}'+
    'button:nth-child(3n+2){background-color:#eff4ff}button:nth-child(3n+2):not([style]){background-image:linear-gradient(132deg,#f1f1ff,#e7e6fc)}button:nth-child(3n):not([style]){background-image:linear-gradient(115deg,#e0eef5,#eef7fa)}'+
    'b,small{position:absolute;display:block;color:white;background:#121628ba;font:600 clamp(11px,.88vw,15px) Arial;border-radius:5px;padding:3px 6px}b{left:6px;top:6px}small{right:6px;bottom:6px;font-size:12px}'+
    'button[aria-pressed=true] b{background:#6043df} @media(max-width:800px){button{flex-basis:138px}}'+
    '</style><div class="film" aria-label="镜头列表"></div>';
  const film = root.querySelector('.film');
  for(const [i,card] of data.cards.entries()){
    const el = document.createElement('button');
    const n = String(i+1).padStart(2,'0');
    el.setAttribute('aria-label','选择镜头 '+n);
    el.setAttribute('aria-pressed',i===data.active);
    el.title=card.hint || card.label;
    if(card.image) el.style.backgroundImage = 'url("'+card.image+'")';
    else {
      el.innerHTML=icon('landscape');
      const text=document.createElement('span');
      text.textContent=card.hint && card.label==='待生成'?card.hint:card.label;
      el.append(text);
    }
    const number = document.createElement('b'), duration=document.createElement('small');
    number.textContent=n;duration.textContent=card.seconds+'s';
    el.append(number,duration);
    el.onclick=()=>emit('pick',card.id);
    film.appendChild(el);
  }
  film.scrollLeft=scroll;
  const shot=film.children[data.active];
  if(shot){
    const bounds=shot.getBoundingClientRect(), rail=film.getBoundingClientRect();
    if(bounds.right>rail.right||bounds.left<rail.left) film.scrollLeft+=bounds.left-rail.left-4;
  }
}

function drawPlayer(root, data, emit) {
  const old=root.querySelector('.screen');
  const signature=[data.id,data.active,data.movie,data.posterKey].join(':');
  if(old && old.dataset.signature===signature && !data.play && !data.retry) return;
  root.querySelector('video')?.pause();
  root.innerHTML = '<style>'+
    '*{box-sizing:border-box} [hidden]{display:none!important} .screen{font:13px "Microsoft YaHei",sans-serif;color:#19213b}'+
    '.stage{position:relative;display:flex;align-items:center;justify-content:center;background:#101626;border-radius:6px;overflow:hidden;height:var(--frame,clamp(364px,29vw,68vh))}'+
    '.stage img,.stage video{width:100%;height:100%;object-fit:contain;display:block}.stage img{position:absolute;inset:0}'+
    '.controls [role=status]{min-width:0;font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}'+
    '.controls{display:flex;gap:clamp(4px,.75vw,16px);align-items:center;height:42px;padding:3px 5px 0}'+
    'button{padding:3px 2px;background:none;border:0;display:flex;align-items:center;color:inherit;cursor:pointer}button:hover{color:#6b42f3}button:disabled{opacity:.4;cursor:default}'+
    'input{min-width:44px;flex:1;height:5px;appearance:none;border-radius:8px;background:#d2d7eb;cursor:pointer}input::-webkit-slider-thumb{appearance:none;width:14px;height:14px;border-radius:50%;background:white;border:2px solid #6744eb}'+
    'time{white-space:nowrap;font:500 13px Arial;font-variant-numeric:tabular-nums}.screen:fullscreen{background:#101626;color:white;padding:8px}.screen:fullscreen .stage{height:calc(100vh - 60px)}'+
    '@media(max-width:1023px){.stage{height:auto;aspect-ratio:16/9}}@media(max-width:520px){time{font-size:11px}.controls{gap:3px}svg{width:16px}}'+
    '</style><div class="screen"><div class="stage"><video hidden playsinline preload="metadata"></video><img hidden alt="画面预览"></div>'+
    '<div class="controls">'+control('play','播放预览')+control('previous','上一镜')+control('next','下一镜')+
    '<input type="range" min="0" step=".04" aria-label="预览进度"><span role="status" hidden></span><time></time>'+control('sound','静音')+control('full','全屏预览')+'</div></div>';
  const find = s=>root.querySelector(s);
  const screen=find('.screen'), video=find('video'), bar=find('input'), frame=find('img'), notice=find('[role=status]');
  const shots=data.shots, length=data.duration;
  screen.dataset.signature=signature;
  if(data.poster){
    frame.src=data.poster;
    frame.hidden=false;
  }
  bar.max=length||1;
  bar.disabled=!length;
  find('.play').disabled=!length;
  find('.sound').disabled=!length;
  let position=data.start;
  const where=t=>Math.max(0,shots.findLastIndex(row=>row.start<=t));
  function update(t){
    position=t;
    const index=where(t);
    bar.value=t;
    bar.style.background='linear-gradient(to right,#6544ef '+100*t/(length||1)+'%,#d2d7eb 0)';
    find('time').textContent=clock(t)+' / '+clock(length);
    find('.previous').disabled=index===0;
    find('.next').disabled=index>=shots.length-1;
    bar.setAttribute('aria-valuetext',(shots.length?'镜头 '+(index+1)+'，':'')+clock(t));
  }
  function audioIcon(){
    find('.sound').innerHTML=icon(video.muted?'mute':'sound');
    find('.sound').title=video.muted?'开启声音':'静音';
    find('.sound').setAttribute('aria-label',find('.sound').title);
  }
  function seek(t){
    if(!data.movie){
      find('.play').disabled=true;
      notice.hidden=false;notice.textContent='正在合成本地预览…';
      emit('play',{id:data.id,time:t,webm:!video.canPlayType('video/mp4; codecs="avc1.42E01E"')});
      return;
    }
    notice.hidden=true;
    frame.hidden=true;
    video.hidden=false;
    video.currentTime=t;
    update(t);
  }
  async function play(){
    if(!video.paused){video.pause();return;}
    seek(position>=length ? 0 : position);
    if(!data.movie)return;
    try {await video.play();}
    catch(e){
      if(e.name==='NotAllowedError'){video.muted=true;audioIcon();await video.play();}
      else if(e.name!=='AbortError'){notice.hidden=false;notice.textContent='浏览器无法播放，请检查视频格式';}
    }
  }
  if(data.movie)video.src=data.movie;
  video.ontimeupdate=()=>{if(!video.hidden)update(video.currentTime);};
  video.onplay=()=>{find('.play').innerHTML=icon('pause');find('.play').ariaLabel='暂停预览';};
  video.onpause=()=>{find('.play').innerHTML=icon('play');find('.play').ariaLabel='播放预览';};
  find('.play').onclick=play;
  find('.stage').onclick=()=>{if(length)play();};
  for(const [selector,step] of [['.previous',-1],['.next',1]]){
    find(selector).onclick=()=>{
      video.pause();
      const dest=where(position)+step;
      if(dest===data.active)seek(shots[dest].start);
      else if(shots[dest])emit('pick',shots[dest].id);
    };
  }
  bar.oninput=()=>update(+bar.value);
  bar.onchange=()=>seek(+bar.value);
  find('.sound').onclick=()=>{video.muted=!video.muted;audioIcon();};
  find('.full').onclick=()=>document.fullscreenElement?document.exitFullscreen():screen.requestFullscreen();
  update(data.start);
  if(data.play)play();
}

export default function({parentElement,data,setTriggerValue}) {
  if(data.kind==='strip') drawStrip(parentElement,data,setTriggerValue);
  else drawPlayer(parentElement,data,setTriggerValue);
}

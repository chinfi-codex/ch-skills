// DMS chart hook. All calculations and date alignment come from the evidence pack.
const P = __payload;
const hook = P.available ? "chinext-fed-tide" : "chinext-fed-tide-note";
const anchor = window.__sec.find("index_trend", ".kline-grid")
  || window.__sec.find("index_trend", ".table-wrap");
if (!anchor) {
  window.__render.fail("hook:" + hook, "missing index table in index_trend");
  return;
}
const card = CK.card("chart-card fed-tide");
const add = (parent, tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  parent.append(node);
  return node;
};
const title = "创业板指与美联储目标利率";
const topRow = add(card, "div", "tide-head");
add(topRow, "div", "chart-title", title);
anchor.after(card);
if (!P.available) {
  add(card, "div", "tide-note", "五年图暂缺 · " + P.reason);
} else {
  draw();
}
window.__render.attest(hook, {rendered:1, matched:1, expected:1, unmatched:[], el:card});

function draw() {
  const rows = P.daily_series, last = rows[rows.length - 1];
  const teal = "#057581", gold = "#e48834", purple = "#8759ae", muted = "#547386";
  const date = CK.fmt.date, pct = CK.fmt.signedPct;
  const period = P.tide_periods[P.tide_periods.length-1];
  const currentPhase = last.phase + (period.count ? " · " + period.count + " 次" : "");
  const num = n => n.toLocaleString("en-US", {minimumFractionDigits:2, maximumFractionDigits:2});
  topRow.append(CK.legend([["收盘点位",teal],["20 日资金中心",gold],["目标利率上限",purple]]));
  const stats = add(card, "div", "tide-stats");
  for (const [label,value,color] of [
    ["潮汐周期", currentPhase], ["目标利率上限", num(last.upper)+"%", purple],
    ["创业板指", num(last.close),teal], ["20 日资金中心",num(last.center),"#b8661d"],
    ["偏离率",pct(last.deviation_pct)]
  ]) {
    const cell = add(stats, "div");
    add(cell, "span", "", label);
    add(cell, "b", "", value).style.color = color || "var(--ink-1)";
  }

  const scroll = add(card, "div", "tide-scroll");
  const {svgEl,svgText} = CK;
  const svg = svgEl("svg", {viewBox:"0 0 1180 355", role:"img", "aria-label":title+"，近五年"});
  scroll.append(svg);
  const drawEl = (tag, attrs) => svg.appendChild(svgEl(tag, attrs));
  const label = (x,y,text,anchor="end",color=muted,size=12) =>
    svg.appendChild(svgText(x,y,text,anchor,color,size));
  const line = (x1,y1,x2,y2,stroke,extra={}) =>
    drawEl("line", {x1,y1,x2,y2,stroke,"stroke-width":0.85,...extra});
  const left=62, right=1146, bottom=323, span=right-left;
  const x = i => left + i*span/(rows.length-1);
  const values = rows.flatMap(r => [r.close, r.center]);
  const low = Math.min(...values), high = Math.max(...values);
  const step = [50,100,200,250,500,1000,2000,5000,10000].find(q => (high-low)/q < 6.7) || 20000;
  const floor = Math.floor(low/step)*step, ceil = Math.ceil(high/step)*step;
  const y = v => 211 - 170*(v-floor)/Math.max(step,ceil-floor);
  const rates = rows.map(r => r.upper);
  const rmin = Math.min(0,Math.floor(Math.min(...rates)));
  const rstep = Math.max(.25,Math.ceil((Math.max(...rates)-rmin)/3*2)/2);
  const ry = v => bottom-3 - 65*(v-rmin)/(3*rstep);
  const at = new Map(rows.map((r,i) => [r.trade_date,i]));
  for (const p of P.tide_periods) {
    const a = x(at.get(p.start)), b = x(Math.min(at.get(p.end)+1, rows.length-1));
    const [bg, fg] = p.phase === "低息" ? ["#edf2f6",muted]
      : p.phase === "降息" ? ["#e8f5f2",teal]
      : [p.phase === "首轮加息" ? "#fcf1e8" : "#fae9df","#aa5527"];
    drawEl("rect", {class:"tide-phase", x:a, y:2, width:b-a, height:bottom-2, fill:bg});
    const full = p.phase + (p.count ? "  ·  " + p.count + " 次" : "");
    if (b-a > p.phase.length*11+4)
      label((a+b)/2,20,b-a > full.length*12 ? full : p.phase, "middle",fg,b-a > 120 ? 14 : 11);
  }
  label(left-10,22,"点位");
  label(left-10,247,"利率","end",purple);
  for (let v=floor; v<=ceil; v+=step) {
    line(left,y(v),right,y(v),"#dce5e6");
    label(left-10,y(v)+4,v);
  }
  for (let m=0;m<=3;m++) {
    const v = rmin+m*rstep;
    line(left,ry(v),right,ry(v),"#dce5e6");
    label(left-10,ry(v)+4,v+"%", "end",purple);
  }
  for (let n=0;n<=10;n++) {
    const i = Math.round((rows.length-1)*n/10);
    label(x(i),346,date(rows[i].trade_date).slice(0,7).replace("-","."),"middle");
  }
  const markers = new Map(P.rate_events.map(e => [e.trade_date,e]));
  P.rate_events.forEach(e => {
    const px = x(at.get(e.trade_date));
    line(px,28,px,bottom,"#8fa6b3",{"stroke-dasharray":"2 5",class:"tide-change"});
  });
  const path = (key,scale,color,width,stairs=false) => {
    const d = rows.map((r,i) => {
      const px=x(i).toFixed(2), py=scale(r[key]).toFixed(2);
      if (!i) return "M"+px+","+py;
      if (stairs) return r[key]!==rows[i-1][key] ? " H"+px+" V"+py : "";
      return " L"+px+","+py;
    }).join("")+(stairs ? " H"+right : "");
    drawEl("path",{d,fill:"none",stroke:color,"stroke-width":width,"stroke-linejoin":"round"});
  };
  path("close",y,teal,1.4);
  path("center",y,gold,1.7);
  path("upper",ry,purple,2,true);
  for (const e of P.rate_events)
    drawEl("circle",{cx:x(at.get(e.trade_date)),cy:ry(e.upper),r:2.8,fill:purple});
  const tip = CK.tooltip(card);
  tip.className = "tide-tip";
  tip.style.whiteSpace = "pre";
  const cursor = line(left,27,left,bottom,"#557682",{visibility:"hidden"});
  const hit = drawEl("rect",{x:left,y:2,width:span,height:bottom-2,fill:"transparent",
                               class:"tide-hit",style:"cursor:crosshair"});
  let focus = rows.length-1;
  function show(i,e) {
    focus = i;
    const r=rows[i], change=markers.get(r.trade_date);
    cursor.setAttribute("visibility","visible");
    cursor.setAttribute("x1",x(i));
    cursor.setAttribute("x2",x(i));
    tip.textContent=[date(r.trade_date)+"  ·  "+r.phase, "收盘点位    "+num(r.close),
      "资金中心    "+num(r.center), "偏离率        "+pct(r.deviation_pct),
      "利率上限    "+num(r.upper)+"%"].join("\n")
      + (change ? "\n本次调整    "+(change.delta_bp>0?"+":"")+change.delta_bp+" bp" : "");
    tip.style.opacity="1";
    CK.moveTip(tip,card,e);
  }
  hit.addEventListener("pointermove", e => {
    const box=hit.getBoundingClientRect();
    const offset=e.clientX-box.left;
    const i=offset<1.5 ? 0 : offset>box.width-1.5 ? rows.length-1 :
      Math.round(offset/box.width*(rows.length-1));
    show(i,e);
  });
  // A five-year series can have more sessions than physical pixels.
  scroll.tabIndex=0;
  scroll.setAttribute("aria-label","左右方向键逐日查看，Home 和 End 跳至首尾");
  scroll.addEventListener("keydown",e => {
    const target={ArrowLeft:focus-1, ArrowRight:focus+1, Home:0, End:rows.length-1}[e.key];
    if (!Number.isInteger(target)) return;
    e.preventDefault();
    const i=Math.max(0,Math.min(rows.length-1,target));
    const px=x(i)*svg.getBoundingClientRect().width/1180;
    if (px<scroll.scrollLeft || px>scroll.scrollLeft+scroll.clientWidth)
      scroll.scrollLeft=px-scroll.clientWidth/2;
    const rect=scroll.getBoundingClientRect();
    show(i,{clientX:rect.left+px-scroll.scrollLeft, clientY:rect.bottom});
  });
  const hide = () => {cursor.setAttribute("visibility","hidden");tip.style.opacity="0";};
  hit.addEventListener("pointerleave",hide);
  scroll.addEventListener("blur",hide);
  window.addEventListener("resize", () => {hide();tip.style.left="0px";});
  add(card, "div", "tide-note", date(rows[0].trade_date)+" 至 "+date(last.trade_date)
      +"　·　"+rows.length.toLocaleString("en-US")+" 个交易日　·　虚线标记调息后首个 A 股交易日");
  add(card, "div", "tide-note", "资金中心按成分股每日合计净流入的绝对值加权。偏离率为收盘点位相对资金中心的涨跌幅。");
  add(card, "div", "tide-note", "数据来源　Tushare · 国证指数 · 美联储");
  scroll.scrollLeft = scroll.scrollWidth;
}
